#!/usr/bin/env python3

"""Regenerate the AAZ code of the `az sre` extension from the committed API specifications.

The generated code under ``src/sre/azext_sre/aaz/latest/sre`` is produced by
aaz-dev-tools directly with its final ``sre ...`` command names, so nothing has
to be renamed, overridden or deleted when the extension loads.

Pipeline (all inputs are pinned, so the output is deterministic):

1. Compile the agent data-plane TypeSpec under
   ``specification/app/data-plane/Microsoft.App/SreAgent`` into its Swagger
   with ``scripts/compile_data_plane_spec.py`` (Node.js and ``npm ci``).
2. Verify the pinned aaz-dev version and that the Azure/aaz checkout contains
   the pinned commit.
3. Add a detached ``git worktree`` of that commit under ``build/aaz-generation``
   (gitignored, removed afterwards), so neither the caller's aaz working tree
   nor stale command models in it can leak into the output.
4. Inside the aaz-dev interpreter, build an in-memory aaz-dev workspace from
   ``specification/app`` (tag ``package-2026-01-01``) and shape the command
   tree with aaz-dev's own workspace API (see ``WORKSPACE_*`` tables below),
   then export the command models to the temporary aaz worktree.
5. Build a second, disk-backed workspace from the agent data-plane Swagger
   compiled in step 1 and shape it the same way (see ``DATA_PLANE_*`` tables
   below). Its client reads the agent's endpoint from the ARM resource and
   asks for a token for the agent's API.
6. Generate the CLI extension code from both sets of command models and copy
   its ``aaz`` package into ``src/sre/azext_sre/aaz`` with LF line endings.
7. Regenerate ``docs/cli-reference.md``.

Usage::

    npm ci
    python scripts/generate_sre_extension.py --aaz-dev <path-to-aaz-dev> --aaz-repo <path-to-Azure/aaz>
"""

import argparse
import ast
import contextlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path


AAZ_DEV_VERSION = "4.7.1"
AAZ_REPO_COMMIT = "eea0104952d4d28e30c8df1679f7b02801e95046"

EXTENSION_NAME = "sre"
SWAGGER_MODULE = "app"
RESOURCE_PROVIDER = "Microsoft.App"
SWAGGER_TAG = "package-2026-01-01"
API_VERSION = "2026-01-01"
SPEC_MODULE_PATH = Path("specification") / SWAGGER_MODULE
GENERATED_AAZ_PATH = Path("src") / EXTENSION_NAME / f"azext_{EXTENSION_NAME}" / "aaz"

# Resources in the Swagger tag that are intentionally not exposed. The
# `listConnectorsWithSecrets` action is superseded by `az sre connector list-secret`.
EXCLUDED_RESOURCES = (
    "/subscriptions/{}/resourcegroups/{}/providers/microsoft.app/agents/{}/listconnectorswithsecrets",
)

# Command-tree renames applied in order to the workspace aaz-dev builds from
# the Swagger. The first entry of each pair is the name aaz-dev derives from
# the Swagger paths, the second is the final public name.
WORKSPACE_GROUP_RENAMES = (
    (("app",), ("sre",)),
    (("sre", "agent", "connector"), ("sre", "connector")),
    (("sre", "agent", "identity"), ("sre", "identity")),
)
WORKSPACE_COMMAND_RENAMES = (
    (("sre", "supported-agent-model", "list"), ("sre", "agent", "list-models")),
)
# Groups left empty by the renames above.
WORKSPACE_GROUP_DELETES = (
    ("sre", "supported-agent-model"),
)

WORKSPACE_GROUP_HELP = {
    ("sre",): {
        "short": "Manage Azure SRE Agent resources.",
        "lines": ["In PowerShell, pass JSON with --value @file.json instead of inline."],
    },
    ("sre", "agent"): {
        "short": "Manage the core lifecycle of an SRE Agent resource.",
        "lines": ["Create, show, list, update, delete, start, and stop an agent."],
    },
    ("sre", "connector"): {
        "short": "Connect an SRE Agent to an external data source it can query or act on.",
    },
    ("sre", "identity"): {
        "short": "Manage the agent's own managed identity.",
        "lines": [
            "Used for the agent's Azure RBAC-gated calls. Not to be confused with 'sre access' "
            "(who can manage/use the agent) or 'sre repo connect' (repo auth).",
        ],
    },
}

# Argument options, keyed by command and argument variable. The Swagger action
# paths do not give these commands the `-n/--name` aliases the other agent
# commands get.
WORKSPACE_ARG_OPTIONS = {
    (("sre", "agent", "start"), "$Path.agentName"): ["n", "name", "agent-name"],
    (("sre", "agent", "stop"), "$Path.agentName"): ["n", "name", "agent-name"],
}

