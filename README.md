# Azure SRE Agent CLI extension

`sre` is an Azure CLI extension for creating and operating Azure SRE Agent
(`Microsoft.App/agents`) resources. It manages agents, identities, access,
repositories, data connectors, tools, skills, scheduled tasks, and incident
response plans under `az sre`. In preview, `az sre thread` also chats with a
running agent through the agent's own API, `az sre incident` opens and reads its
incidents, and `az sre approval` decides on the agent commands it waits to run.
A few `knowledge`, `automation scheduled-task` and `connector` CLI commands also
use that API, for example to search the agent's memory or test a connector.

> [!NOTE]
> This project is in preview. The command surface is not stable. Use it in
> test subscriptions until a release is published.

> [!IMPORTANT]
> Reviewing CLI ergonomics? Start with the generated
> **[`az sre` CLI reference](docs/cli-reference.md)**. It contains every group,
> command, exact syntax, option, and default.

## Install

You need [Azure CLI](https://learn.microsoft.com/cli/azure/install-azure-cli) 2.75.0 or
later and the [GitHub CLI](https://cli.github.com) 2.68.0 or later, signed in (`gh auth login`) with an
account that can see this repository. The repository is private, so the script downloads
through `gh`. It installs the latest release wheel after verifying its SHA-256 checksum
and build-provenance attestation.

macOS, Linux and WSL:

```bash
gh api -H 'Accept: application/vnd.github.raw+json' repos/charan-kamasani/az-sre-ext/contents/scripts/install.sh | sh
```

Windows PowerShell:

```powershell
& ([scriptblock]::Create((gh api -H 'Accept: application/vnd.github.raw+json' repos/charan-kamasani/az-sre-ext/contents/scripts/install.ps1 | Out-String)))
```

To pin a release, pass the tag to the script: `... | sh -s -- --release-tag v1.0.0b1` on
macOS, Linux and WSL, or `& ([scriptblock]::Create((...))) -ReleaseTag v1.0.0b1` in
PowerShell. `SRE_INSTALL_RELEASE_TAG` also works; in the pipe form set it on `sh`
(`... | SRE_INSTALL_RELEASE_TAG=v1.0.0b1 sh`), not before `gh`. Check the install with
`az sre --help`.

## Quick start

Create an agent, connect a repository and an Azure Data Explorer data source, then clean
up. You need
[Azure CLI](https://learn.microsoft.com/cli/azure/install-azure-cli) 2.75.0 or later with
the `sre` extension installed, and a subscription where you can create resources.

Sign in, then set the subscription and a unique test context. The examples use bash; in
PowerShell, set variables as `$RG = "my-rg"` and end continued lines with a backtick
(`` ` ``) instead of `\`:

```bash
az login

SUBSCRIPTION_ID="$(az account show --query id -o tsv)"
LOCATION="eastus2"
TEST_ID="$(date +%s)"
RG="rg-sre-${TEST_ID}"
AGENT="sre-${TEST_ID}"
```

Create the agent:

```bash
az group create \
  --subscription "$SUBSCRIPTION_ID" \
  --name "$RG" \
  --location "$LOCATION"

az sre agent create \
  --subscription "$SUBSCRIPTION_ID" \
  --resource-group "$RG" \
  --name "$AGENT" \
  --location "$LOCATION"

az sre agent show \
  --subscription "$SUBSCRIPTION_ID" \
  --resource-group "$RG" \
  --name "$AGENT" \
  --output table
```

Connect a repository. For GitHub, the command shows a one-time code and opens
GitHub's sign-in page in your browser; enter the code there. In CI, set
`GITHUB_TOKEN` or pass `--github-token` instead. The agent keeps one GitHub
credential for all its GitHub repositories, so use a token that can read every
repository you connect:

```bash
az sre repo connect \
  --subscription "$SUBSCRIPTION_ID" \
  --resource-group "$RG" \
  --agent-name "$AGENT" \
  --repo-url "https://github.com/<org>/<repo>"
```

Connect an Azure Data Explorer cluster the agent can query:

```bash
az sre connector create \
  --subscription "$SUBSCRIPTION_ID" \
  --resource-group "$RG" \
  --agent-name "$AGENT" \
  --name adx \
  --data-connector-type "Azure Data Explorer"
```

A new connector links the data source but doesn't give the agent access to it. Grant the
agent's identity a reader role on the data source next.

For access, incident routing, tools and skills, see the [quickstart](docs/quickstart.md) and
the [operations guide](docs/operations.md).

### Clean up

> [!CAUTION]
> This permanently deletes the resource group and everything in it, including the agent.
> Confirm the variables before running it. It does not delete the repository or the
> Azure Data Explorer cluster.

```bash
printf 'Deleting subscription=%s resource-group=%s\n' \
  "$SUBSCRIPTION_ID" "$RG"

az group delete \
  --subscription "$SUBSCRIPTION_ID" \
  --name "$RG" \
  --yes \
  --no-wait
```

## What you can do

| Group | Commands | Use it to |
|---|---|---|
| `agent` | `create, show, list, update, delete, start, stop, list-models, wait`<br>**settings:** `show, update` | Manage the core SRE Agent lifecycle and global settings (tool/skill permissions, custom instructions, approval expiration). |
| `access` | `grant, list, revoke` | Grant, list, or revoke built-in RBAC roles (admin, user, author, reader) on the agent. |
| `connector` | `create, show, list, update, delete, list-secret, test, show-status` | Connect the agent to external data sources. Now accepts friendly names (Azure Data Explorer, Custom MCP, Microsoft IcM, Microsoft DGrep) as well as raw wire values. Set up Outlook, Teams and other managed connectors in the portal. `test` and `show-status` (preview) check the agent's connection to a connector through the agent's own API, and need an SRE Agent role on the agent. |
| `endpoint` | `show` | Resolve the agent's live endpoint URL. |
| `hook` | `create, show, list, delete` | Manage lifecycle hooks (Start, PreToolUse, PostToolUse, Stop) that run prompts or scripts. |
| `identity` | `assign, show, remove` | Manage the agent's managed identity. |
| `response-plan` | `create, show, list, delete, enable, disable` | Route matching incidents to a subagent, with optional instructions (portal: Incidents > "Triggers & response plans"). |
| `instructions` | `create, show, list, delete` | Manage the agent's always-on custom instructions. |
| `knowledge` | `create, show, list, delete, search, show-status` | Add files or web pages the agent can read and reason over. `search` and `show-status` (preview) search the agent's memory and show whether it's ready, through the agent's own API, and need an SRE Agent role on the agent. `list` also shows whether each source's file in that memory is indexed, when the agent's API answers. |
| `managed-resource` | `grant, list, revoke` | Allow the agent's identity to monitor resources outside its resource group. |
| `network` | `update` | Configure VNet injection and sandbox egress allowlist (Preview). |
| `plugin` | **marketplace:** `create, show, list, delete`<br>**install:** `create, show, list, delete` | Connect a plugin marketplace and install specific plugins from it. |
| `repo` | `connect` | Connect a GitHub or Azure DevOps repository with automatic authentication configuration. |
| `skill` | `create, show, list, delete` | Create and manage custom SKILL.md-based skills. |
| `subagent` | `create, show, list, delete` | Manage named subagents the main agent hands work to (portal: Agent Canvas). |
| `thread` (preview) | `create, send, wait, cancel, list, show, list-messages, list-needs-attention, rename, delete` | Start and continue conversations with a running agent, read its replies, stop its current run, rename or delete a conversation, and list what's waiting on you, such as agent commands to approve. Needs an SRE Agent role on the agent, and deleting a thread needs the SRE Agent Administrator role; see the [data-plane plan](docs/data-plane-commands.md). |
| `incident` (preview) | `create, list, show, count` | Open and read the incidents a running agent works on; each is a thread. Needs an SRE Agent role on the agent. |
| `approval` (preview) | `list, approve, reject` | List the agent commands waiting for approval on a running agent, and approve or reject one. Approving and rejecting need the SRE Agent Administrator role. |
| `tool` | `create, show, list, delete` | Manage custom tools the agent can invoke. |
| `usage` | `list` | View agent usage and billing statistics. |
| `automation` | **scheduled-task:** `create, show, list, delete, pause, resume, run, list-runs`<br>**http-trigger:** `create, show, list, delete, invoke` | Manage scheduled runs and inbound webhook triggers. `scheduled-task run` and `list-runs` (preview) run a task now and list its runs, through the agent's own API, and need an SRE Agent role on the agent. |

Run `az sre <group> --help` for any group.

## CLI reference

The generated **[CLI reference](docs/cli-reference.md)** lists every command, option,
default and example. It is generated from the loaded extension's own command metadata.

Regenerate it with one command:

```bash
python scripts/generate_cli_reference.py
```

The repository hook regenerates and stages it on commit attempts, and CI fails if it drifts.

## Testing

Run the credential-free smoke test:

```bash
az sre --help
az extension show --name sre
```

Offline unit tests need no Azure credentials:

```bash
cd src/sre
python -m unittest discover -s azext_sre/tests -v
```

Live tests create and delete isolated Azure resources. Follow the setup and cleanup steps in
the [testing guide](docs/testing.md).

## Development

Install the tracked commit hook and the test dependencies:

```bash
git config core.hooksPath .githooks

cd src/sre
pip install azure-cli-core azure-cli-testsdk msrest azure-common build setuptools wheel
```

Most CLI commands are generated from the `Microsoft.App/agents` API spec into
`azext_sre/aaz/latest/`. Don't edit those by hand. Hand-written behavior lives in
`azext_sre/custom.py`, and in `azext_sre/data_plane.py` for the CLI commands that
use the agent's own API: `thread`, `incident` and `approval`, and a few `knowledge`,
`automation scheduled-task` and `connector` CLI commands. They're generated from a
provisional description of that API, except five written by hand on generated
operations, such as `thread wait`. See the
[development guide](docs/development.md) and
[CONTRIBUTING.md](CONTRIBUTING.md#adding-an-agent-data-plane-command).

## More documentation

| Guide | Use it for |
|---|---|
| [CLI ergonomics reference](docs/cli-reference.md) | Every group, command, exact syntax, option, and default — generated, never drifts |
| [Quickstart](docs/quickstart.md) | Create an agent, connect sources and route incidents, from the CLI |
| [Portal and CLI handoff](docs/portal-cli-handoff.md) | Each Microsoft Learn tutorial step, with the `az sre` command to run or the portal page to use |
| [Connector types](docs/connector-types.md) | Values for `--data-connector-type` and their portal names |
| [CLI shape design](docs/shape-design.md) | Why the command surface is flat top-level nouns instead of everything nested under `agent`, why each runbook-extension type gets its own noun instead of one generic `extension --type`, and why the agent's data plane is part of `az sre` |
| [Data-plane commands](docs/data-plane-commands.md) | The planned commands that use a running agent's own API: options, REST calls, roles and phases |
| [Passing text as written](docs/text-values.md) | The few values Azure CLI reads as shorthand syntax in a free-text option, such as text that starts with a quote, and how to pass them as written |
| [Operations](docs/operations.md) | Agent lifecycle, RBAC, connectors, and confirmed/unconfirmed runbook extension payload shapes |
| [Networking](docs/networking.md) | VNet injection, sandbox egress, and safe sequencing for `network update` |
| [Testing](docs/testing.md) | Coverage layers and the live-verification workflow (rebuild/reinstall, throwaway agents, round-trip shape confirmation) |
| [Releasing](docs/release.md) | Cut a release and how the install scripts work |
| [Development](docs/development.md) | Architecture, local validation, CLI reference regeneration, commit hook |
| [Source code guide](docs/source-code.md) | Repository layout, generated vs. hand-authored code, how a command flows, security boundaries |
| [Implementation plan](PLAN.md) | Scope, architecture decisions, evidence, roadmap, and open blockers |

## Feedback

Found a bug or want a command added? [Open an issue](https://github.com/charan-kamasani/az-sre-ext/issues).

## License

Licensed under the [MIT License](LICENSE).
