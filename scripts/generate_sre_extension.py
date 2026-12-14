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
import importlib.util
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


def _load_extension_module(name):
    """One of the extension's modules that import nothing, loaded by path because importing the azext_sre package
    needs Azure CLI: roles.py, so the help names the roles data_plane.py names in a 403, and data_plane_text.py, which
    holds the help text and values data_plane.py or custom.py uses too."""
    path = Path(__file__).resolve().parents[1] / "src" / EXTENSION_NAME / f"azext_{EXTENSION_NAME}" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"azext_{EXTENSION_NAME}_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_ROLES = _load_extension_module("roles")
_TEXT = _load_extension_module("data_plane_text")


def _group_help(doc):
    """A group's help from its text in data_plane_text.py, which custom.py's class for the group takes as its
    docstring: the first line, as Azure CLI reads a docstring, then the others on one line, since aaz-dev adds a stray
    backslash between the lines of a group's help."""
    lines = [line.strip() for line in doc.splitlines() if line.strip()]
    return {"short": lines[0], "lines": [" ".join(lines[1:])]} if len(lines) > 1 else {"short": lines[0]}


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
    ("sre", "connector"): _group_help(_TEXT.CONNECTOR_GROUP_HELP),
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
    ("/api/v1/threads/{}", "delete"): ("sre", "thread", "delete"),
    ("/api/v1/threads/{}/cancel", "post"): ("sre", "thread", "cancel"),
    ("/api/v1/threads/{}/title", "post"): ("sre", "thread", "rename"),
    ("/api/v1/threads/{}/messages", "get"): ("sre", "thread", "list-messages"),
    ("/api/v1/threads/{}/messages", "post"): ("sre", "thread", "send"),
    ("/api/v1/threads/threadscountbystatus", "get"): ("sre", "incident", "count"),
    ("/api/v1/threads/byalertid/{}", "get"): ("sre", "incident", "show-by-alert-id"),
    ("/api/v1/threads/incidents", "post"): ("sre", "incident", "create"),
    ("/api/v1/{}/{}/{}/status", "get"): ("sre", "approval", "show-command"),
    ("/api/v1/{}/{}/{}/action", "post"): ("sre", "approval", "approve"),
    ("/api/v1/agentidentity/oboscope", "get"): ("sre", "approval", "show-obo-scope"),
    ("/api/v2/extendedagent/agents/{}", "get"): ("sre", "thread", "show-subagent"),
    ("/api/v1/agentmemory/documents", "get"): ("sre", "knowledge", "search"),
    ("/api/v1/agentmemory/status", "get"): ("sre", "knowledge", "show-status"),
    ("/api/v1/agentmemory/indexer-status", "get"): ("sre", "knowledge", "show-indexer-status"),
    ("/api/v1/agentmemory/files", "get"): ("sre", "knowledge", "file", "list"),
    ("/api/v1/scheduledtasks", "get"): ("sre", "automation", "scheduled-task", "list-ids"),
    ("/api/v1/scheduledtasks/{}/execute", "post"): ("sre", "automation", "scheduled-task", "run"),
    ("/api/v1/scheduledtasks/{}/executions", "get"): ("sre", "automation", "scheduled-task", "list-runs"),
    ("/api/v2/extendedagent/connectors/{}", "get"): ("sre", "connector", "show-definition"),
    ("/api/v2/extendedagent/connectors/{}/testconnection", "post"): ("sre", "connector", "test"),
    ("/api/v2/extendedagent/connectors/{}/status", "get"): ("sre", "connector", "show-status"),
    ("/api/v1/threads/{}/hooks", "get"): ("sre", "thread", "hook", "list"),
    ("/api/v1/threads/{}/hooks/{}/activate", "post"): ("sre", "thread", "hook", "enable"),
    ("/api/v1/threads/{}/hooks/{}/deactivate", "post"): ("sre", "thread", "hook", "disable"),
    ("/api/v1/threads/{}/agentmode", "post"): ("sre", "thread", "update"),
    ("/api/files/{}/{}", "get"): ("sre", "thread", "download-file"),
    ("/api/v1/approvals/{}/{}/decision", "post"): ("sre", "approval", "decide"),
    ("/api/v1/agentmemory/rebuildindex", "post"): ("sre", "knowledge", "reindex"),
    ("/api/v1/agentmemory/document/{}", "delete"): ("sre", "knowledge", "file", "delete"),
    ("/api/v2/incidentmanagement/incidents/query", "post"): ("sre", "response-plan", "preview"),
    ("/api/v2/incidentmanagement/incidentfilters/{}", "get"): ("sre", "response-plan", "show-filter"),
    ("/api/v1/agents/{}/reports", "get"): ("sre", "live-report", "list"),
    ("/api/v1/agents/{}/reports/{}", "get"): ("sre", "live-report", "show"),
    ("/api/v1/agents/{}/reports/{}/versions", "get"): ("sre", "live-report", "list-versions"),
    ("/api/v1/agents/{}/reports/{}/versions/{}", "get"): ("sre", "live-report", "download"),
}
# CLI commands generated without @register_command: data_plane.py calls them to
# check 'thread create --subagent' and 'send --subagent', for
# 'incident show', for 'approval show', 'approve' and 'reject', for
# 'knowledge show-status', to find a scheduled task's ID by its name, to read
# the connector 'connector test' sends, and to read the plan
# 'response-plan preview --name' previews. custom.py's 'knowledge list' calls
# 'knowledge file list', through data_plane.py, for the index state of its
# knowledge sources.
DATA_PLANE_UNREGISTERED_COMMANDS = (
    ("sre", "thread", "show-subagent"),
    ("sre", "incident", "show-by-alert-id"),
    ("sre", "approval", "show-command"),
    ("sre", "approval", "show-obo-scope"),
    ("sre", "approval", "decide"),
    ("sre", "knowledge", "show-indexer-status"),
    ("sre", "automation", "scheduled-task", "list-ids"),
    ("sre", "connector", "show-definition"),
    ("sre", "response-plan", "show-filter"),
)
DATA_PLANE_PREVIEW_GROUPS = (
    ("sre", "thread"),
    ("sre", "thread", "hook"),
    ("sre", "incident"),
    ("sre", "approval"),
    ("sre", "knowledge", "file"),
    ("sre", "live-report"),
)
# The question a CLI command asks before it runs, which --yes skips. aaz-dev
# gives every delete CLI command a generic one. data_plane.py asks it through
# _asks_first, which fills in a {name} in braces with the value of that
# argument. Without a terminal, the error gives the same statement.
DATA_PLANE_CONFIRMATIONS = {
    ("sre", "thread", "delete"): f"{_TEXT.THREAD_DELETE_WARNING} Are you sure you want to delete it?",
    ("sre", "knowledge", "file", "delete"): (
        f"{_TEXT.KNOWLEDGE_FILE_DELETE_WARNING} Are you sure you want to delete the file from the agent's memory?"
    ),
}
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
_WRITE_ROLES = _ROLES.role_names(_ROLES.WRITE_ROLES)
_ADMIN_ROLES = _ROLES.role_names(_ROLES.ADMIN_ROLES)
_MEMORY_READ_ROLES = _ROLES.role_names(_ROLES.MEMORY_READ_ROLES)
_READ_ROLE_HELP = _ROLES.READ_ROLE_HELP
_WRITE_ROLE_HELP = _ROLES.WRITE_ROLE_HELP
_ADMIN_ROLE_HELP = _ROLES.ADMIN_ROLE_HELP
_MEMORY_READ_ROLE_HELP = _ROLES.MEMORY_READ_ROLE_HELP
_SCHEDULED_TASK_ROLE_HELP = _ROLES.SCHEDULED_TASK_ROLE_HELP
_CONNECTOR_READ_ROLE_HELP = _ROLES.CONNECTOR_READ_ROLE_HELP
_CONNECTOR_WRITE_ROLE_HELP = _ROLES.CONNECTOR_WRITE_ROLE_HELP
_LIVE_REPORT_ROLE_HELP = _ROLES.LIVE_REPORT_ROLE_HELP
_LIVE_REPORT_ROLES = _ROLES.role_names(_ROLES.LIVE_REPORT_ROLES)
# The --name that data_plane.py's _ScheduledTaskByName gives 'scheduled-task run' and 'list-runs'.
_SCHEDULED_TASK_NAME_HELP = (
    "--name is the task's name or its ID. When several tasks have the name, the error lists their IDs.")