# Agent data-plane API. There is no published contract yet, so the TypeSpec
# under specification/app/data-plane/Microsoft.App/SreAgent describes it
# provisionally; step 1 compiles it into the Swagger read here. The client
# fetches the agent's endpoint from the ARM resource and calls it with a token
# for DATA_PLANE_SCOPE. Behavior the description can't express, such
# as --agent-url, waiting for the agent's reply and readable errors, is in
# src/sre/azext_sre/data_plane.py. DATA_PLANE_VERSION must match the @info
# version in main.tsp, which names the Swagger's version folder; the generator
# fails if they differ.
DATA_PLANE_VERSION = "2026-11-20-preview"
DATA_PLANE_SCOPE = "https://azuresre.dev/.default"
DATA_PLANE_ARM_RESOURCE = "/subscriptions/{}/resourcegroups/{}/providers/microsoft.app/agents/{}"
DATA_PLANE_ENDPOINT_PROPERTY = "properties.agentEndpoint"
DATA_PLANE_AGENT_NAME_ARG = "$Client.Endpoint.Path.agentName"

# Final names of the data-plane commands, keyed by (resource id, HTTP method).
DATA_PLANE_COMMANDS = {
    ("/api/v1/threads", "get"): ("sre", "thread", "list"),
    ("/api/v1/threads", "post"): ("sre", "thread", "create"),
    ("/api/v1/threads/needsattention", "get"): ("sre", "thread", "list-needs-attention"),
    ("/api/v1/threads/{}", "get"): ("sre", "thread", "show"),
    ("/api/v1/threads/{}/messages", "get"): ("sre", "thread", "list-messages"),
    ("/api/v1/threads/{}/messages", "post"): ("sre", "thread", "send"),
    ("/api/v2/extendedagent/agents/{}", "get"): ("sre", "thread", "show-subagent"),
}
# Commands generated without @register_command: data_plane.py calls them for
# 'thread list --needs-attention' and to check 'thread create --subagent'.
DATA_PLANE_UNREGISTERED_COMMANDS = (
    ("sre", "thread", "list-needs-attention"),
    ("sre", "thread", "show-subagent"),
)
DATA_PLANE_PREVIEW_GROUPS = (
    ("sre", "thread"),
)
# Object arguments flattened into individual options:
# {command: {object arg var: {sub arg var: options}}}.
DATA_PLANE_FLATTEN_ARGS = {
    ("sre", "thread", "create"): {
        "$body.startMessage": {
            "$body.startMessage.text": ["message"],
            "$body.startMessage.agent": ["subagent"],
        },
    },
}
# Argument options and help, keyed by command and argument variable. An empty
# group puts the argument with the others instead of under its body object's
# name. Help given here replaces the description in main.tsp, so give it only
# where the command needs other words.
_THREAD_ID_ARG = {"options": ["t", "thread-id"]}
DATA_PLANE_ARGS = {
    (("sre", "thread", "show"), "$Path.threadId"): _THREAD_ID_ARG,
    (("sre", "thread", "list-messages"), "$Path.threadId"): _THREAD_ID_ARG,
    (("sre", "thread", "send"), "$Path.threadId"): _THREAD_ID_ARG,
    (("sre", "thread", "create"), "$body.startMessage.text"): {"group": ""},
    (("sre", "thread", "create"), "$body.startMessage.agent"): {
        "group": "",
        "help": {"short": "Send the first message to this subagent instead of the main agent."},
    },
    (("sre", "thread", "send"), "$body.text"): {
        "options": ["message"],
        "group": "",
        "help": {"short": "The message to send."},
    },
    (("sre", "thread", "list"), "$Query.top"): {"help": {"short": "Maximum number of threads to list."}},
    (("sre", "thread", "list"), "$Query.filter"): {
        "help": {
            "short": "OData filter for anything the other options don't cover, such as \"source eq 'Incident'\".",
        },
    },
    (("sre", "thread", "list-messages"), "$Query.top"): {
        "help": {"short": "Maximum number of messages to list. Without it, every message is listed."},
    },
}


def _data_plane_roles(name: str) -> str:
    """Name the roles in READ_ROLES or WRITE_ROLES in data_plane.py, as "A, B or C".

    data_plane.py names the same roles in a 403, so the help and the errors can't disagree. It's read as text
    because importing it needs Azure CLI.
    """
    path = Path(__file__).resolve().parents[1] / "src" / EXTENSION_NAME / f"azext_{EXTENSION_NAME}" / "data_plane.py"
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and any(getattr(target, "id", None) == name for target in node.targets):
            roles = [role for role, _ in ast.literal_eval(node.value)]
            return roles[0] if len(roles) == 1 else f"{', '.join(roles[:-1])} or {roles[-1]}"
    raise SystemExit(f"{name} not found in {path}")


_READ_ROLES = _data_plane_roles("READ_ROLES")
_WRITE_ROLES = _data_plane_roles("WRITE_ROLES")
_READ_ROLE_HELP = f"Needs a running agent and any SRE Agent role on it: {_READ_ROLES}."
_WRITE_ROLE_HELP = f"Needs a running agent and the SRE Agent {_WRITE_ROLES} role on it."
DATA_PLANE_GROUP_HELP = {
    ("sre", "thread"): {
        "short": "Chat with an SRE Agent in conversation threads.",
        # One line: aaz-dev adds a stray backslash between the lines of a group's help.
        "lines": [
            "These commands call the agent's own API, so the agent must be running and you need an SRE Agent "
            f"role on it. Reading threads takes any SRE Agent role; starting or continuing one takes {_WRITE_ROLES}. "
            "For an agent outside your subscription, pass its endpoint with --agent-url instead of --resource-group "
            "and --agent-name.",
        ],
    },
}
DATA_PLANE_COMMAND_HELP = {
    ("sre", "thread", "list"): {
        "short": "List threads, most recently active first.",
        "lines": [
            "--filter takes an OData filter on fields such as source, title, id, incidentId, incidentStatus, "
            "threadOrigin, agentMode, favorite and modelTier, or on nested fields such as "
            "incidentDetails/investigationStatus. With --title-contains too, a thread must match both.",
            "--needs-attention lists what's waiting on you across the agent instead, such as agent commands "
            "that need approval. It returns those items, not threads, and ignores the other options.",
            _READ_ROLE_HELP,
        ],
    },
    ("sre", "thread", "show"): {
        "short": "Show a thread.",
        "lines": [_READ_ROLE_HELP],
    },
    ("sre", "thread", "create"): {
        "short": "Start a thread and wait for the agent's reply.",
        "lines": [
            "Prints the thread's ID, the agent's state and its reply. With --no-wait it prints the new thread "
            "as soon as it exists; run 'az sre thread wait' to wait for the reply later.",
            "--subagent sends only the first message to that subagent; later messages go to the main agent. The "
            "CLI checks that the subagent exists first, because the service would ignore an unknown name.",
            _WRITE_ROLE_HELP,
        ],
    },
    ("sre", "thread", "send"): {
        "short": "Send a message to a thread and wait for the agent's reply.",
        "lines": [
            "The agent takes one message at a time. While it's still working on the thread, run "
            "'az sre thread wait' first.",
            "When the agent is waiting for your answer to its question, the message answers it.",
            "When the agent is waiting for an approval, the message cancels the pending approvals and the commands "
            "waiting on them, so the command asks first. --yes skips the question.",
            _WRITE_ROLE_HELP,
        ],
    },
    ("sre", "thread", "list-messages"): {
        "short": "List a thread's messages, oldest first.",
        "lines": [
            "A reply the agent is still writing is left out until it's complete.",
            _READ_ROLE_HELP,
        ],
    },
    ("sre", "thread", "list-needs-attention"): {
        "short": "List the items waiting on you across the agent. Called by 'sre thread list --needs-attention'.",
    },
    ("sre", "thread", "show-subagent"): {
        "short": "Show a subagent through the agent's API. Called by 'sre thread create --subagent'.",
    },
}
DATA_PLANE_EXAMPLES = {
    ("sre", "thread", "list"): [
        {
            "name": "List the 10 most recently active threads",
            "commands": ["sre thread list -g myrg --agent-name myagent --top 10"],
        },
        {
            "name": "List incident threads whose title mentions checkout",
            "commands": [
                "sre thread list -g myrg --agent-name myagent --filter \"source eq 'Incident'\" "
                "--title-contains checkout",
            ],
        },
        {
            "name": "List what's waiting on you, such as agent commands to approve",
            "commands": ["sre thread list -g myrg --agent-name myagent --needs-attention"],
        },
    ],
    ("sre", "thread", "show"): [
        {
            "name": "Show a thread",
            "commands": ["sre thread show -g myrg --agent-name myagent --thread-id <thread-id>"],
        },
    ],
    ("sre", "thread", "create"): [
        {
            "name": "Ask the agent a question and wait for its reply",
            "commands": [
                "sre thread create -g myrg --agent-name myagent --message \"Why is checkout slow?\"",
            ],
        },
        {
            "name": "Start a thread with a subagent and return without waiting",
            "commands": [
                "sre thread create -g myrg --agent-name myagent --message \"Triage alert 42\" "
                "--subagent triage --no-wait",
            ],
        },
        {
            "name": "Start a thread on an agent shared with you",
            "commands": [
                "sre thread create --agent-url https://myagent.<hash>.eastus2.azuresre.ai "
                "--message \"What changed in the last hour?\"",
            ],
        },
    ],
    ("sre", "thread", "send"): [
        {
            "name": "Ask a follow-up question and wait for the reply",
            "commands": [
                "sre thread send -g myrg --agent-name myagent --thread-id <thread-id> "
                "--message \"Check the last deployment too.\"",
            ],
        },
    ],
    ("sre", "thread", "list-messages"): [
        {
            "name": "List a thread's messages",
            "commands": ["sre thread list-messages -g myrg --agent-name myagent --thread-id <thread-id>"],
        },
        {
            "name": "Print only the last message's text",
            "commands": [
                "sre thread list-messages -g myrg --agent-name myagent --thread-id <thread-id> "
                "--query \"[-1].text\" -o tsv",
            ],
        },
    ],
    ("sre", "thread", "list-needs-attention"): [],
    ("sre", "thread", "show-subagent"): [],
}