# Argument options and help, keyed by command and argument variable. An empty
# group puts the argument with the others instead of under its body object's
# name. Help given here replaces the description in main.tsp, so give it only
# where the command needs other words.
_THREAD_ID_ARG = {"options": ["t", "thread-id"]}
_CONNECTOR_NAME_ARG = {"options": ["n", "name"]}
_HOOK_NAME_ARG = {
    "options": ["n", "name"],
    "help": {"short": "The hook's name, as 'az sre thread hook list' lists it. Case is ignored."},
}
_REPORT_ID_ARG = {
    "options": ["report-id"],
    "help": {"short": "The report's ID, which starts with livereport-, as 'az sre live-report list' lists it."},
}
DATA_PLANE_ARGS = {
    (("sre", "thread", "show"), "$Path.threadId"): _THREAD_ID_ARG,
    (("sre", "thread", "list-messages"), "$Path.threadId"): _THREAD_ID_ARG,
    (("sre", "thread", "send"), "$Path.threadId"): _THREAD_ID_ARG,
    (("sre", "thread", "cancel"), "$Path.threadId"): _THREAD_ID_ARG,
    (("sre", "thread", "rename"), "$Path.threadId"): _THREAD_ID_ARG,
    (("sre", "thread", "delete"), "$Path.threadId"): _THREAD_ID_ARG,
    (("sre", "thread", "create"), "$body.startMessage.text"): {
        "group": "",
        "help": {"short": f"The first message. {_TEXT.TEXT_VALUES_NOTE}"},
    },
    (("sre", "thread", "create"), "$body.startMessage.agent"): {
        "group": "",
        "help": {"short": "Send the first message to this subagent instead of the main agent."},
    },
    (("sre", "thread", "send"), "$body.text"): {
        "options": ["message"],
        "group": "",
        "help": {"short": f"The message to send. {_TEXT.TEXT_VALUES_NOTE}"},
    },
    (("sre", "thread", "send"), "$body.agent"): {
        "options": ["subagent"],
        "group": "",
        "help": {"short": "Send this message to this subagent instead of the main agent."},
    },
    (("sre", "thread", "rename"), "$body.title"): {
        "group": "",
        "help": {"short": f"The new title, up to 500 characters. {_TEXT.TEXT_VALUES_NOTE}"},
    },
    (("sre", "incident", "create"), "$body.title"): {
        "group": "",
        "help": {"short": f"The incident's title. {_TEXT.TEXT_VALUES_NOTE}"},
    },
    (("sre", "incident", "create"), "$body.description"): {
        "group": "",
        "help": {"short": f"What's wrong, for the agent to investigate. {_TEXT.TEXT_VALUES_NOTE}"},
    },
    (("sre", "incident", "create"), "$body.incidentId"): {
        "group": "",
        "help": {
            "short": "The incident's ID, such as its number on your incident platform. 'az sre incident show "
                     "--incident-id' finds the incident by it.",
        },
    },
    # The service's own default page size isn't known, so the CLI sends 25.
    (("sre", "thread", "list"), "$Query.top"): {
        "default": {"value": 25},
        "help": {
            "short": "Maximum number of threads to list. If there are more, a warning gives the --skip value that "
                     "lists the next ones.",
        },
    },
    (("sre", "thread", "list"), "$Query.filter"): {
        "help": {
            "short": "OData filter for anything the other options don't cover, such as \"source eq 'Incident'\". "
                     + _TEXT.TEXT_VALUES_NOTE,
        },
    },
    # Without orderby the service lists the oldest threads first.
    (("sre", "thread", "list"), "$Query.orderby"): {
        "default": {"value": _TEXT.DEFAULT_THREAD_ORDER},
        "help": {"short": "OData sort order, such as \"createdTimestamp desc\" or \"title\"."},
    },
    (("sre", "thread", "list-messages"), "$Query.top"): {
        "help": {"short": "Maximum number of messages to list. Without it, every message is listed."},
    },
    (("sre", "approval", "show-command"), "$Path.threadId"): _THREAD_ID_ARG,
    (("sre", "approval", "show-command"), "$Path.executionId"): {"options": ["approval-id"]},
    # Only 'thread create --subagent' and 'send --subagent' run it, so a value the agent's API refuses for its route
    # names the option they take.
    (("sre", "thread", "show-subagent"), "$Path.subagentName"): {"options": ["subagent"]},
    (("sre", "approval", "approve"), "$Path.threadId"): _THREAD_ID_ARG,
    (("sre", "approval", "approve"), "$Path.executionId"): {
        "options": ["approval-id"],
        "help": {"short": "The ID of the agent command or tool approval: its id in 'az sre approval list'."},
    },
    # Azure CLI's global --query takes the name the service gives this parameter.
    (("sre", "knowledge", "search"), "$Query.query"): {
        "options": ["text"],
        "help": {"short": f"What to search for. {_TEXT.TEXT_VALUES_NOTE}"},
    },
    (("sre", "connector", "test"), "$Path.connectorName"): _CONNECTOR_NAME_ARG,
    (("sre", "connector", "show-status"), "$Path.connectorName"): _CONNECTOR_NAME_ARG,
    (("sre", "thread", "hook", "list"), "$Path.threadId"): _THREAD_ID_ARG,
    (("sre", "thread", "hook", "enable"), "$Path.threadId"): _THREAD_ID_ARG,
    (("sre", "thread", "hook", "enable"), "$Path.hookName"): _HOOK_NAME_ARG,
    (("sre", "thread", "hook", "disable"), "$Path.threadId"): _THREAD_ID_ARG,
    (("sre", "thread", "hook", "disable"), "$Path.hookName"): _HOOK_NAME_ARG,
    (("sre", "thread", "update"), "$Path.threadId"): _THREAD_ID_ARG,
    (("sre", "thread", "update"), "$body.agentMode"): {
        "options": ["mode"],
        "group": "",
        "help": {
            "short": "Review: ask before actions such as Azure CLI writes. Autonomous: act without asking. ReadOnly: "
                     "only read.",
        },
    },
    (("sre", "thread", "download-file"), "$Path.threadId"): _THREAD_ID_ARG,
    (("sre", "thread", "download-file"), "$Path.filePath"): {
        "options": ["n", "name"],
        "help": {
            "short": "The file's name, its path in the thread, or the link to it in the agent's reply, which starts "
                     "with /api/files/.",
        },
    },
    (("sre", "approval", "decide"), "$Path.threadId"): _THREAD_ID_ARG,
    (("sre", "knowledge", "file", "list"), "$Query.prefix"): {
        "help": {"short": "Only the files whose names start with this, such as knowledge_."},
    },
    (("sre", "knowledge", "file", "delete"), "$Path.fileName"): {
        "options": ["n", "name"],
        "help": {"short": "The file's name, as 'az sre knowledge file list' lists it."},
    },
    (("sre", "response-plan", "show-filter"), "$Path.filterName"): {"options": ["n", "name"]},
    (("sre", "live-report", "show"), "$Path.reportId"): _REPORT_ID_ARG,
    (("sre", "live-report", "list-versions"), "$Path.reportId"): _REPORT_ID_ARG,
    (("sre", "live-report", "download"), "$Path.reportId"): _REPORT_ID_ARG,
    (("sre", "live-report", "download"), "$Path.versionNumber"): {
        "options": ["version"],
        "help": {"short": "The version to download, as 'az sre live-report list-versions' lists it. Default: the "
                          "current one."},
    },
}
# Minutes shown in approve's help; data_plane.py uses the same value in seconds.
_APPROVAL_WAIT_MINUTES = _TEXT.APPROVAL_TIMEOUT_SECONDS // 60
_AGENT_URL_HELP = (
    "For an agent outside your subscription, pass its endpoint with --agent-url instead of --resource-group and "
    "--agent-name."
)
DATA_PLANE_GROUP_HELP = {
    ("sre", "thread"): {
        "short": "Chat with an SRE Agent in conversation threads.",
        # One line: aaz-dev adds a stray backslash between the lines of a group's help.
        "lines": [
            "These CLI commands call the agent's own API, so the agent must be running and you need an SRE Agent "
            f"role on it. Reading threads takes any SRE Agent role and deleting one takes {_ADMIN_ROLES}; the other "
            f"CLI commands take {_WRITE_ROLES}. " + _AGENT_URL_HELP,
        ],
    },
    ("sre", "incident"): {
        "short": "Open and read the incidents an SRE Agent handles.",
        "lines": [
            "An incident is a thread with source Incident, which the agent opens for an incident from its incident "
            "platform and 'az sre incident create' opens; 'az sre thread' CLI commands read and continue it like any "
            "thread. These CLI commands call the agent's own API, so the agent must be running and you need an SRE "
            f"Agent role on it; any role can read incidents, and opening one takes {_WRITE_ROLES}. " + _AGENT_URL_HELP,
        ],
    },
    ("sre", "approval"): {
        "short": "Approve or reject what an SRE Agent waits to do.",
        "lines": [
            "In review mode, the agent can ask before it runs an agent command, such as an Azure CLI or kubectl "
            "call that changes resources, or before it uses a tool, such as Azure CLI writes under a permission "
            "rule that says ask. These CLI commands call the agent's own API, so the agent must be running and you "
            "need an SRE Agent role on it. Listing and showing take any SRE Agent role; approving or rejecting takes "
            f"{_ADMIN_ROLES}. " + _AGENT_URL_HELP,
        ],
    },
    ("sre", "thread", "hook"): {
        "short": "Turn an SRE Agent's hooks on or off for one thread.",
        "lines": [
            "Hooks are created for the whole agent with 'az sre hook create'. An on-demand hook runs only in the "
            "threads where it's turned on, and an always-on hook in every thread where it isn't turned off. These "
            "CLI commands call the agent's own API, so the agent must be running and you need an SRE Agent role on "
            f"it. Listing takes any SRE Agent role; turning a hook on or off takes {_WRITE_ROLES}. " + _AGENT_URL_HELP,
        ],
    },
    ("sre", "knowledge", "file"): {
        "short": "List and delete the files in an SRE Agent's memory.",
        "lines": [
            "The agent's memory holds the files of knowledge sources and files uploaded directly to the agent's API. "
            "These CLI commands call the agent's own API, so the agent must be running and you need an SRE Agent role "
            f"on it: listing takes {_MEMORY_READ_ROLES}, and deleting takes {_ADMIN_ROLES}. " + _AGENT_URL_HELP,
        ],
    },
    ("sre", "live-report"): {
        "short": "View the live reports an SRE Agent wrote.",
        "lines": [
            "A live report is a web page the agent writes and saves when you ask it to in a thread, such as with 'az "
            "sre thread create'; it can query the agent's connectors each time it's opened. These CLI commands list "
            "the reports and their versions, give each report's link in the SRE Agent portal, and download a "
            "version's HTML. They call the agent's own API, so the agent must be running and you need an SRE Agent "
            f"role on it: listing the reports takes any of them, and the others take {_LIVE_REPORT_ROLES}. "
            + _AGENT_URL_HELP,
        ],
    },
    # Groups whose class custom.py defines, which replaces the generated group when the extension loads. The class
    # and the generated group take their help from the same text in data_plane_text.py.
    ("sre", "connector"): WORKSPACE_GROUP_HELP[("sre", "connector")],
    ("sre", "knowledge"): _group_help(_TEXT.KNOWLEDGE_GROUP_HELP),
    ("sre", "automation"): _group_help(_TEXT.AUTOMATION_GROUP_HELP),
    ("sre", "automation", "scheduled-task"): _group_help(_TEXT.SCHEDULED_TASK_GROUP_HELP),
    ("sre", "response-plan"): _group_help(_TEXT.RESPONSE_PLAN_GROUP_HELP),
}
DATA_PLANE_COMMAND_HELP = {
    ("sre", "thread", "list"): {
        "short": "List threads, most recently active first.",
        "lines": [
            f"--filter takes an OData filter on fields such as {_TEXT.THREAD_FILTER_FIELDS}, or on nested fields "
            "such as incidentDetails/investigationStatus. With --title-contains too, a thread must match both.",
            _READ_ROLE_HELP,
        ],
    },
    ("sre", "thread", "list-needs-attention"): {
        "short": "List what's waiting on you across the agent.",
        "lines": [
            "Lists items such as agent commands that need approval and questions the agent asked, each with the ID "
            "of its thread. pendingOn says what an item waits for. The items aren't threads.",
            _READ_ROLE_HELP,
        ],
    },
    ("sre", "thread", "show"): {
        "short": "Show a thread.",
        "lines": [
            "Adds the thread's run state as state, which the thread itself doesn't have: Processing while the agent "
            "works on it, PendingApproval while it waits for an approval, Waiting while it waits for your answer to "
            "its question, and Idle otherwise.",
            _READ_ROLE_HELP,
        ],
    },
    ("sre", "thread", "create"): {
        "short": "Start a thread and wait for the agent's reply.",
        "lines": [
            "Prints the thread's ID, the agent's state and its reply. With --no-wait it prints the new thread "
            "as soon as it exists, with its ID as both id and threadId; run 'az sre thread wait' to wait for the "
            "reply later.",
            "--subagent sends only the first message to that subagent; later messages go to the main agent unless "
            "'az sre thread send --subagent' names it again. If the agent has no subagent by that name, the CLI "
            "command fails before it sends the message.",
            _WRITE_ROLE_HELP,
        ],
    },
    ("sre", "thread", "send"): {
        "short": "Send a message to a thread and wait for the agent's reply.",
        "lines": [
            "Prints the thread's ID, the agent's state and its reply. With --no-wait it prints the message as the "
            "service took it, with the thread's ID; run 'az sre thread wait' to wait for the reply later.",
            "The agent takes one message at a time. While it's still working on the thread, run "
            "'az sre thread wait' first.",
            "When the agent is waiting for your answer to its question, the message answers it.",
            "When the agent is waiting for an approval, the message cancels the pending approvals and the agent "
            "commands waiting on them, so the CLI command asks first. When the thread reads PendingApproval while an "
            "approved agent command runs, with nothing waiting for a decision, the CLI command sends the message "
            "without asking. When the thread reads PendingApproval with nothing running or waiting, the CLI command "
            "checks it again every second, and asks only if it still reads that way after "
            f"{_TEXT.NOT_STARTED_SECONDS} seconds. --yes skips the question and that wait.",
            "The CLI command warns that the reply may be the end of the turn before the message only if it saw an "
            "approved agent command from that turn run, before it sent the message or while it waits, and that agent "
            "command finished before the thread showed the agent starting on the message. It sees an agent command "
            "run only while the thread reads PendingApproval, and --yes skips its check before sending.",
            "--subagent sends only this message to that subagent; later messages go to the main agent unless they "
            "name it too. If the agent has no subagent by that name, the CLI command fails before it sends the "
            "message.",
            _WRITE_ROLE_HELP,
        ],
    },
    ("sre", "thread", "cancel"): {
        "short": "Stop the agent's current run on a thread.",
        "lines": [
            "The agent drops the reply it was writing. The CLI command then checks the thread until the agent has "
            "stopped, and prints the thread's ID and its state. It fails if the agent is still working after --timeout "
            f"seconds, {_TEXT.CANCEL_SECONDS} by default, and names the 'az sre thread wait' that keeps waiting. While "
            "the thread reads PendingApproval because an approved agent command runs, the CLI command keeps "
            "checking. After a message sent during that run, the thread can read Idle before the agent command "
            "ends: the CLI command then ends although the agent command still runs. Cancelling a thread the agent "
            "isn't working on changes nothing.",
            _WRITE_ROLE_HELP,
        ],
    },
    ("sre", "thread", "rename"): {
        "short": "Change a thread's title.",
        "lines": [_WRITE_ROLE_HELP],
    },
    ("sre", "thread", "delete"): {
        "short": "Delete a thread.",
        "lines": [
            "Also deletes the scheduled tasks that run in the thread.",
            _ADMIN_ROLE_HELP,
        ],
    },
    ("sre", "knowledge", "search"): {
        "short": "Search the agent's memory.",
        "lines": [
            "Searches the documents in the agent's memory, which include the files added with 'az sre knowledge "
            "create', and prints the matches, most relevant first, each as a document with Id, Title, Type, Filter, "
            "Contents and DerivedTypeName. A match holds up to about 4,000 characters: a small text file's match is "
            "its whole document, but a longer file's matches each hold a piece of its Contents, and only a piece "
            "that starts a text file holds its Id and Title. Fields a match doesn't hold are null.",
            _MEMORY_READ_ROLE_HELP,
        ],
    },
    ("sre", "knowledge", "show-status"): {
        "short": "Show whether the agent's memory and its index are ready.",
        "lines": [
            "Prints the memory's settings, with the indexer's status under indexer. indexer.lastExecution is the "
            "last indexing run; indexer.status is the indexer's health, which reads Running even when no indexing "
            "is in progress.",
            _MEMORY_READ_ROLE_HELP,
        ],
    },
    ("sre", "knowledge", "show-indexer-status"): {
        "short": "Show the status of the agent's memory indexer. Called by 'sre knowledge show-status'.",
    },
    ("sre", "automation", "scheduled-task", "run"): {
        "short": "Run a scheduled task now.",
        "lines": [
            "Runs the task even when it's paused, and prints the run as it starts, with completed false. Its "
            "threadId is the thread the agent works in, which 'az sre thread wait' can wait on. 'az sre automation "
            "scheduled-task list-runs' shows the run with completed true and its duration once the agent has "
            "stopped working on it, which can be while the thread waits for an approval.",
            _SCHEDULED_TASK_NAME_HELP,
            _SCHEDULED_TASK_ROLE_HELP,
        ],
    },
    ("sre", "automation", "scheduled-task", "list-runs"): {
        "short": "List a scheduled task's runs, newest first.",
        "lines": [
            "Each run's threadId is the thread the agent worked in; 'az sre thread list-messages' shows what it did. "
            "success is false for a run that was cancelled, but true for one that finished without doing the task's "
            "job, so check the thread for that.",
            _SCHEDULED_TASK_NAME_HELP,
            _SCHEDULED_TASK_ROLE_HELP,
        ],
    },
    ("sre", "automation", "scheduled-task", "list-ids"): {
        "short": "List the agent's scheduled tasks with their IDs. Called by 'sre automation scheduled-task run' and "
                 "'list-runs'.",
    },
    ("sre", "connector", "test"): {
        "short": "Test the agent's connection to a connector.",
        "lines": [
            "The agent connects with the connector's saved settings and lists the tools the connector offers. It "
            "tests only some types of connector, such as MCP and Kusto connectors, and refuses the others. If the "
            "test fails, so does the CLI command, with the error lines of the agent's log; --debug shows the whole "
            "log.",
            _CONNECTOR_WRITE_ROLE_HELP,
        ],
    },
    ("sre", "connector", "show-status"): {
        "short": "Show the agent's connection to a connector.",
        "lines": [
            "Prints whether the connection is healthy, its status, such as Connecting or Connected, and the agent's "
            "message about it. Knowledge sources have no status: 'az sre knowledge show-status' shows the agent's "
            "indexer instead.",
            _CONNECTOR_READ_ROLE_HELP,
        ],
    },
    ("sre", "connector", "show-definition"): {
        "short": "Show a connector's definition through the agent's API. Called by 'sre connector test'.",
    },
    ("sre", "thread", "list-messages"): {
        "short": "List a thread's messages, oldest first.",
        "lines": [
            "A reply the agent is still writing is left out until it's complete.",
            _READ_ROLE_HELP,
        ],
    },
    ("sre", "thread", "show-subagent"): {
        "short": "Show a subagent through the agent's API. Called by 'sre thread create --subagent' and "
                 "'send --subagent'.",
    },
    ("sre", "incident", "count"): {
        "short": "Count incidents by incident status and by investigation status.",
        "lines": [
            "--status and --title-contains limit which incidents are counted, as in 'az sre incident list'. "
            "incidentStatusCounts counts by the incident's incidentDetails.incidentStatus, which --status matches. An "
            "incident without one, such as an Azure Monitor incident whose alert the agent hasn't acknowledged yet, "
            "counts under \"\".",
            _READ_ROLE_HELP,
        ],
    },
    ("sre", "incident", "show-by-alert-id"): {
        "short": "Show the thread for an Azure Monitor alert. Called by 'sre incident show'.",
    },
    ("sre", "incident", "create"): {
        "short": "Open an incident for the agent to investigate.",
        "lines": [
            "Opens a thread with source Incident, which the agent starts on right away, and prints the thread. Its "
            "first message is the agent's, with the title, the description and any incident ID. 'az sre thread "
            "wait' waits for the agent's reply, and 'az sre thread send' tells it more.",
            "--incident-id gives the incident an ID, such as its number on your incident platform, which 'az sre "
            "incident show --incident-id' finds it by; the service then starts the thread's title with it, as in "
            "'#INC0012345: Disk full on web-1'. An ID that another incident has isn't refused, and the new incident "
            "gets its own thread. Without --incident-id, 'az sre incident list' lists the incident, but 'az sre "
            "incident show' can't find it.",
            _WRITE_ROLE_HELP,
        ],
    },
    ("sre", "approval", "show-command"): {
        "short": "Show an agent command's status. Called by 'sre approval show', 'approve' and 'reject'.",
    },
    ("sre", "approval", "approve"): {
        "short": "Approve what the agent waits to do: an agent command, which it then waits to run, or a tool call.",
        "lines": [
            "In review mode, the agent can wait for approval before it runs an agent command, such as one that "
            "changes resources, or before it uses a tool, such as Azure CLI writes under a permission rule that says "
            "ask. --approval-id takes either kind's id from 'az sre approval list'. An agent command waiting with "
            "status Pending runs with the agent's own identity once approved. An agent command that failed with that "
            "identity, such as for lack of a permission, waits with status PendingAuthorization, whether it was "
            "approved first or, like a read-only agent command, ran without needing approval; approving it runs it "
            "once with your own Azure permissions, which the agent doesn't keep.",
            "It shows what the agent wants to do and asks before approving it, and --yes skips the question. For an "
            "agent command or tool call waiting with status PendingAuthorization, --use-my-permissions skips the "
            "question instead, with or without --yes, and --yes alone fails. An agent command waiting with status "
            "Pending runs with the agent's identity, so --use-my-permissions doesn't apply to it, and a warning says "
            "so.",
            "For an agent command, it then waits for the agent command to run. When the agent command completes, it "
            "prints the agent command's status and output and exits with code 0, and the agent goes on with the "
            "thread. If the agent command fails, is cancelled, waits with status PendingAuthorization again, hasn't "
            f"started after {_TEXT.NOT_STARTED_SECONDS} seconds or is still running {_APPROVAL_WAIT_MINUTES} minutes "
            "after the decision was sent, it exits with an error that names the agent command's status; for "
            "PendingAuthorization, the error gives the CLI command that approves it with --use-my-permissions. If the "
            "service answers that the agent command didn't run with your permissions, as for a scope its app isn't "
            "allowed to ask for, the error says so: approving it again won't help, so reject it or give the agent's "
            "own identity the permission instead.",
            "For a tool call with a command field, such as an Azure CLI write, the agent runs it as an agent command "
            "once the call is approved. approve then waits for that agent command the same way, counting the "
            f"{_TEXT.NOT_STARTED_SECONDS} seconds and {_APPROVAL_WAIT_MINUTES} minutes from the decision on the tool "
            "call, prints its status, and exits with code 0 only when it completes; it fails as above otherwise, and "
            "for PendingAuthorization the error gives the CLI command that approves that agent command with "
            "--use-my-permissions. For a tool call without a command field, it prints the approval as the agent "
            "recorded the decision, and exit code 0 means only that the approval was recorded; 'az sre thread wait' "
            "waits for the agent's reply. "
            "--allow-in-thread also lets the agent make later calls like it in the same thread without asking: the "
            "calls that match the approval's promotionPattern, such as RunAzCliWriteCommands(*az tag *). The "
            "question names the pattern, and with --yes a warning does; check how much it allows first, since a broad "
            "pattern also allows later calls that undo your own changes. approve refuses --allow-in-thread for a tool "
            "call that needs an approval each time, has no promotionPattern or waits for authorization, and for an "
            "agent command it warns and approves only that agent command.",
            _TEXT.TOOL_DECISION_USER_HELP,
            _ADMIN_ROLE_HELP,
        ],
    },
    ("sre", "approval", "show-obo-scope"): {
        "short": "Show the scope, if any, that the agent's oboScope route gives for running an agent command with "
                 "your permissions. Called by 'sre approval approve'.",
    },
    ("sre", "approval", "decide"): {
        "short": "Decide a tool approval. Called by 'sre approval approve' and 'reject'.",
    },
    ("sre", "thread", "hook", "list"): {
        "short": "List the hooks that apply to a thread.",
        "lines": [
            "Lists the agent's hooks and its required system hooks. isActive says whether a hook runs in the "
            "thread, and activationMode is required, always or ondemand: a required hook always runs, an always-on "
            "hook runs unless it's turned off for the thread, and an on-demand hook only where it's turned on.",
            _READ_ROLE_HELP,
        ],
    },
    ("sre", "thread", "hook", "enable"): {
        "short": "Turn a hook on for one thread.",
        "lines": [
            "Turns on an on-demand hook, or an always-on hook that was turned off for the thread, and prints the "
            "hook as 'az sre thread hook list' lists it. Turning on a required hook changes nothing. The agent's "
            "hooks are listed with 'az sre hook list'.",
            _WRITE_ROLE_HELP,
        ],
    },
    ("sre", "thread", "hook", "disable"): {
        "short": "Turn a hook off for one thread.",
        "lines": [
            "Turns off an always-on hook, or an on-demand hook that was turned on for the thread, and prints the "
            "hook as 'az sre thread hook list' lists it. A required hook, such as one of the system__ hooks, can't be "
            "turned off.",
            _WRITE_ROLE_HELP,
        ],
    },
    ("sre", "thread", "update"): {
        "short": "Change the mode the agent works in on a thread.",
        "lines": [
            "--mode Review makes the agent ask for approval before actions such as Azure CLI writes, Autonomous lets "
            "it act without asking, and ReadOnly lets it only read. On an agent in review mode, a thread can't be "
            "set to Autonomous. Prints the thread; its agentMode is null while the thread has the agent's own mode.",
            "The change applies from the agent's next run on a message: a message the agent has already started on "
            "keeps the mode it started with. So to have the agent ask before it acts on a thread's first request, "
            "start the thread with a question, change its mode, then send the request with 'az sre thread send'.",
            _WRITE_ROLE_HELP,
        ],
    },
    ("sre", "thread", "download-file"): {
        "short": "Download a file the agent made in a thread.",
        "lines": [
            "The agent links the files it makes in a thread, such as charts and drafts, in its replies, with links "
            "that start with /api/files/. --name takes that link, the path in it, or the file's name, and the CLI "
            "command saves the file to --file. Links to the agent's memories, which start with /api/files/memories/, "
            "can't be downloaded.",
            _READ_ROLE_HELP,
        ],
    },
    ("sre", "knowledge", "reindex"): {
        "short": "Index the documents in the agent's memory again.",
        "lines": [
            "Starts an indexing run and prints the agent's message; it doesn't wait for the run. 'az sre knowledge "
            "show-status' shows the run as indexer.lastExecution, and 'az sre knowledge file list' shows whether "
            "each file is indexed.",
            _WRITE_ROLE_HELP,
        ],
    },
    ("sre", "knowledge", "file", "list"): {
        "short": "List the files in the agent's memory.",
        "lines": [
            "Lists every file, with whether it's indexed (isIndexed) and, if it isn't, why (errorReason): the files "
            "of knowledge sources, whose names are knowledge_ and the source's name, and files uploaded directly to "
            "the agent's API. A new file can show an errorReason for about a minute, until it's indexed. The memories "
            "the agent saves itself aren't listed.",
            _MEMORY_READ_ROLE_HELP,
        ],
    },
    ("sre", "knowledge", "file", "delete"): {
        "short": "Delete a file from the agent's memory.",
        "lines": [
            "Deletes a file that 'az sre knowledge file list' lists, such as one uploaded directly to the agent's "
            "API, so the agent no longer finds its content. A knowledge source's file name is knowledge_ and the "
            "source's name; the source itself is deleted with 'az sre knowledge delete'.",
            _ADMIN_ROLE_HELP,
        ],
    },
    ("sre", "response-plan", "preview"): {
        "short": "Show which incidents a response plan would match.",
        "lines": [
            "Lists the newest incidents on the agent's incident platform that match a saved plan's criteria (--name) "
            "or the match options 'az sre response-plan create' takes. --keywords, which can go with either, keeps "
            "the incidents whose title or description contains at least one keyword, ignoring case. The CLI applies "
            "it to the incidents the agent returns, up to 5,000, because the agent's incident query ignores keywords "
            "along with match criteria, and warns when that limit cut the search short. Without criteria, every "
            "incident matches, as for a plan without criteria, and --top still limits the list.",
            "The agent's incident platform decides which criteria it applies. Like the portal's preview, it leaves "
            "out a plan's Azure Monitor criteria, such as its alert rule and target resource, which the agent's "
            "incident query doesn't apply, and says so. So the list can include incidents the plan wouldn't take.",
            "--days limits how far back it looks, and --status the incidents' statuses. The incident platform "
            "decides what a status matches, which can differ from the status the list shows. Without an incident "
            "platform, the CLI command fails.",
            "An incident's threadId in the list is null, even when the agent has a thread for it. To find that "
            "thread, pass the incident's id to 'az sre incident show --incident-id'.",
            _READ_ROLE_HELP,
        ],
    },
    ("sre", "response-plan", "show-filter"): {
        "short": "Show a response plan's filter through the agent's API. Called by 'sre response-plan preview'.",
    },
    ("sre", "live-report", "list"): {
        "short": "List the agent's live reports.",
        "lines": [
            "Lists each report with its id, which the other 'az sre live-report' CLI commands take, its current "
            "version (currentVersionNumber) and the thread where the agent wrote it (authoringThreadId), which 'az "
            "sre thread send' can ask for changes in.",
            _READ_ROLE_HELP,
        ],
    },
    ("sre", "live-report", "show"): {
        "short": "Show a live report, with its link in the SRE Agent portal.",
        "lines": [
            "Adds the report's link in the SRE Agent portal as link, the one the portal's Copy link to report gives, "
            "for anyone with access to the agent. The link is left out outside Azure's public cloud. 'az sre "
            "live-report download' saves the report's HTML.",
            _LIVE_REPORT_ROLE_HELP,
        ],
    },
    ("sre", "live-report", "list-versions"): {
        "short": "List a live report's versions.",
        "lines": [
            "The agent saves a new version each time it changes the report. 'az sre live-report download --version' "
            "saves one version's HTML.",
            _LIVE_REPORT_ROLE_HELP,
        ],
    },
    ("sre", "live-report", "download"): {
        "short": "Save a version of a live report as an HTML file.",
        "lines": [
            "Saves the report's current version, or the one --version names, to --file. The page is the report as "
            "the agent wrote it: opened outside the SRE Agent portal, it doesn't query the agent's connectors.",
            _LIVE_REPORT_ROLE_HELP,
        ],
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
    ],
    ("sre", "thread", "list-needs-attention"): [
        {
            "name": "List what's waiting on you, such as agent commands to approve",
            "commands": ["sre thread list-needs-attention -g myrg --agent-name myagent"],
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
        {
            "name": "Send a message that starts with a single quote: 'yes', go ahead",
            "commands": [
                "sre thread send -g myrg --agent-name myagent --thread-id <thread-id> "
                "--message \"''/yes'/, go ahead'\"",
            ],
        },
        {
            "name": "Ask a subagent to take the next step",
            "commands": [
                "sre thread send -g myrg --agent-name myagent --thread-id <thread-id> "
                "--message \"Triage the new alert too.\" --subagent triage",
            ],
        },
    ],
    ("sre", "thread", "cancel"): [
        {
            "name": "Stop the agent's current run on a thread",
            "commands": ["sre thread cancel -g myrg --agent-name myagent --thread-id <thread-id>"],
        },
    ],
    ("sre", "thread", "rename"): [
        {
            "name": "Rename a thread",
            "commands": [
                "sre thread rename -g myrg --agent-name myagent --thread-id <thread-id> "
                "--title \"Checkout latency after the Dec 2 deployment\"",
            ],
        },
    ],
    ("sre", "thread", "delete"): [
        {
            "name": "Delete a thread",
            "commands": ["sre thread delete -g myrg --agent-name myagent --thread-id <thread-id>"],
        },
    ],
    ("sre", "knowledge", "search"): [
        {
            "name": "Search the agent's memory",
            "commands": ["sre knowledge search -g myrg --agent-name myagent --text \"restart the checkout service\""],
        },
        {
            "name": "Print the text of the three best matches",
            "commands": [
                "sre knowledge search -g myrg --agent-name myagent --text \"checkout runbook\" --top 3 "
                "--query \"[].Contents\" -o tsv",
            ],
        },
    ],
    ("sre", "knowledge", "show-status"): [
        {
            "name": "Show whether the agent's memory is ready",
            "commands": ["sre knowledge show-status -g myrg --agent-name myagent"],
        },
        {
            "name": "Print the status of the last indexing run",
            "commands": [
                "sre knowledge show-status -g myrg --agent-name myagent --query indexer.lastExecution.status -o tsv",
            ],
        },
    ],
    ("sre", "knowledge", "show-indexer-status"): [],
    ("sre", "knowledge", "file", "list"): [
        {
            "name": "List the files in the agent's memory and whether each is indexed",
            "commands": ["sre knowledge file list -g myrg --agent-name myagent"],
        },
        {
            "name": "List the files of knowledge sources only",
            "commands": ["sre knowledge file list -g myrg --agent-name myagent --prefix knowledge_"],
        },
    ],
    ("sre", "knowledge", "file", "delete"): [
        {
            "name": "Delete a file that was uploaded to the agent's memory",
            "commands": ["sre knowledge file delete -g myrg --agent-name myagent --name runbook.md"],
        },
    ],
    ("sre", "knowledge", "reindex"): [
        {
            "name": "Index the agent's memory again",
            "commands": ["sre knowledge reindex -g myrg --agent-name myagent"],
        },
        {
            "name": "Then check the indexing run",
            "commands": ["sre knowledge show-status -g myrg --agent-name myagent --query indexer.lastExecution"],
        },
    ],
    ("sre", "thread", "hook", "list"): [
        {
            "name": "List the hooks that apply to a thread",
            "commands": ["sre thread hook list -g myrg --agent-name myagent --thread-id <thread-id>"],
        },
        {
            # Single quotes, so that bash and zsh don't take the ! for history expansion.
            "name": "List the agent's own hooks in a thread, without the system hooks",
            "commands": [
                "sre thread hook list -g myrg --agent-name myagent --thread-id <thread-id> "
                "--query '[?!isSystemHook]'",
            ],
        },
    ],
    ("sre", "thread", "hook", "enable"): [
        {
            "name": "Turn an on-demand hook on for one thread",
            "commands": [
                "sre thread hook enable -g myrg --agent-name myagent --thread-id <thread-id> --name compliance-check",
            ],
        },
    ],
    ("sre", "thread", "hook", "disable"): [
        {
            "name": "Turn an always-on hook off for one thread",
            "commands": [
                "sre thread hook disable -g myrg --agent-name myagent --thread-id <thread-id> --name post-tool-check",
            ],
        },
    ],
    ("sre", "thread", "update"): [
        {
            "name": "Start a thread with a question, and print its ID",
            "commands": [
                "sre thread create -g myrg --agent-name myagent --message \"Which apps restarted today?\" "
                "--query threadId -o tsv",
            ],
        },
        {
            "name": "On an agent in autonomous mode, have the agent ask before it acts in that thread",
            "commands": ["sre thread update -g myrg --agent-name myagent --thread-id <thread-id> --mode Review"],
        },
        {
            "name": "Then send the request it should ask about before it acts",
            "commands": [
                "sre thread send -g myrg --agent-name myagent --thread-id <thread-id> "
                "--message \"Restart the checkout app.\"",
            ],
        },
    ],
    ("sre", "thread", "download-file"): [
        {
            "name": "Download a file the agent linked in its reply",
            "commands": [
                "sre thread download-file -g myrg --agent-name myagent --thread-id <thread-id> "
                "--name /api/files/tmp/ThreadFiles/<thread-id>/report.html --file report.html",
            ],
        },
        {
            "name": "Download a file by its name",
            "commands": [
                "sre thread download-file -g myrg --agent-name myagent --thread-id <thread-id> --name chart.png "
                "--file chart.png",
            ],
        },
    ],
    ("sre", "response-plan", "preview"): [
        {
            "name": "Show which incidents a saved response plan would match",
            "commands": ["sre response-plan preview -g myrg --agent-name myagent --name sev1-api"],
        },
        {
            "name": "Try criteria before saving a plan with them",
            "commands": [
                "sre response-plan preview -g myrg --agent-name myagent --priority Sev1 Sev2 --title-contains api",
            ],
        },
        {
            "name": "List the new incidents of the last week whose title contains checkout",
            "commands": [
                "sre response-plan preview -g myrg --agent-name myagent --keywords checkout --status new --days 7",
            ],
        },
    ],
    ("sre", "response-plan", "show-filter"): [],
    ("sre", "live-report", "list"): [
        {
            "name": "List the agent's live reports",
            "commands": ["sre live-report list -g myrg --agent-name myagent"],
        },
    ],
    ("sre", "live-report", "show"): [
        {
            "name": "Get a live report's link in the SRE Agent portal",
            "commands": [
                "sre live-report show -g myrg --agent-name myagent --report-id <report-id> --query link -o tsv",
            ],
        },
    ],
    ("sre", "live-report", "list-versions"): [
        {
            "name": "List a live report's versions",
            "commands": ["sre live-report list-versions -g myrg --agent-name myagent --report-id <report-id>"],
        },
    ],
    ("sre", "live-report", "download"): [
        {
            "name": "Save a live report's current version",
            "commands": [
                "sre live-report download -g myrg --agent-name myagent --report-id <report-id> --file report.html",
            ],
        },
        {
            "name": "Save its first version",
            "commands": [
                "sre live-report download -g myrg --agent-name myagent --report-id <report-id> --version 1 "
                "--file report-v1.html",
            ],
        },
    ],
    ("sre", "approval", "decide"): [],
    ("sre", "automation", "scheduled-task", "run"): [
        {
            "name": "Run a scheduled task now",
            "commands": ["sre automation scheduled-task run -g myrg --agent-name myagent --name daily-digest"],
        },
        {
            "name": "Run a scheduled task, and print the thread its run started",
            "commands": [
                "sre automation scheduled-task run -g myrg --agent-name myagent --name daily-digest "
                "--query threadId -o tsv",
            ],
        },
        {
            "name": "Then wait for the agent's reply in that thread",
            "commands": ["sre thread wait -g myrg --agent-name myagent --thread-id <thread-id>"],
        },
    ],
    ("sre", "automation", "scheduled-task", "list-runs"): [
        {
            "name": "List a scheduled task's runs",
            "commands": ["sre automation scheduled-task list-runs -g myrg --agent-name myagent --name daily-digest"],
        },
    ],
    ("sre", "automation", "scheduled-task", "list-ids"): [],
    ("sre", "connector", "test"): [
        {
            "name": "Test the agent's connection to an MCP connector",
            "commands": ["sre connector test -g myrg --agent-name myagent --name my-mcp"],
        },
    ],
    ("sre", "connector", "show-status"): [
        {
            "name": "Show the agent's connection to a connector",
            "commands": ["sre connector show-status -g myrg --agent-name myagent --name my-mcp"],
        },
    ],
    ("sre", "connector", "show-definition"): [],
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
    ("sre", "thread", "show-subagent"): [],
    ("sre", "incident", "count"): [
        {
            "name": "Count an agent's incidents by status",
            "commands": ["sre incident count -g myrg --agent-name myagent"],
        },
        {
            "name": "Count the acknowledged incidents whose title mentions checkout",
            "commands": [
                "sre incident count -g myrg --agent-name myagent --status acknowledged --title-contains checkout",
            ],
        },
    ],
    ("sre", "incident", "show-by-alert-id"): [],
    ("sre", "incident", "create"): [
        {
            "name": "Open an incident, and print the thread the agent opened for it",
            "commands": [
                "sre incident create -g myrg --agent-name myagent --title \"Checkout latency\" "
                "--description \"p95 latency of the checkout API doubled after the 14:00 deployment.\" "
                "--query id -o tsv",
            ],
        },
        {
            "name": "Then wait for the agent's reply in that thread",
            "commands": ["sre thread wait -g myrg --agent-name myagent --thread-id <thread-id>"],
        },
        {
            "name": "Open an incident with its number on your incident platform",
            "commands": [
                "sre incident create -g myrg --agent-name myagent --incident-id INC0012345 "
                "--title \"Disk full on web-1\" --description \"The /var volume on web-1 is almost full.\"",
            ],
        },
        {
            "name": "Then show it by that number",
            "commands": ["sre incident show -g myrg --agent-name myagent --incident-id INC0012345"],
        },
    ],
    ("sre", "approval", "show-command"): [],
    ("sre", "approval", "approve"): [
        {
            "name": "List the agent commands and tool calls waiting for approval",
            "commands": ["sre approval list -g myrg --agent-name myagent"],
        },
        {
            "name": "Approve one of them",
            "commands": [
                "sre approval approve -g myrg --agent-name myagent --thread-id <thread-id> "
                "--approval-id <approval-id>",
            ],
        },
        {
            "name": "Approve an agent command waiting for authorization without the question; it runs with your "
                    "permissions",
            "commands": [
                "sre approval approve -g myrg --agent-name myagent --thread-id <thread-id> "
                "--approval-id <approval-id> --use-my-permissions",
            ],
        },
        {
            "name": "Approve a tool call, and let the agent make calls like it in the same thread without asking",
            "commands": [
                "sre approval approve -g myrg --agent-name myagent --thread-id <thread-id> "
                "--approval-id <approval-id> --allow-in-thread",
            ],
        },
    ],
    ("sre", "approval", "show-obo-scope"): [],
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
                f"DATA_PLANE_VERSION ({DATA_PLANE_VERSION}) must match the @info version in main.tsp."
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
    for names, confirmation in DATA_PLANE_CONFIRMATIONS.items():
        cfg_editor = ws.load_cfg_editor_by_command(ws.find_command_tree_leaf(*names))
        cfg_editor.update_command_confirmation(*names, confirmation=confirmation)

    # The data-plane workspace also writes the shared 'sre' group; keep its help.
    ws.update_command_tree_node_help("sre", help=WORKSPACE_GROUP_HELP[("sre",)])
    for names, help_data in DATA_PLANE_GROUP_HELP.items():
        ws.update_command_tree_node_help(*names, help=help_data)
    for names in DATA_PLANE_PREVIEW_GROUPS:
        ws.update_command_tree_node_stage(*names, stage=AAZStageEnum.Preview)
    # Every data-plane CLI command is in preview, also in the groups it shares with the ARM CLI commands.
    for leaf in ws.iter_command_tree_leaves():
        ws.update_command_tree_leaf_stage(*leaf.names, stage=AAZStageEnum.Preview)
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