# Examples for `wait` commands, which aaz-dev synthesizes during CLI generation
# (they have no command model to carry examples).
WAIT_COMMAND_EXAMPLES = {
    ("sre", "agent", "wait"): [
        {
            "name": "Wait until the agent finishes provisioning",
            "commands": ["sre agent wait -g myrg --agent-name myagent --created"],
        },
    ],
}


def repository_root() -> Path:
    return Path(__file__).resolve().parents[1]


def run(command, **kwargs) -> None:
    print("+ " + " ".join(str(part) for part in command), flush=True)
    if subprocess.run([str(part) for part in command], check=False, **kwargs).returncode != 0:
        # The command has printed why; a traceback here would bury that.
        raise SystemExit("Stopped: the command above failed.")


def aaz_dev_python(aaz_dev: str) -> Path:
    """Return the interpreter of the environment aaz-dev is installed in."""
    executable = shutil.which(aaz_dev) or aaz_dev
    bin_dir = Path(executable).resolve().parent
    for name in ("python.exe", "python", "python3"):
        candidate = bin_dir / name
        if candidate.is_file():
            return candidate
    raise SystemExit(f"Cannot find the Python interpreter next to aaz-dev ({executable}).")


def verify_generation_inputs(python: Path, aaz_repo: Path) -> None:
    version = subprocess.check_output(
        [str(python), "-c", "import importlib.metadata as m; print(m.version('aaz-dev'))"],
        text=True,
    ).strip()
    if version != AAZ_DEV_VERSION:
        raise SystemExit(f"Expected aaz-dev {AAZ_DEV_VERSION}, found {version}.")
    result = subprocess.run(
        ["git", "-C", str(aaz_repo), "cat-file", "-e", f"{AAZ_REPO_COMMIT}^{{commit}}"],
        check=False,
    )
    if result.returncode != 0:
        raise SystemExit(f"Azure/aaz checkout {aaz_repo} does not contain commit {AAZ_REPO_COMMIT}.")


def remove_tree(path: Path) -> None:
    """Delete path, including files past Windows' 260-character limit."""
    target = str(Path(path).resolve())
    if os.name == "nt" and not target.startswith("\\\\?\\"):
        target = "\\\\?\\" + target
    shutil.rmtree(target, ignore_errors=True)


def sync_generated_tree(generated: Path, destination: Path) -> None:
    """Replace destination with generated, writing every file with LF endings."""
    if destination.exists():
        shutil.rmtree(destination)
    for source in sorted(generated.rglob("*")):
        if source.is_dir() or "__pycache__" in source.parts:
            continue
        target = destination / source.relative_to(generated)
        target.parent.mkdir(parents=True, exist_ok=True)
        text = source.read_text(encoding="utf-8").replace("\r\n", "\n")
        target.write_text(text, encoding="utf-8", newline="\n")


def compile_data_plane_spec(root: Path) -> None:
    """Rewrite the agent data-plane Swagger from its TypeSpec, so aaz-dev reads the current description."""
    run([sys.executable, root / "scripts" / "compile_data_plane_spec.py"], cwd=root)


def regenerate_cli_reference(root: Path) -> None:
    try:
        import azure.cli.core  # noqa: F401  pylint: disable=unused-import,import-outside-toplevel
    except ImportError:
        print(
            "azure-cli-core is not installed in this interpreter; skipped docs/cli-reference.md. "
            "Run scripts/generate_cli_reference.py with an Azure CLI environment.",
            file=sys.stderr,
        )
        return
    run([sys.executable, root / "scripts" / "generate_cli_reference.py"], cwd=root)


def generate(aaz_dev: str, aaz_repo: Path, root: Path) -> None:
    compile_data_plane_spec(root)
    python = aaz_dev_python(aaz_dev)
    verify_generation_inputs(python, aaz_repo)
    # Scratch space lives under the (gitignored) build/ directory of this repo.
    work_root = root / "build" / "aaz-generation"
    # Delete first, then prune, so a worktree left registered by an interrupted run is dropped.
    remove_tree(work_root)
    subprocess.run(["git", "-C", str(aaz_repo), "worktree", "prune"], check=False)
    # Azure/aaz has paths longer than Windows' 260-character limit.
    git_aaz = ["git", "-C", aaz_repo, "-c", "core.longpaths=true"]
    try:
        aaz_worktree = work_root / "aaz"
        cli_output = work_root / "cli"
        cli_output.mkdir(parents=True)
        run([*git_aaz, "worktree", "add", "--detach", "--quiet", aaz_worktree, AAZ_REPO_COMMIT])
        try:
            env = dict(os.environ, PYTHONHASHSEED="0", PYTHONUTF8="1")
            run(
                [
                    python,
                    Path(__file__).resolve(),
                    "--in-aaz-dev",
                    json.dumps(
                        {
                            "aaz_path": str(aaz_worktree),
                            "swagger_module_path": str(root / SPEC_MODULE_PATH),
                            "cli_extension_path": str(cli_output),
                            "data_plane_workspace_path": str(work_root / "data-plane-workspace"),
                        }
                    ),
                ],
                env=env,
            )
        finally:
            run([*git_aaz, "worktree", "remove", "--force", aaz_worktree])
        sync_generated_tree(
            cli_output / "src" / EXTENSION_NAME / f"azext_{EXTENSION_NAME}" / "aaz",
            root / GENERATED_AAZ_PATH,
        )
    finally:
        remove_tree(work_root)
    regenerate_cli_reference(root)


# ---------------------------------------------------------------------------
# The functions below run inside the aaz-dev interpreter (--in-aaz-dev).
# ---------------------------------------------------------------------------


def _configure_aaz_dev(paths: dict) -> None:
    # Importing aaz_dev puts the aaz-dev sources on sys.path.
    import aaz_dev  # noqa: F401  pylint: disable=unused-import,import-outside-toplevel
    from utils.config import Config  # pylint: disable=import-error,import-outside-toplevel

    Config.AAZ_PATH = paths["aaz_path"]
    Config.SWAGGER_PATH = None
    Config.SWAGGER_MODULE_PATH = paths["swagger_module_path"]
    Config.DEFAULT_SWAGGER_MODULE = SWAGGER_MODULE
    Config.DEFAULT_RESOURCE_PROVIDER = RESOURCE_PROVIDER
    Config.CLI_EXTENSION_PATH = paths["cli_extension_path"]


def _tag_resource_map():
    # pylint: disable=import-error,import-outside-toplevel
    from swagger.controller.specs_manager import SwaggerSpecsManager
    from utils.config import Config

    swagger_specs = SwaggerSpecsManager()
    module_manager = swagger_specs.get_module_manager(Config.DEFAULT_PLANE, SWAGGER_MODULE)
    rp = module_manager.get_openapi_resource_provider(RESOURCE_PROVIDER)
    resource_map = rp.get_resource_map_by_tag(SWAGGER_TAG)
    if not resource_map:
        raise SystemExit(f"Swagger tag {SWAGGER_TAG} has no resources.")
    selected = {}
    for resource_id, version_map in resource_map.items():
        if resource_id in EXCLUDED_RESOURCES:
            continue
        versions = list(version_map)
        if versions != [API_VERSION]:
            raise SystemExit(f"Unexpected API versions for {resource_id}: {versions}")
        selected[resource_id] = API_VERSION
    missing = set(EXCLUDED_RESOURCES) - set(resource_map)
    if missing:
        raise SystemExit(f"Excluded resources not found in the Swagger: {sorted(missing)}")
    return swagger_specs, selected


def _generate_command_models() -> list:
    """Mirror `aaz-dev command-model generate-from-swagger`, shaping the command tree before export."""
    # pylint: disable=import-error,import-outside-toplevel
    from command.controller.specs_manager import AAZSpecsManager
    from command.controller.workspace_manager import WorkspaceManager
    from command.model.configuration import CMDHelp
    from swagger.utils.source import SourceTypeEnum
    from utils.config import Config

    swagger_specs, resources = _tag_resource_map()
    ws = WorkspaceManager.new(
        name=EXTENSION_NAME,
        plane=Config.DEFAULT_PLANE,
        folder=WorkspaceManager.IN_MEMORY,
        mod_names=SWAGGER_MODULE,
        resource_provider=RESOURCE_PROVIDER,
        swagger_manager=swagger_specs,
        aaz_manager=AAZSpecsManager(),
        source=SourceTypeEnum.OpenAPI,
    )
    ws.add_new_resources_by_swagger(
        mod_names=SWAGGER_MODULE,
        version=API_VERSION,
        resources=[{"id": resource_id} for resource_id in resources],
    )

    for names, new_names in WORKSPACE_GROUP_RENAMES:
        ws.rename_command_tree_node(*names, new_node_names=list(new_names))
    for names, new_names in WORKSPACE_COMMAND_RENAMES:
        ws.rename_command_tree_leaf(*names, new_leaf_names=list(new_names))
    for names in WORKSPACE_GROUP_DELETES:
        if not ws.delete_command_tree_node(*names):
            raise SystemExit(f"Command group not found: {' '.join(names)}")
    for names, help_data in WORKSPACE_GROUP_HELP.items():
        ws.update_command_tree_node_help(*names, help=help_data)
    for (names, arg_var), options in WORKSPACE_ARG_OPTIONS.items():
        leaf = ws.find_command_tree_leaf(*names)
        if leaf is None:
            raise SystemExit(f"Command not found: {' '.join(names)}")
        cfg_editor = ws.load_cfg_editor_by_command(leaf)
        arg, _ = cfg_editor.find_arg_by_var(*names, arg_var=arg_var)
        if arg is None:
            raise SystemExit(f"Argument {arg_var} not found in {' '.join(names)}")
        cfg_editor.update_arg_by_var(*names, arg_var=arg_var, options=options)

    unexpected = [
        node.names for node in ws.iter_command_tree_nodes()
        if node is not ws.ws.command_tree and node.names[0] != "sre"
    ]
    if unexpected:
        raise SystemExit(f"Command groups outside 'sre': {unexpected}")

    # Same defaults as generate-from-swagger: short summaries and Swagger
    # examples, generated after renaming so examples use the final names.
    for node in ws.iter_command_tree_nodes():
        if not node.help:
            node.help = CMDHelp()
        if not node.help.short:
            node.help.short = f"Manage {node.names[-1]}"
    for leaf in ws.iter_command_tree_leaves():
        if not leaf.help:
            leaf.help = CMDHelp()
        if not leaf.help.short:
            name = leaf.names[-1]
            leaf.help.short = f"{name[0].upper() + name[1:]} {leaf.names[-2]}"
        command = ws.load_cfg_editor_by_command(leaf).find_command(*leaf.names)
        leaf.examples = ws.generate_examples_by_swagger(leaf, command)

    ws.generate_to_aaz()
    return [(Config.DEFAULT_PLANE, resource_id, version) for resource_id, version in resources.items()]


@contextlib.contextmanager
def _constant_query_parameters():
    """Send each required query parameter whose enum has one value as that constant, as AutoRest does.

    aaz-dev only does this for api-version, so a parameter such as the thread
    list's fixed sort order would otherwise become a command option.
    """
    # pylint: disable=import-error,import-outside-toplevel,protected-access
    from command.model.configuration import CMDSchemaDefault
    from swagger.controller.command_generator import _CommandGenerator

    set_api_version = _CommandGenerator._set_api_version_parameter

    def set_parameters(request, api_version):
        found = set_api_version(request, api_version)
        query = request.query
        for param in list(query.params or []) if query else []:
            enum = getattr(param, "enum", None)
            if param.required and enum and len(enum.items) == 1:
                param.default = CMDSchemaDefault()
                param.default.value = enum.items[0].value
                param.read_only = True
                param.const = True
                query.params.remove(param)
                query.consts = [*(query.consts or []), param]
        return found

    _CommandGenerator._set_api_version_parameter = staticmethod(set_parameters)
    try:
        yield
    finally:
        _CommandGenerator._set_api_version_parameter = staticmethod(set_api_version)


def _generate_data_plane_command_models(workspace_path: str) -> list:
    """Build the agent data-plane commands in a second workspace exported to the same aaz tree.

    The workspace is disk-backed because aaz-dev only exports a data-plane
    client configuration from one.
    """
    # pylint: disable=import-error,import-outside-toplevel
    from command.controller.specs_manager import AAZSpecsManager
    from command.controller.workspace_manager import WorkspaceManager
    from command.model.configuration import CMDCommandExample, CMDHelp
    from swagger.controller.specs_manager import SwaggerSpecsManager
    from swagger.utils.source import SourceTypeEnum
    from utils.plane import PlaneEnum
    from utils.stage import AAZStageEnum

    plane = PlaneEnum.Data(RESOURCE_PROVIDER)
    swagger_specs = SwaggerSpecsManager()
    rp = swagger_specs.get_module_manager(plane, SWAGGER_MODULE).get_openapi_resource_provider(RESOURCE_PROVIDER)
    resource_map = rp.get_resource_map()
    resource_ids = sorted(resource_map)
    expected = sorted({resource_id for resource_id, _ in DATA_PLANE_COMMANDS})
    if resource_ids != expected:
        raise SystemExit(f"Unexpected data-plane resources: {resource_ids}, expected {expected}")
    for resource_id in resource_ids:
        versions = list(resource_map[resource_id])
        if versions != [DATA_PLANE_VERSION]:
            raise SystemExit(
                f"Unexpected data-plane API versions for {resource_id}: {[str(v) for v in versions]}. "
                f"DATA_PLANE_VERSION ({DATA_PLANE_VERSION}) must match the @info version in main.tsp, and the "
                "Swagger folder of any other version must be deleted."
            )

    ws = WorkspaceManager.new(
        name=f"{EXTENSION_NAME}-data-plane",
        plane=plane,
        folder=workspace_path,
        mod_names=SWAGGER_MODULE,
        resource_provider=RESOURCE_PROVIDER,
        swagger_manager=swagger_specs,
        aaz_manager=AAZSpecsManager(),
        source=SourceTypeEnum.OpenAPI,
    )
    client_cfg_editor = ws.create_cfg_editor(
        auth={"aad": {"scopes": [DATA_PLANE_SCOPE]}},
        arm_resource={
            "module": SWAGGER_MODULE,
            "version": API_VERSION,
            "id": DATA_PLANE_ARM_RESOURCE,
            "subresource": DATA_PLANE_ENDPOINT_PROPERTY,
        },
    )
    # aaz-dev puts the agent lookup's arguments in a "Client" group; show them
    # with the other arguments, as the ARM commands do.
    client_cfg_editor.cfg.arg_group.name = ""
    for arg in client_cfg_editor.cfg.arg_group.args:
        arg.group = ""
    if not client_cfg_editor.find_arg_by_var(arg_var=DATA_PLANE_AGENT_NAME_ARG):
        raise SystemExit(f"Client argument {DATA_PLANE_AGENT_NAME_ARG} not found")
    client_cfg_editor.update_arg_by_var(DATA_PLANE_AGENT_NAME_ARG, help={"short": "Name of the SRE Agent."})
    with _constant_query_parameters():
        ws.add_new_resources_by_swagger(
            mod_names=SWAGGER_MODULE,
            version=DATA_PLANE_VERSION,
            resources=[{"id": resource_id, "options": {"update_by": "None"}} for resource_id in resource_ids],
        )

    renamed = set()
    for leaf in list(ws.iter_command_tree_leaves()):
        command = ws.load_cfg_editor_by_command(leaf).find_command(*leaf.names)
        key = (leaf.resources[0].id, command.operations[0].http.request.method.lower())
        if key not in DATA_PLANE_COMMANDS:
            raise SystemExit(f"Unmapped data-plane operation: {key}")
        ws.rename_command_tree_leaf(*leaf.names, new_leaf_names=list(DATA_PLANE_COMMANDS[key]))
        renamed.add(key)
    if renamed != set(DATA_PLANE_COMMANDS):
        raise SystemExit(f"Data-plane operations not found: {sorted(set(DATA_PLANE_COMMANDS) - renamed)}")
    # Renaming the leaves leaves the Swagger-derived 'app api ...' groups empty.
    if not ws.delete_command_tree_node("app"):
        raise SystemExit("Data-plane command group not found: app")

    for names, flatten in DATA_PLANE_FLATTEN_ARGS.items():
        cfg_editor = ws.load_cfg_editor_by_command(ws.find_command_tree_leaf(*names))
        for arg_var, sub_args_options in flatten.items():
            cfg_editor.flatten_arg(*names, arg_var=arg_var, sub_args_options=sub_args_options)
    for (names, arg_var), changes in DATA_PLANE_ARGS.items():
        cfg_editor = ws.load_cfg_editor_by_command(ws.find_command_tree_leaf(*names))
        arg, _ = cfg_editor.find_arg_by_var(*names, arg_var=arg_var)
        if arg is None:
            raise SystemExit(f"Argument {arg_var} not found in {' '.join(names)}")
        cfg_editor.update_arg_by_var(*names, arg_var=arg_var, **changes)

    # The data-plane workspace also writes the shared 'sre' group; keep its help.
    ws.update_command_tree_node_help("sre", help=WORKSPACE_GROUP_HELP[("sre",)])
    for names, help_data in DATA_PLANE_GROUP_HELP.items():
        ws.update_command_tree_node_help(*names, help=help_data)
    for names in DATA_PLANE_PREVIEW_GROUPS:
        ws.update_command_tree_node_stage(*names, stage=AAZStageEnum.Preview)
    unexpected = [
        node.names for node in ws.iter_command_tree_nodes()
        if node is not ws.ws.command_tree and node.names[0] != "sre"
    ]
    if unexpected:
        raise SystemExit(f"Data-plane command groups outside 'sre': {unexpected}")
    for leaf in ws.iter_command_tree_leaves():
        names = tuple(leaf.names)
        leaf.help = CMDHelp(DATA_PLANE_COMMAND_HELP[names])
        leaf.examples = [CMDCommandExample(example) for example in DATA_PLANE_EXAMPLES[names]] or None

    ws.generate_to_aaz()
    return [(plane, resource_id, DATA_PLANE_VERSION) for resource_id in resource_ids]


def _generate_cli_code(resources: list) -> None:
    """Mirror `aaz-dev cli generate-by-swagger-tag` for the selected resources."""
    # pylint: disable=import-error,import-outside-toplevel,protected-access
    from cli.api._cmds import _build_profile
    from cli.controller.az_atomic_profile_builder import AzAtomicProfileBuilder
    from cli.controller.az_module_manager import AzExtensionManager
    from cli.model.atomic import CLICommandExample
    from command.controller.specs_manager import AAZSpecsManager
    from utils.config import Config

    complete_wait_info = AzAtomicProfileBuilder._complete_command_wait_info.__func__

    def complete_wait_info_with_examples(cls, command_group):
        wait_command = complete_wait_info(cls, command_group)
        examples = WAIT_COMMAND_EXAMPLES.get(tuple(wait_command.names)) if wait_command else None
        if examples:
            wait_command.help.examples = [CLICommandExample(example) for example in examples]
        return wait_command

    AzAtomicProfileBuilder._complete_command_wait_info = classmethod(complete_wait_info_with_examples)

    aaz_specs = AAZSpecsManager()
    commands_map = {}
    for plane, resource_id, version in resources:
        cfg_reader = aaz_specs.load_resource_cfg_reader(plane, resource_id, version)
        if not cfg_reader:
            raise SystemExit(f"Command models missing in aaz for {resource_id} {version}")
        for cmd_names, command in cfg_reader.iter_commands():
            commands_map[tuple(cmd_names)] = command.version

    manager = AzExtensionManager()
    if not manager.has_module(EXTENSION_NAME):
        manager.create_new_mod(EXTENSION_NAME)
    module = manager.load_module(EXTENSION_NAME)
    profile = _build_profile(Config.CLI_DEFAULT_PROFILE, commands_map)
    for names in DATA_PLANE_UNREGISTERED_COMMANDS:
        group = profile
        for name in names[:-1]:
            group = group.command_groups[name]
        group.commands[names[-1]].registered = False
    module.profiles[profile.name] = profile
    manager.update_module(EXTENSION_NAME, module.profiles)


def run_in_aaz_dev(paths: dict) -> None:
    _configure_aaz_dev(paths)
    resources = _generate_command_models()
    resources += _generate_data_plane_command_models(paths["data_plane_workspace_path"])
    _generate_cli_code(resources)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Regenerate the AAZ code of the az sre extension.")
    parser.add_argument("--aaz-repo", type=Path, help="Path to a local Azure/aaz checkout.")
    parser.add_argument("--aaz-dev", default="aaz-dev", help="Path to the aaz-dev executable.")
    parser.add_argument("--in-aaz-dev", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not args.in_aaz_dev and not args.aaz_repo:
        parser.error("--aaz-repo is required")
    return args


def main() -> None:
    args = parse_args()
    if args.in_aaz_dev:
        run_in_aaz_dev(json.loads(args.in_aaz_dev))
        return
    generate(aaz_dev=args.aaz_dev, aaz_repo=args.aaz_repo.resolve(), root=repository_root())


if __name__ == "__main__":
    main()
