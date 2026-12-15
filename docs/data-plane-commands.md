# Agent data-plane commands: plan

`az sre` manages SRE Agent resources through Azure Resource Manager (ARM). The commands planned
here use a *running* agent through the agent's own API: chat threads, incidents, approvals,
memory and run history. They ship in the same `az sre` extension (see
[shape-design.md](shape-design.md#decision-3-one-cli-az-sre-for-both-planes)), are marked
preview, and need an SRE Agent role on the agent.

37 CLI commands are planned: 13 in phase 1, 10 in phase 2 and 14 in phase 3, and all of them, marked
**Built** below, are implemented. Phase 1's are live-verified up to e18550e (2026-12-11), and
`thread send` and `wait` around an approved agent command also on d795cf7 (2026-12-14), phase 2's as
of 2026-12-10, and phase 3's as of 2026-12-10, with `response-plan preview --keywords` and `approval
show` on a tool approval also on 2026-12-11; what those runs couldn't produce and the other changes
since, which have run offline only, are in [Still open](#still-open) for the next live run.
Thirty-one are generated from the provisional TypeSpec description under
[`specification/app/data-plane`](../specification/README.md#agent-data-plane-provisional): six
`thread` CLI commands of phase 1, `incident count`, `approval approve`, phase 2's ten and phase 3's
thirteen other than `approval show`. The other six, `thread wait`, `incident list` and `show`, and
`approval list`, `show` and `reject`, are written by hand on generated operations.
[CONTRIBUTING.md](../CONTRIBUTING.md#adding-an-agent-data-plane-command) explains how to add more.

## Sources

| Source | Notes |
|---|---|
| The [API reference](https://sre.azure.com/docs/reference/api-reference) (an older copy is on [Learn](https://learn.microsoft.com/azure/sre-agent/api-reference)) | Documents routes, the token audience, request bodies, status codes and a streaming hub. It doesn't document paging, filters or most response shapes. |
| The [Azure MCP Server](https://github.com/microsoft/mcp)'s SRE Agent tools (`tools/Azure.Mcp.Tools.SreAgent`) | Thread, approval and memory routes and bodies. |
| [Agent permissions](https://learn.microsoft.com/azure/sre-agent/permissions) on Learn | The agent acts with its own identity, and asks for the user's permissions (on-behalf-of) when that identity lacks them. Only an SRE Agent Administrator can authorize that, and the agent doesn't keep the permissions. |
| The built-in SRE Agent role definitions | Read from ARM with `az role definition list`. |
| Observed API behavior | About 670 requests against a test agent on 2026-11-30, then the built `thread` CLI commands against seven more test agents, the built `incident` and `approval` CLI commands and the phase 2 CLI commands against one more each on 2026-12-02, and the changes to phase 1's and phase 2's CLI commands up to then, `incident create` among them, against one more each on 2026-12-03. Six lab runs on 2026-12-09 used them on Azure Monitor incidents. Phase 1's changes after those ran against one more test agent, with Azure Monitor, on 2026-12-11, and phase 2's against another on 2026-12-09 and 2026-12-10. Phase 3's routes, and then its built CLI commands, against one more test agent on 2026-12-09 and 2026-12-10, with Azure Monitor as its incident platform and a permission rule that says ask for the agent's Azure CLI writes, and on 2026-12-11 the incident query's keywords and a tool decision's record against another. `thread send` and `wait` around an approved agent command ran against three more on 2026-12-14 ([first record][send-run], [second][send-run-2]), and the end of their wait against one more on 2026-12-15 ([record][idle-run]). The changes that have run offline only, phase 3's among them, are in [Still open](#still-open), items 6 and 7. |
| The SRE Agent portal | The web app each agent serves, for which routes the portal calls and what it sends: tool approval decisions, files, thread modes, live reports, the incident query its plan preview sends, and the daily usage of each thread. Each route was then called on a running agent. |

The agent's API has no machine-readable description, so each route below was called on a running
agent before it was planned. Details marked "to confirm live" haven't been seen on a running agent
yet.

## REST conventions (observed)

- Paths are relative to the agent endpoint: `properties.agentEndpoint` in ARM, which
  `az sre endpoint show` prints.
- Calls use a bearer token for `https://azuresre.dev`.
- Most lists come as `{"value": [...]}`. Hooks, search, memory files, scheduled tasks, approvals,
  live reports and the incident query differ; their sections say how.
- No list returns a `nextLink` or a total, and there's no largest page. `top` and `skip` page by
  offset, with or without a `$`; the commands send them without one.
- Errors come in five JSON shapes:
  - problem details (`application/problem+json`, RFC 9457);
  - `{"error": "..."}`;
  - `{"error": {"code", "message"}}`;
  - `{"message": "..."}` (the 422 a busy thread returns);
  - bare JSON strings.
- Bad OData returns 500 with the agent web app's HTML page, not a 400. That covers an unknown
  field, a syntax error, and a negative or non-numeric `top` or `skip`, so the commands validate
  options before sending them.
- An unknown route returns 200 with the same HTML page for GET, and 405 for POST or DELETE.
- A 403 has an empty body. Authorization runs before validation, so a 403 can hide a bad request.
- While the agent is stopped or starting, its API answers 404 with an empty body. A 404 with
  problem details means the route exists and the item doesn't.
- Thread create, send and cancel, and incident create, return a `Location` header with an address
  inside the service. Use the body's `id` instead; after `send` it's all zeros.

## Roles

"Who can run it" in the tables comes from calling each route with each built-in role.
Administrator can run everything, so a cell names it only as part of "All four roles" or
"Administrator only". The other roles aren't nested, so each cell names every one of them that
passed.

| Role | Its data permissions |
|---|---|
| SRE Agent Reader | `threads/read`, `memory/read`, `incidentManagement/read`, `graph/read` |
| SRE Agent Standard User | Reader's, plus `threads/write`, `memory/write`, `graph/write`, `scheduledtasks/*` and `extendedAgents/read` |
| SRE Agent Author | `threads/read`, `incidentManagement/*` and `extendedAgents/*` |
| SRE Agent Administrator | Everything. The only role with `threads/delete`, `memory/delete` and `threads/approve/action` |

A new role assignment took between one and four minutes to apply everywhere; until then, the same
request could pass or get 403.

## Names

The names follow the
[Azure CLI command guidelines](https://github.com/Azure/azure-cli/blob/dev/doc/command_guidelines.md).

| Earlier name | Name | Why |
|---|---|---|
| `thread message send` | `thread send` | Every group with a `--no-wait` command needs its own `wait` command, which azdev's linter checks. |
| `thread message list` | `thread list-messages` | Without `send`, a `message` subgroup would have one command, so it folds into `thread`. |
| `thread list --needs-attention` | `thread list-needs-attention` | It lists items that aren't threads, and none of `thread list`'s options apply to them. |
| `thread hook activate` and `deactivate` | `thread hook enable` and `disable` | Matches `response-plan enable` and `disable`. |
| `thread create --mode` | `thread update --mode` | The service ignores a mode in the request that creates a thread, and a mode set after the agent started on the first message comes too late for it (see `thread update`). |
| `knowledge status` | `knowledge show-status` | Command names need a verb. |
| `automation scheduled-task run list` | `automation scheduled-task list-runs` | A subgroup with one command folds into its parent, as in `az acr task list-runs`. |
| Live status in `connector show` | `connector show-status` | Keeps the data-plane call out of the generated `connector show`. |

## Summary

Every command also takes `-g` and `--agent-name`, or `--agent-url` instead. Required options are
in bold.

| Group | Command | Options | REST call | Who can run it | Phase | Status |
|---|---|---|---|---|---|---|
| `thread` | `list` | `--title-contains`, `--filter`, `--orderby` (`modifiedTimestamp desc`), `--top` (25), `--skip` | `GET /api/v1/threads` | All four roles | 1 | **Built** |
| | `list-needs-attention` | None | `GET /api/v1/threads/needsAttention` | All four roles | 1 | **Built** |
| | `show` | **`--thread-id`** | `GET /api/v1/threads/{id}`, then `GET .../messages?top=0` for its `state` | All four roles | 1, 3 | **Built** |
| | `create` | **`--message`**, `--subagent`, `--no-wait` | `POST /api/v1/threads`, then waits like `wait` | Standard User | 1 | **Built** |
| | `send` | **`--thread-id`**, **`--message`**, `--no-wait`, `--yes`, `--subagent` | `POST /api/v1/threads/{id}/messages`, then waits like `wait` | Standard User | 1 | **Built** |
| | `list-messages` | **`--thread-id`**, `--top` (all), `--skip` | `GET /api/v1/threads/{id}/messages` | All four roles | 1 | **Built** |
| | `wait` | **`--thread-id`**, `--timeout` (3600), `--interval` (1) | Polls `GET /api/v1/threads/{id}/messages` until the agent has answered the last message and `state` isn't `Processing` | All four roles | 1 | **Built** |
| | `cancel` | **`--thread-id`**, `--timeout` (60) | `POST /api/v1/threads/{id}/cancel`, then polls the thread's state | Standard User | 2 | **Built** |
| | `rename` | **`--thread-id`**, **`--title`** | `POST /api/v1/threads/{id}/title` | Standard User | 2 | **Built** |
| | `delete` | **`--thread-id`**, `--yes` | `DELETE /api/v1/threads/{id}` | Administrator only | 2 | **Built** |
| | `update` | **`--thread-id`**, **`--mode`** | `POST /api/v1/threads/{id}/agentMode` | Standard User | 3 | **Built** |
| | `download-file` | **`--thread-id`**, **`--name`**, **`--file`**, `--overwrite` | `GET /api/files/{id}/{path}` | All four roles | 3 | **Built** |
| `thread hook` | `list` | **`--thread-id`** | `GET /api/v1/threads/{id}/hooks` | All four roles | 3 | **Built** |
| | `enable`, `disable` | **`--thread-id`**, **`--name`** | `POST /api/v1/threads/{id}/hooks/{name}/activate` or `/deactivate`, then `GET .../hooks` | Standard User | 3 | **Built** |
| `incident` | `list` | `--status`, `--title-contains`, `--top` (25), `--skip` | `GET /api/v1/threads?filter=source eq 'Incident' ...` | All four roles | 1 | **Built** |
| | `show` | **`--incident-id`** | `GET /api/v1/threads?filter=source eq 'Incident' and incidentId eq '<id>'`; for an Azure Monitor alert that nothing matches, `GET /api/v1/threads/byAlertId/{id}` | All four roles | 1 | **Built** |
| | `count` | `--status`, `--title-contains` | `GET /api/v1/threads/threadsCountByStatus?filter=` | All four roles | 1 | **Built** |
| | `create` | **`--title`**, **`--description`**, `--incident-id` | `POST /api/v1/threads/incidents` | Standard User | 2 | **Built** |
| `approval` | `list` | `--thread-id` | `GET /api/v1/threads/needsAttention`, then each thread's messages | All four roles | 1, 3 | **Built** |
| | `show` | **`--thread-id`**, **`--approval-id`** | The thread's messages, then for an agent command `GET /api/v1/{executionType}/{threadId}/{executionId}/status` | All four roles, to confirm live for the agent command's status | 3 | **Built** |
| | `approve`, `reject` | **`--thread-id`**, **`--approval-id`**, `--yes`, `--use-my-permissions` and `--allow-in-thread` (approve only) | The thread's messages, then for an agent command `POST /api/v1/{executionType}/{threadId}/{executionId}/action` and `GET .../status`, and for a tool approval `POST /api/v1/approvals/{threadId}/{id}/decision`, the thread's messages again and, for an approved tool call with a `command` field, the status of the agent command the agent starts for it | Administrator only | 1, 3 | **Built** |
| `knowledge` (existing) | `search` | **`--text`**, `--top` (10) | `GET /api/v1/agentmemory/documents?query=` | Reader, Standard User | 2 | **Built** |
| | `show-status` | None | `GET /api/v1/agentmemory/status` and `/indexer-status` | Reader, Standard User | 2 | **Built** |
| | `reindex` | None | `POST /api/v1/agentmemory/rebuildIndex` | Standard User | 3 | **Built** |
| `knowledge file` | `list` | `--prefix` | `GET /api/v1/agentmemory/files`, every page | Reader, Standard User | 3 | **Built** |
| | `delete` | **`--name`**, `--yes` | `DELETE /api/v1/agentmemory/document/{name}` | Administrator only | 3 | **Built** |
| `automation scheduled-task` (existing) | `run` | **`--name`** | `POST /api/v1/scheduledtasks/{taskId}/execute` | Standard User | 2 | **Built** |
| | `list-runs` | **`--name`** | `GET /api/v1/scheduledtasks/{taskId}/executions` | Standard User | 2 | **Built** |
| `connector` (existing) | `test` | **`--name`** | Gets the connector, then `POST /api/v2/extendedAgent/connectors/{name}/testconnection` | Author | 2 | **Built** |
| | `show-status` | **`--name`** | `GET /api/v2/extendedAgent/connectors/{name}/status` | Standard User, Author | 2 | **Built** |
| `response-plan` (existing) | `preview` | `--name`, or `create`'s match options other than Azure Monitor's; `--keywords`, `--status`, `--days` (7), `--top` (50) | `POST /api/v2/incidentManagement/incidents/query`; with `--name`, `GET /api/v2/incidentManagement/incidentFilters/{name}` first | All four roles | 3 | **Built** |
| `live-report` | `list` | None | `GET /api/v1/agents/{agentName}/reports` | All four roles | 3 | **Built** |
| | `show` | **`--report-id`** | `GET .../reports/{id}` | All four roles, to confirm live | 3 | **Built** |
| | `list-versions` | **`--report-id`** | `GET .../reports/{id}/versions` | All four roles, to confirm live | 3 | **Built** |
| | `download` | **`--report-id`**, **`--file`**, `--version` (current), `--overwrite` | `GET .../reports/{id}/versions/{number}`; without `--version`, `GET .../reports/{id}` first | All four roles, to confirm live | 3 | **Built** |

"All four roles" means Reader, Standard User, Author and Administrator. The routes the incident
CLI commands use, the thread list, `threadsCountByStatus` and `byAlertId`, passed with all four
roles. `thread hook enable` and `disable`, and `approval approve` and `reject`, count as two CLI
commands each.
"To confirm live" in this column means only Reader and Administrator ran the route.

## Options every command takes

| Option | Required | Description |
|---|---|---|
| `--resource-group`, `-g` | Yes, unless `--agent-url` is given | The agent's resource group. `az configure --defaults group=<rg>` fills it. |
| `--agent-name` | Yes, unless `--agent-url` is given | The agent. The CLI reads its endpoint from ARM. |
| `--agent-url` | No | The agent endpoint, for an agent outside your subscription. Skips the ARM lookup. `--agent-name` can't be combined with it, and `-g` is ignored, so a default group can stay configured. The URL must be `https` on `*.azuresre.ai`, because the CLI sends it a token. |

All commands also take Azure CLI's global options (`--subscription`, `--output`, `--query`,
`--only-show-errors`, `--debug`).

With `-o table`, `thread list`, `thread create --no-wait`, `thread list-needs-attention`,
`incident list`, `incident create`, `incident show`, `approval list` and `live-report list` show
the IDs the other CLI commands take, in columns named after their options, such as `ThreadId` for
`--thread-id`, `ApprovalId` for `--approval-id` and `ReportId` for `--report-id`. Azure CLI's
default table leaves out every field named `id`, and the threads' `evaluatedTimestamp` and
`trajectoryGeneratedTimestamp` read `0001-01-01T00:00:00` on every thread seen, so these tables
have their own columns (`azext_sre/_transformers.py`).
In `thread list-needs-attention`'s table, an item that waits for an approval without an agent
command's ID, such as a tool approval's, shows `(see az sre approval list)` as its `ApprovalId`:
in a live check, a tool approval's item had `pendingOn` `Approval` and a null `executionId`, and
named the approval nowhere else. `approval list` lists it with its ID; finding it here would take
a read of each such thread's messages.
`approval list`'s table also has a `Kind` column, `agentCommand` or `toolCall`, and a `Command`
column: each agent command's or tool call's first line, cut to 60 characters with `...` when
there's more, since the agent's description of an agent command is often as general as "Updating
Azure resource".
`incident count`'s table has a row for each count, with what it counts by, the status and the
count, since the default table leaves out lists. The incident tables' `Status` is the incident's
`incidentDetails.incidentStatus`, which `--status` matches and `incident count` counts, rather than
`status.incidentStatus.status`. In the labs the two differed: a new Azure Monitor incident's
`incidentDetails.incidentStatus` stayed empty for up to a minute, until the agent acknowledged it,
while the other read `new`, and one incident read `resolved` there and `closed` in the other.
`thread hook list` and `response-plan preview` show a few columns, since the default table shows
every field, such as each hook's long description and each Azure Monitor incident's resource IDs.
`-o json`, and `-o table` with `--query`, show the fields as the agent returns them.

A CLI command that asks first, such as `thread send` while the agent waits for an approval,
`thread delete`, `knowledge file delete` or `approval approve`, fails without a terminal and changes
nothing. Its error says what the question was about, and names the option that skips the question:
`--yes`, or, for an agent command or tool call waiting for authorization, `--use-my-permissions`.
Stdin at its end counts as no terminal: Windows reports stdin from NUL as a terminal, and reading it
gives the end of input.

A 403 names the roles that can run the command. A 404 with an empty body says the agent may be
stopped or still starting. Hints that would need the agent's ARM resource, such as
`az sre agent start`, point a user of `--agent-url` to the agent's owner instead.

A GET, PUT or DELETE that gets a 429, 502, 503 or 504 is sent again up to three times, after 5, 10
and 20 seconds, with a warning each time. When the service sends `Retry-After`, the CLI waits that
long instead, up to a minute. A POST, which could start the agent twice, is sent again only after a
429 or 503 with `Retry-After`, which say the service didn't take the request on; a 502 or 504 can
come back after the agent got it, and so can a POST that gets no answer, which isn't sent again
either. So after either, `thread create` and `send`, `incident create` and
`automation scheduled-task run`, which could start a second thread, send a message twice, open a
second incident or start a second run if run again, say that the request may or may not have done
it and name the CLI command that checks (see `thread create`). A 500 is never sent again, since the
API answers bad OData with one.
Redirects aren't followed. The `tool`, `response-plan` and other commands that call the agent's API
through `custom.py`'s `_data_plane_request` share only these retry rules and the error messages
(`azext_sre/agent_api.py`): they follow redirects, as Azure CLI's `send_raw_request` does.
`knowledge list` sends its request for the files in the agent's memory only once, since it lists
the knowledge sources without them when that request fails.

Like any Azure CLI string option, an option that takes free text, such as `--message`, `--filter`
or `--title-contains`, reads a value that starts with a single quote, or is exactly `null` or `??`,
as shorthand syntax. The options' help links to Azure CLI's
[guide to shorthand syntax](https://aka.ms/cli-shorthand), and [text-values.md](text-values.md)
says how to pass such a value as written.

## thread

Conversations with the agent, including incident investigations.

### az sre thread list (built)

**Phase 1. Who:** all four roles.

List threads, most recently active first.

| Option | Required | Default | Description | Sent as |
|---|---|---|---|---|
| `--title-contains` | No | | Only threads whose title contains this text, ignoring case | `filter=contains(tolower(title),'<text>')`, with the text lowercased and each `'` doubled |
| `--filter` | No | | An OData filter for anything the other options don't cover | `filter`. With `--title-contains`, it's wrapped in parentheses and joined with `and` |
| `--orderby` | No | `modifiedTimestamp desc` | An OData sort order. The default lists the most recently active threads first | `orderby` |
| `--top` | No | 25 | Maximum number of threads, 0 to 2147483647. If there are more, a warning gives the `--skip` value that lists the next ones | `top`, plus one (see below) |
| `--skip` | No | 0 | Threads to skip, for paging | `skip` |

REST:
- `GET /api/v1/threads?orderby=&top=&skip=&filter=` returns 200 `{"value": [thread]}`. Without
  `orderby` threads come oldest first, so the CLI sends `--orderby`'s default. `orderby` also
  worked on `createdTimestamp`, ascending and descending, and on `title`. An `orderby` the agent
  can't run returns 500 with the web page, like a bad filter.
- The API returns no `nextLink` or total, so the CLI asks for one thread more than `--top`, at most
  2147483647. If that extra thread comes back, the CLI leaves it out and warns that there are more
  threads, naming the `--skip` value that lists the next ones: `--skip` plus `--top`. `--top 0`
  still asks for none.
- Paging is by offset, so a thread that becomes active between two calls moves to the front and
  shifts the pages after it: one thread can be listed twice and another missed.
  `--orderby createdTimestamp` lists the oldest first, so new threads don't move earlier pages.
- Thread fields include `id`, `title`, `source` (`Conversation`, `Incident` or `ScheduledTask`),
  `createdTimestamp`, `modifiedTimestamp`, `status` (an object with `actionsStatus` and
  `incidentStatus`), `incidentDetails`, `agentMode`, `activatedHooks` and `deactivatedHooks`.
- Filterable fields include `source`, `title`, `id`, `incidentId`, `incidentStatus`,
  `threadOrigin`, `agentMode`, `favorite` and `modelTier`. These return 500 as filters, because
  threads don't store them: `status`, `state`, `investigationStatus`, `type` and `waitReason`.
  Nested paths such as `incidentDetails/investigationStatus` are accepted, and a thread without
  `incidentDetails` matches neither `eq` nor `ne` on its fields. In the lab runs, `eq` on that
  field matched the incident threads, which have `incidentDetails`, but `ne 'Completed'` returned
  500 while the list also held threads without it; when `ne` fails is to confirm live.
  `incidentDetails/incidentId` returns 500, likely because `incidentDetails` has no such field (to
  confirm live). `createdByUserId` holds an internal user ID, not the object ID.
- The service renames a new thread soon after the first reply, so a title may not contain the
  words of the first message.

Dropped: `--status`. Threads have no status field to filter on; the run state comes only from the
messages route.

### az sre thread list-needs-attention (built)

**Phase 1. Who:** all four roles.

List what's waiting on you across the agent, such as agent commands that need approval and
questions the agent asked. It takes only the options every command takes.

REST: `GET /api/v1/threads/needsAttention` returns
`{"value": [{threadId, title, source, pendingOn, pendingSince, reason, executionId, executionType, ...}]}`.
`pendingOn` says what's waiting, for example `"Approval, CliExecution"` for an agent command or
`"Question"` for a question from the agent. The route takes no paging options, so every item is
listed.

### az sre thread show (built)

**Phase 1, with phase 3's `state`. Who:** all four roles.

| Option | Required | Default | Description | Sent as |
|---|---|---|---|---|
| `--thread-id`, `-t` | Yes | | The thread's ID, a GUID. Checked before sending | Path |

REST: `GET /api/v1/threads/{threadId}` returns the thread. A missing thread returns 404 with
problem details, and the CLI command exits with code 3, like other `show` CLI commands. The thread
has no run state, so the CLI command then reads it with `GET .../messages?top=0`, as `thread wait`
does, and adds it as `state`: `Processing`, `PendingApproval`, `Waiting` or `Idle`. A `state` the
service gives the thread itself would be kept. An incident thread whose `thread
list-needs-attention` item says `IncidentInput` showed `PendingApproval`, with its investigation
`PendingUserInput`, while an agent command waited for authorization.

### az sre thread create (built)

**Phase 1. Who:** Standard User.

Start a thread and wait for the agent's reply.

| Option | Required | Default | Description | Sent as |
|---|---|---|---|---|
| `--message` | Yes | | The first message | `startMessage.text` |
| `--subagent` | No | The main agent | The subagent that answers the first message. Later messages go to the main agent. The service ignores an unknown name, so the CLI checks it first with `GET /api/v2/extendedAgent/agents/{name}`, and sends the name as that returns it when it differs only in case | `startMessage.agent` |
| `--no-wait` | No | Off | Print the new thread as soon as it exists | |

REST:
- `POST /api/v1/threads` with `{"startMessage": {"text": "...", "agent": "..."}}` returns 201 with
  the thread. The service fills in the author.
- `agent` applies to that message only. In a live check, a subagent whose handoff description said
  never to hand off to it answered the first message, and the main agent answered a `send` that
  followed.
- In the live checks the agent was working on the message within 0.1 s of the call, and one-word
  replies were done in 2 to 5 seconds. For messages sent to a thread during a run, the first live
  run on Dec 14 recorded more: the first state read after the service's answer read `Processing`,
  and in run 5 a state read sent before the answer already did ([record][send-run]; see
  `thread wait`). Unless `--no-wait` is given, the CLI then waits like `thread wait`, which doesn't
  count on that timing.
- A gateway's 502 or 504 can come back after the agent got the request, as a 504 did for a
  decision on an agent command in a lab run and in the live run on Dec 11 (see
  `approval approve`), and so can a request that gets no answer. Then the CLI can't tell whether
  the thread was created, and running `create` again could start a second one, so it says so and
  names `thread list` to check first. It doesn't send the request again itself. A 503 or 429 says
  the service didn't take the request.
- Output: `{"threadId", "state", "reply"}`, where `reply` is the text of the agent's answer since
  the last user message, without the agent's reasoning summaries, its notes on the way, its steps
  with tools or data for the portal (see `thread wait`), which `list-messages` returns. With
  `--no-wait`, the thread the service returned, with its `id` also as `threadId`, the name `send
  --no-wait` and the reply give it. If the wait fails or is interrupted after the
  thread was created, the CLI says so and prints the `thread wait` CLI command that keeps waiting,
  since running `create` again would start a second thread.

### az sre thread send (built)

**Phase 1. Who:** Standard User.

Send a message to a thread and wait for the agent's reply.

| Option | Required | Default | Description | Sent as |
|---|---|---|---|---|
| `--thread-id`, `-t` | Yes | | The thread's ID | Path |
| `--message` | Yes | | The message | `text` |
| `--no-wait` | No | Off | Return once the message is accepted | |
| `--yes`, `-y` | No | Off | Send without checking the thread first, so without asking when the message would cancel pending approvals | |
| `--subagent` | No | The main agent | The subagent that answers this message, checked like `create --subagent`. Later messages go to the main agent unless they name it too | `agent` |

REST:
- `POST /api/v1/threads/{threadId}/messages` with `{"text": "..."}` returns 201 with the message.
  Its `id` is always the empty GUID, so the reply is found after the last user message instead.
- With `--subagent`, the body is `{"text": "...", "agent": "<name>"}`. In a live check the subagent
  answered that message, and the main agent answered the next one, sent without it. The CLI checks
  the name first, before it reads the thread's state or sends anything.
- While the agent is `Processing`, the service returns 422 `{"message": "The agent is currently busy ..."}`;
  the CLI says to run `thread wait` and send again. A missing thread returns 404, and empty text
  returns 400 (the CLI refuses empty text first).
- After a gateway's 502 or 504, or no answer, the message may or may not have reached the agent,
  as for `create`, so the CLI says so and names `thread list-messages` to check before sending it
  again.
- While the agent waits for an answer to its question (`Waiting`), a sent message answers it: the
  agent went on with the answer, and the question's `status` became `Cancelled`.
- While the agent waits for an approval (`PendingApproval`), a sent message cancels the pending
  approvals and the agent commands waiting on them, and the agent works on the message instead: in
  a live check, the pending `azCliExecution`'s `status` became `Cancelled`, the item left
  `thread list-needs-attention`, and the agent answered the new message. On 2026-12-10 a pending
  tool approval became `Cancelled` the same way, and the call wasn't made. So unless `--yes` is
  given, the CLI first reads the state with `GET .../messages?top=0`, and in `PendingApproval` it
  reads the messages and names what waits in them: each agent command and tool call waiting for
  approval or for authorization, as `approval list` lists them, on a line of its own with its
  approval ID, so that several don't read as one shell line. Then it asks before sending. Without a
  terminal, it fails with an error that names what waits and says that `--yes` sends the message
  anyway, which cancels it. The question shows the characters in those agent commands and tool calls
  that aren't printable, such as a carriage return or an escape sequence, as escapes such as `\r` or
  `\x1b`, so the terminal can't be made to show something other than what would run.
- When nothing waits in the messages, `send` doesn't ask:
  - While an approved agent command runs (see `thread wait`), it sends at once, as while the agent
    is `Processing`. In one live check, a message sent while an agent command approved with the
    caller's permissions was `Running` was accepted, and the agent command still went on to
    `Completed`. In another, a message sent right after an approved agent command had run, while
    the thread read `Processing`, got 422. What follows a message sent during a run is in the next
    bullet.
  - Otherwise, it reads the thread again every second, as `thread wait` does, sends once the state
    changes, and asks only if the thread still reads `PendingApproval` after 60 seconds.
- A message sent while an approved agent command runs, as two live runs on Dec 14 recorded it.
  The first ([record][send-run]) sent a message while an approved `az group wait` ran, in 12
  threads: runs 2 to 6 of that record, with a build of d795cf7, and seven earlier threads on
  another test agent, for which the record names no build. The agent command ran with the agent's
  identity, except in one of the seven, which ran it with the caller's permissions. Run 1, a
  control with the same build, sent nothing during the run. Runs 1 to 6 were read every half
  second until the thread had read `Idle` for 2 minutes after the run. The second
  ([record][send-run-2]), with a build of d795cf7 too, ended the earlier turn's agent command
  during the turn for a message that asked for an agent command of its own, in 9 more threads.
  - The agent didn't finish the earlier turn first. In the control, the thread read `Processing`
    from 0.2 to 2.0 seconds after the agent command ended, and the agent ended the turn with the
    "DONE" it had been asked for. In runs 2 to 6, which asked for the same "DONE", it never came,
    after the new message or anywhere else. In all 12 threads, once the agent had answered the new
    message, the thread read `Idle` and nothing more came, during the run or after it. That the
    service drops the earlier turn's ending, rather than writing it later than the records reach,
    is inferred from these 12 threads, which were read again up to 25 minutes after their runs,
    and from the second run's 9, below.
  - The agent took the new message up at once, during the run. In runs 2 to 6, the service took
    it with 201, the thread read `Processing` from the first read after that answer, and the first
    full read after it listed the new message after the agent command's message, which kept its
    place: only its status changed later. The agent answered 2.0 to 2.5 seconds after the message
    was sent, and the thread then read `Idle` for the last 52.7 to 67.4 seconds of the run. In two
    of the other seven threads, the message asked for a long answer, the run ended while the agent
    wrote it, and the thread read `Processing` until the answer was complete. A second message,
    sent while the thread read `Processing`, got 422 and wasn't queued (run 6); one sent once the
    agent had answered the first got 201 and its own answer (run 3).
  - No field marked a message as waiting, or said which message a reply answers: messages have no
    reply-to, parent or turn field, and `delivery` and `submittedAt` were null in all 11,323
    message records and in each answer to a sent message, which gives it the empty GUID as its
    `id`.
  - In the second run, the new message asked the agent to run another `az group wait`, B, and then
    to reply "PONG". B waited for approval each time, and the earlier turn's agent command, A,
    ended while B ran (6 threads), while B waited for approval (2), or while the thread read
    `Processing` before the agent proposed B (1). A's end changed only A's own status: the state
    read just before and just after A's `completedTimestamp` was the same, `PendingApproval`, or
    `Processing` in that one thread, and no message came between A's end and B's end other than
    B's proposal in that thread. The "DONE" that A's turn had asked for was never written, in any
    of the 19,241 message records, and each thread held the same messages when read again 13.8 to
    43.9 minutes after B ended. Everything after the new message was its own turn's: B's agent
    command, in two threads a line the agent wrote before it, reasoning summaries, and "PONG". Once
    B had ended, the thread read `Processing` for 2.0 to 3.4 seconds, the agent wrote "PONG" 1.8 to
    3.2 seconds after B's end, and the thread then read `Idle`. `delivery` and `submittedAt` were
    null throughout.
  - In the second run, `send` returned once B waited for approval, with the warning that names B,
    and with what the agent had written after the message as the reply: an empty one, or the line
    before B. `thread wait`, started while A and B ran, kept waiting through A's end and printed
    "PONG", after that line where the agent wrote one; started after A had ended while B still
    waited, it returned at its first check, as `send` had. Every CLI command exited 0, and none
    printed "DONE".
  - `send` printed the agent's answer to the new message and exited 0 (run 4), and so did
    `thread wait` after `send --no-wait` (run 5). Since nothing from the earlier turn came after
    the new message in any of the 21 threads of the two runs, the CLI takes what follows the last
    user message as the reply. It warns that the reply may be the end of the earlier turn only when
    the CLI command saw an approved agent command from before the last user message run, and that
    agent command had finished by the first sign of the agent starting on the message,
    `Processing` or a message after it. A CLI command sees an agent command run only at a check
    that reads the thread as `PendingApproval`: `send`'s check before sending, which `--yes`
    skips, or a check of the wait. So without such a check before the first sign, as in a
    `thread wait` started after that agent command ended, or after `send --yes`, it doesn't warn
    about a reply that could be the end of the earlier turn. No run recorded that case: in runs 2
    to 6 and in the 9 threads of the second run, the thread read `Processing` after the message
    while the earlier turn's agent command still ran. Both runs ran one kind of agent command, so
    an earlier turn's ending written after a message sent during a run stays in
    [Still open](#still-open), item 6.
- Unless `--no-wait` is given, the CLI then waits like `thread wait`. Output as for `create`,
  including when the wait fails after the message was sent. With `--no-wait`, the
  message the service returned, with `threadId` added and without the empty GUID as its `id`: on
  its own it named no thread, and its `id` matched no message.

### az sre thread list-messages (built)

**Phase 1. Who:** all four roles.

List a thread's messages, oldest first.

| Option | Required | Default | Description | Sent as |
|---|---|---|---|---|
| `--thread-id`, `-t` | Yes | | The thread's ID | Path |
| `--top` | No | All | Maximum number of messages | `top` |
| `--skip` | No | 0 | Messages to skip, for paging | `skip` |

REST:
- `GET /api/v1/threads/{threadId}/messages?top=&skip=` returns 200
  `{"value": [message], "state": "<state>"}`, oldest first without `orderby`, so the CLI doesn't
  send one. `top=0` returns the state without stored messages.
- While the agent is writing a reply, the service also puts that reply, with `isComplete` false,
  first on every page, ahead of older messages. The CLI leaves it out until it's complete.
- Message fields: `id`, `timeStamp`, `author` (`role` is `User` or `SREAgent`, `userId`,
  `displayName`), `text`, `isComplete`, `messageType` (`Reasoning` on the agent's reasoning
  summaries, and, in the labs, `IntermediateUpdate`, `SkillRead`, `RemoteAgentTool` and
  `TrajectoryInsight`; otherwise null), and one field per kind of content. These include
  `approval` (a tool approval, see `approval`), `azCliExecution`, `kubectlExecution`,
  `psqlExecution`, `mcpToolExecution`, `hookExecution`, `fileWriteResult` (a file the agent wrote,
  with its `filePath` and, for a new file, its `content`), `liveReportCard` (a live report the
  agent saved, with its `reportId`) and `userQuestion` (the question, its `options` and its
  `status`), and the other fields of the agent's steps with tools that `thread wait` lists.
- The CLI asks for 100 messages at a time and stops at `--top`, or at a page shorter than it asked
  for. Whether the reply being written counts toward `top` is to confirm live, so a page counts as
  short only by its full length, each page starts after the complete messages read so far, and with
  `--top` the CLI asks for one message more than it still needs, up to 100, so that the reply
  doesn't make it list fewer. `--top 0` still asks for none.

### az sre thread wait (built)

**Phase 1. Who:** all four roles.

Wait until the agent stops working on a thread.

| Option | Required | Default | Description | Sent as |
|---|---|---|---|---|
| `--thread-id`, `-t` | Yes | | The thread's ID | Path |
| `--timeout` | No | 3600 | Seconds to wait before giving up, which fails the CLI command | |
| `--interval` | No | 1 | Seconds between checks | |

REST:
- Polls `GET /api/v1/threads/{threadId}/messages?top=0` until `state` isn't `Processing` and the
  agent has answered the last user message, then reads the messages for the reply. In a thread a
  scheduled task's run, an HTTP trigger's call or an incident's alert started, what that asks
  counts as that message, though the service writes it as the agent's: between
  `[SCHEDULED_TASK_EXECUTION]` markers (see `automation scheduled-task run`), between
  `[HTTP_TRIGGER_EXECUTION]` markers, or, in the labs' incident threads, as a fenced
  `incident-alert` block of the alert's JSON, which a merged alert adds again.
- The reply is the agent's answer. Its text leaves out the messages that the labs showed aren't:
  - those with `messageType` `Reasoning`, `IntermediateUpdate` (notes such as "Analyzing the
    metric: ..." and "## Summary ...") or `TrajectoryInsight` ("# Session Insights", about 4,000
    characters at the end of an investigation);
  - the agent's steps with tools. Each sets one of these fields, and its text starts with a label:
    `skillReadResult` ("Skill:"), `mcpToolExecution` ("MCP Tool:"), `fileWriteResult` ("Created
    file:", "Edited file:", "Multi-edit:"), `readFileResult` ("Read file:"), `terminalResult`
    ("Terminal:", with the whole script), `hookExecution` ("Hook:"), `toolSearchToolResult` ("Tool
    Search:"), `taskToolExecutionGroup` ("Parallel subagent execution:"), `memorySearchResult`
    ("Memory Search:"), `webSearchToolResult` ("Web Search:"), `grepSearchResult` ("Grep Search:"),
    `liveReportCard` ("Live report created:") and `remoteAgentToolExecution` (such as "Find VM
    performance specialist agent (Completed)"). Skill reads also have `messageType` `SkillRead`,
    and the steps with other agents `RemoteAgentTool`;
  - a tool approval's card, which sets `approval` and says only "Approval Request for Processing
    Azure SRE Agent Request", once per tool approval in the lab runs on Dec 10-11;
  - data for the portal: fenced `chart-data` blocks and
    `[SCHEDULED_TASK_CREATED]{...}[/SCHEDULED_TASK_CREATED]`, keeping any text around them.

  In the labs, no message the agent wrote as prose had one of those fields or types. In a live check
  on 2026-12-10, the reply after a skill read, a grep search and a memory search was only the
  agent's answer. The agent's questions (`userQuestion`) and approval requests (`approval`) stay,
  and `list-messages` returns every message.
- Until the agent starts on a message just sent, a thread may still read `Idle`, or the `Waiting`
  or `PendingApproval` it had before. In the first live run on Dec 14, the first state read after
  the service took each of the six messages sent during a run read `Processing`, but in one run a
  full read sent just before the service's answer listed the new message while the state still read
  `PendingApproval` ([record][send-run]). On the test agents the agent always started within
  0.1 s, but the CLI doesn't count on that: it counts the run as over only after it has seen
  `Processing`, or once a complete message follows the last user message. It reads the thread from
  that user message on, and fails if the agent hasn't started within 60 seconds. It also assumes
  that a sent message is listed by the time the call that sends it returns. The live checks are
  consistent with that: in that run, the first full read after the service's answer listed each of
  those six messages. In the live run on Dec 15 ([record][idle-run]), two reads right after the
  service took a message, before the first `Processing` read, gave `Idle` with the message listed
  and nothing after it.
- Once the agent has started, a thread that reads `Idle` or `Waiting` ends the wait, and the reply
  is what's listed after the last user message. The service lists a message only once it's
  complete, so a thread that read `Idle` before the answer was listed would give an empty reply. No
  live run recorded that. In the records of Dec 11 and Dec 14, 41 turns ended after `Processing`
  with a known answer, and every read of the messages from the first `Idle` or `Waiting` read on
  listed it; its `timeStamp`, which the service sets when the message completes, came 0.026 to
  0.973 s before that read. The live run on Dec 15, with a build of 42ac7fed, aimed at it: in 20
  turns, 10 of them with a 150-line answer that streamed for 6.5 to 14 s, no read gave `Idle`
  without the answer, the answer's `timeStamp` came 0.04 to 0.47 s before the first `Idle` read,
  and the ten CLI commands printed the whole answer ([record][idle-run]). That the service lists
  the answer before it sets `Idle` is inferred: a window shorter than the gaps between the reads,
  about 0.3 s, can't be ruled out. So when the thread reads `Idle` or `Waiting` with no reply
  listed, neither an answer's text nor a question, the CLI checks again for up to 5 seconds, within
  `--timeout`, and if none is listed by then, prints the empty reply with a warning that names
  `list-messages`. That has run offline only.
- An approved agent command that runs doesn't count as the agent starting on the last message
  either, since it may have started before that message, as when `send` sends during a run. The CLI
  keeps waiting while it runs, up to `--timeout`, and then as for any message: until the thread
  reads `Processing` or a complete message follows the last user message, with 60 seconds from its
  last check that saw the run for the agent to start. `thread wait` and the wait in `create` and
  `send` are the same wait. When the agent command is part of the agent's reply to the last
  message, its own message follows that message. The reply is what follows the last user message;
  after a message sent during a run, that was the agent's answer to it in every recorded thread,
  also when `thread wait` kept waiting through the end of the earlier turn's agent command while
  one that the message asked for ran, in the second live run on Dec 14 ([record][send-run-2];
  see `send`). When a check that read the thread as `PendingApproval` saw an agent command from
  the turn before the last message run, and that agent command had finished by the first sign of
  the agent starting on that message, the CLI warns that the reply may be the end of that turn,
  and only then (see `send`).
- States seen: `Processing`, `Idle`, `PendingApproval` (also while an agent command waits for
  authorization) and `Waiting` (the agent asked a question; `thread list-needs-attention` shows it
  pending on `Question`). The API reference also lists `Completed` and `Failed`. Neither has been
  seen: a cancelled run ended `Idle`, and no run could be made to fail. A failed run may also end
  `Idle`, with the agent's message saying so as the reply (to confirm live).
- On `PendingApproval`, the CLI reads the whole thread, as `send` and `approval list` do, since an
  agent command or tool call waiting for a decision may be anywhere in it. The runs saw them only
  after the last user message; the other case is covered offline. It reads all of it at the first
  such check only: later checks read again from the first message that holds an agent command that
  waits or runs, or a tool call that waits, since its status can still change, and keep the messages
  before it. It says what the thread waits for, each on a line of its own with its approval ID:
  agent commands and tool calls waiting for approval, with `approve` and `reject`, and those waiting
  for authorization, with `approve --use-my-permissions`, in the plural when several wait. A thread
  also reads `PendingApproval` while an approved agent command runs, with the agent command's
  `status` `Running` in its messages, and for about a second after. In the live run on Dec 11, where
  no message was sent during a run, that lasted for the whole run: 5 to 6 seconds for an `az tag
  update`, about 40 seconds for a run with the caller's permissions, and 121 to 153 seconds for an
  `az group wait`, and so it did in the control of the first live run on Dec 14. In runs 2 to 6 of
  that run, a message sent during the run made the thread read `Processing` at once, and `Idle` once
  the agent had answered it, while the agent command still ran; `send`'s wait in run 4, and `thread
  wait` after `send --no-wait` in run 5, then ended before the agent command did
  ([record][send-run]; see `send`). In the second, where the message asked for an agent command of
  its own, the thread read `Processing` after the message, then `PendingApproval` from when the
  agent proposed that agent command until it had run, and the earlier turn's agent command's end
  didn't change the state ([record][send-run-2]). So while the thread reads `PendingApproval`, an
  agent command runs and nothing waits, the CLI keeps waiting, up to `--timeout`, as during
  `Processing`. The CLI doesn't look for a tool call that runs, since none was seen in that state:
  in the run on Dec 11, the thread left `PendingApproval` within about a second after a tool
  approval was decided, and read `Processing`. The agent command the agent starts for an approved
  tool call counts as any other: in a lab run on Dec 10-11, a thread read `PendingApproval` while
  one was `Running`, and the next `thread wait` took about 5 minutes. When nothing runs or waits, it
  keeps checking, and points to the portal for that approval if the thread still reads that way
  after 60 seconds. `--timeout` ends each of these waits with the same error as during `Processing`,
  so a script can tell a wait that ran out from one that ended. On `Waiting`, it prints the question
  with its options and the `thread send` CLI command that answers it, with the answer in quotes, so
  that one with spaces or a semicolon stays one value. If the service reports `Failed`, the CLI
  command fails, with the agent's last reply as the reason. Agent commands, questions and that reply
  show the characters that aren't printable as escapes, as `send`'s question does; a question and
  the reply keep their line breaks and tabs.
- Output as for `create`.

### az sre thread cancel (built)

**Phase 2. Who:** Standard User.

Stop the agent's current run on a thread.

| Option | Required | Default | Description | Sent as |
|---|---|---|---|---|
| `--thread-id`, `-t` | Yes | | The thread's ID | Path |
| `--timeout` | No | 60 | Seconds to wait for the agent to stop before giving up, which fails the CLI command | |

REST:
- `POST /api/v1/threads/{threadId}/cancel` (no body) returns 202 with `"Cancellation in progress"`.
  An idle thread also gets 202, and a missing thread gets 404.
- A 202 doesn't confirm that the run stopped, so the CLI then checks the thread each second, with
  progress, until the agent isn't working on it, and fails if it still is after `--timeout` seconds,
  with an error that names the `thread wait` that keeps waiting. The agent works on the thread while
  it reads `Processing`, and while it reads `PendingApproval` because an approved agent command runs
  (see `thread wait`). A thread that reads `PendingApproval` with nothing waiting is checked again,
  and counts as stopped if it still reads that way at the last check. A thread that reads `Idle`
  counts as stopped, also while an approved agent command runs, as a thread did after the agent had
  answered a message sent during the run (see `thread send`). Output: `{"threadId", "state"}`.
- In the live checks the state was `Idle` at the first check. The reply being written was dropped;
  a reasoning summary the agent had finished before the cancel stayed, and nothing more arrived in
  the next 20 seconds. Cancelling an idle thread left its messages as they were. Whether a cancel
  stops an approved agent command that runs is to confirm live, and so is whether it stops a deep
  investigation, which the chat's Stop button cancels, as Microsoft Learn's
  [tutorial](https://learn.microsoft.com/azure/sre-agent/tutorial-deep-investigation#cancel-a-deep-investigation)
  says.

### az sre thread rename (built)

**Phase 2. Who:** Standard User.

| Option | Required | Default | Description | Sent as |
|---|---|---|---|---|
| `--thread-id`, `-t` | Yes | | The thread's ID | Path |
| `--title` | Yes | | The new title, up to 500 characters. Checked before sending | `title` |

REST: `POST /api/v1/threads/{threadId}/title` with `{"title": "..."}` returns 200 with the thread.
An empty title, or one over 500 characters, returns 400. A missing thread returns 204 and changes
nothing, so the CLI treats a 204 as a missing thread and exits with code 3. Renaming didn't change
`modifiedTimestamp`, so the thread keeps its place in `thread list`. The CLI refuses a title over
500 characters with its length: Azure CLI's own error quoted the whole title.

### az sre thread delete (built)

**Phase 2. Who:** Administrator only.

| Option | Required | Default | Description | Sent as |
|---|---|---|---|---|
| `--thread-id`, `-t` | Yes | | The thread's ID | Path |
| `--yes`, `-y` | No | Off | Don't ask for confirmation | |

REST: `DELETE /api/v1/threads/{threadId}` returns 204. A missing thread returns 404. Deleting a
thread also deletes the scheduled tasks bound to it, whose `threadId` is that thread: in a live
check, such a task was gone from the agent's list and from Azure Resource Manager afterwards. A live
report the agent wrote in the thread isn't deleted, and in a lab run it kept pointing to the deleted
thread. So the question before the delete names the thread and says both, and so does the error
without a terminal, which names `--yes`. The question is Azure CLI's confirmation, which `--yes`
skips, asked as `thread send` asks its own.

### az sre thread update (built)

**Phase 3. Who:** Standard User. Reader and Author get 403.

Change the mode the agent works in on one thread.

| Option | Required | Default | Description | Sent as |
|---|---|---|---|---|
| `--thread-id`, `-t` | Yes | | The thread's ID | Path |
| `--mode` | Yes | | `Review`, `Autonomous` or `ReadOnly` | `agentMode` |

REST:
- `POST /api/v1/threads/{threadId}/agentMode` with `{"agentMode": "<mode>"}` returns 200 with the
  thread. `GET /api/v1/threads/agentModes` lists the modes the agent allows: `["Review"]` on an
  agent in review mode, `["Review", "Autonomous"]` on one in autonomous mode.
- On an agent in review mode, `Autonomous` returns 400 "When global agent mode is Review, threads
  can only be set to Review mode."; `ReadOnly` was stored, and so was `Review` after it. A new
  thread's `agentMode` is null, the agent's own mode, and setting that mode left it null. A
  missing thread returns 404, and `{}` returns 400.
- In a `ReadOnly` thread on 2026-12-10, the agent refused an Azure CLI write: "I can't run this
  command because this session is read-only", and the tag stayed unset.
- The mode applies from the agent's next run on a message. On an agent in autonomous mode, a thread
  set to `Review` before its next message waited for an approval before a write; set right after
  `thread create`, it came too late for the first message, whose write ran without asking. The
  request that creates a thread ignored `agentMode`, both at its top and in `startMessage`. So the
  help says to start the thread with a question, change its mode, then send the request.

### az sre thread download-file (built)

**Phase 3. Who:** all four roles.

Download a file the agent made in a thread, such as a chart, a report or a draft.

| Option | Required | Default | Description | Sent as |
|---|---|---|---|---|
| `--thread-id`, `-t` | Yes | | The thread's ID | Path |
| `--name`, `-n` | Yes | | The file's name, its path in the thread, or the link in the agent's reply: `/api/files/<path>`, or a whole URL | Path, after the thread's ID |
| `--file`, `-f` | Yes | | Where to save it. A file in a folder that doesn't exist is refused before anything is sent. The CLI writes the file beside it and then moves it into place, so a write that fails partway leaves no partial file there | |
| `--overwrite` | No | Off | Replace `--file` if it exists. Without it, the CLI refuses before sending anything, and leaves a file that appears there later, during the download or while it's saved, as it is | |

REST:
- The agent's replies link a file it wrote as `/api/files/tmp/ThreadFiles/<threadId>/<file>`,
  which returns 400 as written ("The value 'tmp' is not valid" for `threadId`). The portal puts the
  thread's ID first: `GET /api/files/<threadId>/tmp/ThreadFiles/<threadId>/<file>` returns the
  file, with its own content type, such as `text/plain`, `text/html` or `image/png`, and so does
  `GET /api/files/<threadId>/<file>`. The path's slashes must stay as they are: escaped as `%2F`,
  the service answers 400 "invalid artifact path for this investigation". So the CLI takes the
  path after `/api/files/`, unquotes a link's segments and quotes each again, and puts the
  thread's ID first unless the link already starts with it. It refuses `.` and `..` segments, and a
  link to another thread's file, before sending anything: one whose path starts with another
  thread's ID, or names it after `tmp/ThreadFiles/`, as the agent's replies do. The service answers
  the second kind with a bare 400 "invalid artifact path for this investigation", so the error
  names that thread and the `--thread-id` that reads its file.
- A file of a type the service doesn't serve returns 400 "file type not allowed. Supported types:
  .pdf, .html, ...", a file outside the thread's files, such as one the agent wrote at
  `tmp/<file>`, returns 400 "invalid artifact path for this investigation", and a missing file or
  thread returns 404 with problem details. `GET /api/files/<threadId>` alone returns the same 400
  as an unsupported type: there's no list of a thread's files.
- The service sends the file's bytes. The generated operation would decode them as JSON, and its
  pipeline fails on a type such as `image/png`, so the CLI reads the response as a stream and saves
  its bytes, and it doesn't take a web page for the agent web app's page, since a report the agent
  made can be one. In the live check on 2026-12-10, a text file came back by its name, by the
  reply's link and by a whole URL, and a chart the agent drew with Python came back as a PNG file.
- Links to the agent's memories, `/api/files/memories/synthesizedKnowledge/<file>`, return 400
  ("The value 'memories' is not valid"), and 400 "invalid artifact path" after any thread's ID,
  so the CLI refuses them and points to the message where the agent wrote the memory (see
  Dropped).
- Output: `{"file", "size", "contentType"}`. A file the CLI can't write after the download, such as
  in a folder the caller can't write to, fails with the reason.

## thread hook

Hooks are created for the whole agent with `az sre hook create`. An on-demand hook
(`activationMode: onDemand`) runs only on threads where it's turned on, and an always-on hook on
every thread where it isn't turned off. `hook create` takes `activationMode` in any case, such as
the `ondemand` that the API lists, and sends `always` or `onDemand`.

### az sre thread hook list (built)

**Phase 3. Who:** all four roles.

| Option | Required | Default | Description | Sent as |
|---|---|---|---|---|
| `--thread-id`, `-t` | Yes | | The thread's ID | Path |

REST:
- `GET /api/v1/threads/{threadId}/hooks` returns
  `{"hooks": [{name, eventType, activationMode, description, isActive, isSystemHook, canModify}]}`.
  The envelope is `hooks`, not `value`, and the CLI prints the list.
- It includes five required `system__*` hooks, with `isSystemHook` true; the help shows how to
  leave them out with `--query`. `activationMode` is `required`, `always` or `ondemand`. An
  on-demand hook shows `isActive: false` until it's turned on.
- A missing thread returns 404 with problem details, and an ID that isn't a GUID 400.

### az sre thread hook enable and disable (built)

**Phase 3. Who:** Standard User. Reader and Author get 403.

Turn a hook on or off for one thread.

| Option | Required | Default | Description | Sent as |
|---|---|---|---|---|
| `--thread-id`, `-t` | Yes | | The thread's ID | Path |
| `--name`, `-n` | Yes | | The hook's name, from `thread hook list` | Path |

REST:
- `POST /api/v1/threads/{threadId}/hooks/{hookName}/activate` or `/deactivate` (no body; a body is
  ignored) returns 200 `{"message": "Hook '<name>' activated for thread"}`. The CLI then reads the
  thread's hooks and prints the hook, whose `isActive` showed the change at once.
- Both are idempotent and ignore the name's case. `disable` turns off an always-on hook for the
  thread, and `enable` turns it back on. A `required` hook, such as the `system__*` hooks, can't be
  turned off: 400 "Hook '<name>' has activation mode 'required' and cannot be deactivated.";
  turning one on returns 200 and changes nothing.
- The thread keeps its changes in `activatedHooks` and `deactivatedHooks`, with the name as sent.
- An unknown hook returns 404 `{"error": "Hook '<name>' not found."}`, and a missing thread 404
  with problem details; the CLI tells them apart by the body.

## incident

Incidents are threads with `source: "Incident"`, normally opened by the incident platform. Filters
use `incidentId`, `incidentStatus` and nested `incidentDetails/...` fields; there's no separate
incidents collection. Responses show `incidentId` as `status.incidentStatus.incidentId`, and the
`incidentStatus` the filter matches as `incidentDetails.incidentStatus`, which
`status.incidentStatus.status` doesn't always equal (see `incident list`). The test agents of the
live checks on Dec 2 and Dec 3 got no incidents from a platform: one had Azure Monitor, and no
incident thread came in the 28 minutes after the first of its alerts fired. So those checks used
incident threads made with `POST /api/v1/threads/incidents` and an `incidentId` in the body, which
the service kept: it was the thread's `status.incidentStatus.incidentId`, and the title became
`#<id>: <title>`. Their status was empty and their `incidentDetails` null. The lab runs on Dec 9,
and the live run on Dec 11, had Azure Monitor as the platform, and real alerts opened their
incidents: in the lab runs, 40 to 94 seconds after the alerts fired. Such a
thread opens with two messages written as the agent's: a fenced `incident-alert` block with the
alert's details, then "Alert received ... Initiating investigation". With no user message in the
thread, `thread wait` includes both in the reply.

### az sre incident list (built)

**Phase 1. Who:** all four roles.

List incident threads, most recently active first.

| Option | Required | Default | Description | Sent as |
|---|---|---|---|---|
| `--status` | No | | The incident's status on its platform, `incidentDetails.incidentStatus`, ignoring case. The lab runs' Azure Monitor incidents had `acknowledged` and `resolved`; which values other platforms give is to confirm live. `active`, `new` and `triggered` also match an incident without a status, such as the test incidents, and an Azure Monitor incident whose alert the agent hasn't acknowledged yet | `tolower(incidentStatus) eq '<status>'`, lowercased with each `'` doubled; for those three, `(tolower(incidentStatus) eq '<status>' or incidentStatus eq '')` |
| `--title-contains` | No | | Only incidents whose title contains this text, ignoring case | `contains(tolower(title),'<text>')`, with the text lowercased and each `'` doubled |
| `--top` | No | 25 | Maximum number of incidents, 0 to 2147483647. If there are more, a warning gives the `--skip` value that lists the next ones | `top`, plus one, as for `thread list` |
| `--skip` | No | 0 | Incidents to skip, for paging | `skip` |

REST:
- `GET /api/v1/threads?orderby=modifiedTimestamp desc&filter=source eq 'Incident' and ...`, the
  `thread list` route, with the clauses joined by `and`. Output: the threads, as `thread list`
  prints them.
- Paged as `thread list` is: the CLI asks for one incident more than `--top`, and if it comes back,
  leaves it out and warns that there are more incidents, naming the `--skip` value that lists the
  next ones. `--top 0` still asks for none. The two CLI commands share this code. On 2026-12-03, with
  three incidents, `--top 2` listed two and warned with `--skip 2`, and that page listed the third
  without a warning.
- In the live check, three incident threads came back newest first; `--top 1`, `--skip 1`,
  `--title-contains "o'BRIEN"`, `--status NEW` (all three) and `--status resolved` (none) gave
  what the table says.
- In the lab runs, an Azure Monitor incident had no `incidentDetails.incidentStatus` until the
  agent acknowledged its alert, within a minute or two where it did; then `acknowledged`,
  `resolved` once the alert resolved, and `acknowledged` again when another alert was merged in.
  In one lab the agent never acknowledged the alert, and the status went from none to `resolved`.
  While it had none, `--status new`, `active` and `triggered` matched it.
  `status.incidentStatus.status` said `new` before the agent acknowledged the alert. In one lab,
  an incident had `closed` there and `resolved` in `incidentDetails.incidentStatus`:
  `--status closed` found nothing, and `--status resolved` listed it.
- Nested paths such as `incidentDetails/incidentTitle` work as filters too, but `title` is enough:
  an incident thread's title includes the incident's title.
- `GET /api/v2/incidentManagement/incidents` looks up one incident by `incidentId` and can't list.

### az sre incident show (built)

**Phase 1. Who:** all four roles.

Show an incident's thread.

| Option | Required | Default | Description | Sent as |
|---|---|---|---|---|
| `--incident-id` | Yes | | The incident's ID on its platform, for example an IcM number: `status.incidentStatus.incidentId` in `incident list`. For Azure Monitor, that's the alert's GUID in lower case; the CLI command also takes the GUID in other cases, and the alert's resource ID | `filter` |

Azure CLI's guidelines reserve `-id` options for GUIDs, and incident numbers aren't GUIDs. The
stricter name would be `--incident`; the CLI command keeps `--incident-id`.

REST:
- `GET /api/v1/threads?orderby=modifiedTimestamp desc&filter=source eq 'Incident' and incidentId eq '<id>'`,
  with each `'` doubled and no `top`. In the live checks, every thread of the incident came back,
  two at most; whether the service has a default page size is to confirm live. A list item has
  the fields `thread show` returns (31, the same, in the live checks), so there's no second call.
- The filter matches the ID exactly. In the lab runs, an Azure Monitor incident's `incidentId` was
  its alert's GUID in lower case, and the GUID in upper case, or the alert's resource ID, which the
  incident's `portalUrl` carries, found nothing. So for an alert's GUID in another case, or its
  resource ID (`/subscriptions/<sub>/[...]/providers/Microsoft.AlertsManagement/alerts/<guid>`,
  under the subscription or under the alert's resource), the CLI sends
  `(incidentId eq '<id as given>' or incidentId eq '<GUID in lower case>')`. In the live run on
  Dec 11, the API answered that filter with 200 for an alert's GUID in upper case, and for its
  resource ID under the subscription and under the resource group the alert was about; the clause
  with the GUID in lower case is the one that matched. A resource ID under a resource inside a
  group, as an alert about the group's tags had, is covered offline only.
- One incident can have several threads, for example one per response plan that handles it (to
  confirm live). The CLI command then shows the most recently active one, so the output is always one
  thread, and a warning names the others for `thread show`. In the live check, two threads made
  with the same `incidentId` gave the newer one and named the older. In the lab runs, Azure Monitor
  gave each incident one thread, or with merging off each alert.
- With no match and an alert's GUID, the CLI tries `GET /api/v1/threads/byAlertId/{id}` with the
  GUID in lower case. In two lab runs, when a second alert was merged into an incident, the
  thread's `incidentId` became the newer alert's GUID, and the first alert's GUID found the thread
  only this way (200). Other platforms get 404 (to confirm live). Its 404 for an unknown ID has
  problem details. With no thread either way, the CLI command exits with code 3, like other `show`
  CLI commands.
- The thread's `incidentSource.incidentId`, for Azure Monitor the alert rule's resource ID, isn't
  looked up: whether a filter can match it is unknown.
- `GET /api/v2/incidentManagement/incidents?incidentId=<id>` returns the platform's own record, not
  a thread (to confirm live), and 500 without an incident platform. The CLI doesn't call it.

### az sre incident count (built)

**Phase 1. Who:** all four roles.

| Option | Required | Default | Description | Sent as |
|---|---|---|---|---|
| `--status` | No | | Count only incidents with this status | `filter`, as `incident list` sends it |
| `--title-contains` | No | | Same as `incident list` | `filter`, as `incident list` sends it |

REST: `GET /api/v1/threads/threadsCountByStatus?filter=` returns
`{"incidentStatusCounts": [{"status", "count"}], "investigationStatusCounts": [{"status", "count"}]}`.
It counts incident threads only, and the filter applies before counting: with three test
incidents both arrays showed `[{"status": "", "count": 3}]`, `--status resolved` gave empty arrays
and `--title-contains` counted one. So `--status` is sent as the filter, rather than picked from
the counts, and both arrays count the same incidents. The CLI sends no `top` or `skip`; whether
they would limit what's counted is to confirm live. Output: the counts. `incidentStatusCounts`
counts by `incidentDetails.incidentStatus`: in the lab runs, a new Azure Monitor incident counted
under `""` until the agent acknowledged its alert, or in one lab until it resolved, while its
`status.incidentStatus.status` said `new`.

### az sre incident create (built)

**Phase 2. Who:** Standard User. Reader and Author get 403.

Open an incident for the agent to investigate.

| Option | Required | Default | Description | Sent as |
|---|---|---|---|---|
| `--title` | Yes | | The incident's title | `title` |
| `--description` | Yes | | What's wrong. The service requires it | `description` |
| `--incident-id` | No | | The incident's ID, such as its number on your incident platform, which `incident show --incident-id` finds it by. | `incidentId` |

REST:
- `POST /api/v1/threads/incidents` with `{"title": "...", "description": "..."}`, and
  `"incidentId": "..."` with `--incident-id`, returns 201 with the new thread, whose `source` is
  `Incident`; the `Location` header has an internal address. A missing title or description
  returns 400 with problem details naming the field. Output: the thread.
- After a gateway's 502 or 504, or no answer, the incident may or may not have been opened, as for
  `thread create`, so the CLI says so and names `incident list` to check before running it again.
- With an incident ID, the thread keeps it as `status.incidentStatus.incidentId`, with an empty
  incident status, so `incident show --incident-id` finds it, and the title becomes
  `#<id>: <title>`. The service accepted a second incident with an ID another one had, as its own
  thread. It also accepted IDs with spaces, with a single quote and of 1,000 characters, kept each
  as sent, and `incident show --incident-id` found each. Longer IDs and other characters are to
  confirm live.
- Without one, the thread keeps the title as sent, and its `status` and `incidentDetails` are
  null, so `incident show` can't find it; `incident list` lists it.
- The thread opens with a "New Incident Reported" message containing the title, the description
  and any incident ID, written as the agent's (`role: SREAgent`, no `messageType`), and the agent
  then starts on it. With no user message in the thread, `thread wait` returns that message as
  part of the reply. The CLI leaves it there: unlike a scheduled task's prompt it has no markers,
  only its heading. The threads an incident platform opened in the labs started differently: with
  the alert as a fenced `incident-alert` block, which the CLI treats as the prompt (see
  `thread wait`), then the agent's "Alert received" message.
- These facts come from creating incident threads with the route itself, on 2026-11-30 without an
  incident ID and in phase 1's live check on 2026-12-02 with one, where the agent answered each
  within seconds, and from the built CLI command on 2026-12-03, with and without `--incident-id`.
  Whether a title has a length limit is to confirm live.

## approval

There are two kinds of pending item:
- **Agent commands.** In review mode, an agent command, such as an Azure CLI or kubectl call that
  the agent wants to run, can wait in the thread's messages as an `azCliExecution` or
  `kubectlExecution` object with `status: Pending`. A message also has a `psqlExecution` field; a
  psql agent command waiting is to confirm live. These are what users approve, and what the
  `approval` CLI commands handle. In the live checks and the lab runs, every agent command that
  changed resources waited, kubectl ones included. Read-only ones, such as `az vm show` or
  `az monitor metrics list`, ran without asking. Once, the agent ran `az group wait` in its
  terminal tool, which doesn't make an agent command, so nothing waited. In the live run on
  Dec 11, the agent's read tool refused it, so the agent ran it with its write tool, and it waited
  for approval; in that run, the agent also refused to run an Azure CLI write that didn't name
  `--subscription`. `az vm run-command invoke` waited even with a read-only script. `approval list`
  shows them with `kind` `agentCommand`.
- **Tool approvals.** A permission rule can make a tool ask first. With the agent-level rule
  `ask: ["RunAzCliWriteCommands"]` (`PUT /api/v2/agent/settings/global`, shown by
  `GET /api/v2/agent/settings/tools/builtin`), each Azure CLI write in a thread in review mode
  waited as a message's `approval` object, with `status: Pending`, the thread `PendingApproval`
  and its `thread list-needs-attention` item `pendingOn: "Approval"` with the reason "Permission
  rule requires approval for this tool." and no `executionId`. The rule didn't apply in a thread in
  autonomous mode, whose write ran. The lab runs on Dec 9 also saw one for a container app restart.
  `approval list` shows them with `kind` `toolCall`. Once a tool call was approved, the agent ran
  its `command` as an agent command, which ran at once with the agent's identity, or, where that
  identity lacked the permission, waited for authorization as an agent command does.

Approving runs the agent command with the agent's own identity. If that identity is denied, the
agent command waits for authorization (`PendingAuthorization`); approving it then runs it once with
the caller's permissions, on behalf of the caller. An agent command can get there without an
approval too: in the lab runs, read-only agent commands that the agent ran without asking waited
for authorization, such as a container registry read, and a read of a network security rule that
no longer existed, which failed with NotFound when run with the caller's permissions. [Agent permissions](https://learn.microsoft.com/azure/sre-agent/permissions)
says only an SRE Agent Administrator can authorize that, and the agent doesn't keep the
permissions. Only Administrator has `threads/approve/action`, so only Administrator can approve or
reject.

### az sre approval list (built)

**Phase 1, with phase 3's tool calls. Who:** all four roles.

| Option | Required | Default | Description | Sent as |
|---|---|---|---|---|
| `--thread-id`, `-t` | No | All threads | Only this thread's agent commands and tool calls | Skips `needsAttention` and reads only this thread |

REST:
- `GET /api/v1/threads/needsAttention` lists the threads that wait on a person, with `threadId`,
  `pendingOn` and `reason`. For an agent command, the live item had `pendingOn: "Approval,
  CliExecution"`, `executionId` and `executionType`, and in review-mode incidents in the lab runs,
  `"Approval, IncidentInput, CliExecution"`; for a tool approval, `pendingOn: "Approval"` without
  them. It also lists questions from the agent (`pendingOn: "Question"`), and in the lab runs,
  `"IncidentInput"` alone, with no `executionId`, while an incident's investigation waited, so
  `approval list` keeps only the threads whose item has an `executionId` or an `Approval` flag.
- For each of those threads, the thread's messages (`GET /api/v1/threads/{threadId}/messages`,
  every page), keeping the agent commands and tool approvals with status `Pending` or
  `PendingAuthorization`. Reading the messages doesn't rely on one item per thread: in a lab run, a
  thread waited on two agent commands for authorization at once, its item named one `executionId`,
  and `approval list` listed both.
- A tool approval in a message holds the whole record: `id`, `threadId`, `description`, `status`,
  `createdTimestamp`, `decisionTimestamp`, `decisionUser`, `oboTokenScope` (Azure Resource
  Manager's `.default` scope in the live checks), `approveScope`, `command` (the Azure CLI command,
  for `RunAzCliWriteCommands`), `promotionPattern` (such as `RunAzCliWriteCommands(*az tag *)`),
  `display` (`toolName` and `parameters`, each with `name`, `value` and whether it's redacted or
  truncated) and `perInvocationApproval`. Its `status` shows the decision, and its
  `decisionTimestamp` the time it was made.
- Output: one item per agent command or tool call, with `threadId`, `id`, `kind`
  (`agentCommand` or `toolCall`), `status`, `command`, `description`, `requiredScopes`,
  `createdTimestamp`, `executionType` (an agent command's message field) and `toolName` (a tool
  call's tool). A tool call without a `command` field shows its tool and parameters as `command`,
  such as `RestartContainerApp(name=web)`, and one waiting for authorization its `oboTokenScope` as
  `requiredScopes`. The item leaves out the rest of the message's object, which names the caller's
  account and IP address. With `-o table`, its columns are `ThreadId`, `ApprovalId`, `Kind`,
  `Status`, `Command` and `Description`.
- A thread with nothing waiting isn't named in a warning: a thread reads `PendingApproval` with
  nothing waiting for as long as an approved agent command runs, and for about a second after (see
  `thread wait`). In a lab run, right after an approved agent command completed, a thread still
  read `PendingApproval`, with its attention item still listed.
- `GET /api/v1/approvals/{threadId}` returns a bare array of the thread's tool approvals, the same
  records as the messages hold, and a decided record, with an all-zero `id` and status
  `Authorized`, for each attempt to run an agent command with the caller's permissions. It stayed
  `[]` while an agent command was pending, so the CLI reads the messages instead.
  `GET /api/v1/approvals/{threadId}/{id}` returns one record, but 500 with the web page for an
  unknown one.
- `GET /api/v1/{executionType}/{threadId}/{executionId}/status` returns `{id, command,
  description, status, requiredScopes, ...}`. In the runs, an approved agent command went from
  `Pending` to `Running`, then `Completed`, `Failed` or `PendingAuthorization`; approved again with
  the caller's permissions, from `PendingAuthorization` to `Running`, then `Completed` or
  `Failed`; and a rejected one from `Pending` or `PendingAuthorization` to `Cancelled`. `approve`,
  `reject` and `show` print it.

### az sre approval show (built)

**Phase 3. Who:** all four roles read the messages; the agent command's status route was checked
with Reader and Administrator (to confirm live for Standard User and Author).

Show one agent command or tool approval, waiting or decided, such as an agent command `approve`
stopped waiting for.

| Option | Required | Default | Description | Sent as |
|---|---|---|---|---|
| `--thread-id`, `-t` | Yes | | The thread's ID | Path |
| `--approval-id` | Yes | | Its `id` from `approval list`, or from the thread's messages | |

REST: the thread's messages, to find it, whatever the case of `--approval-id`. For an agent
command, `GET /api/v1/{executionType}/{threadId}/{executionId}/status`, which has the latest status
and the agent command's output, with the `id` as the message has it. For a tool approval, the
record the message holds. The record's own `toolName` is null, with the tool under `display`, so
the CLI adds `kind` `toolCall`, `toolName`, and `call`: what the agent waits to do, as
`approval list` gives it in `command`. It keeps the record's own fields as the service returned
them, `command` included: the CLI command the agent then runs as an agent command, which `approve`
follows, or null for a tool call the agent makes itself, such as a container app restart. Errors
that can't say how a decision ended, in `approve` and `reject`, name this CLI command.

### az sre approval approve and reject (built)

**Phase 1, with phase 3's tool calls. Who:** Administrator only.

| Option | Required | Default | Description | Sent as |
|---|---|---|---|---|
| `--thread-id`, `-t` | Yes | | The thread's ID | Path |
| `--approval-id` | Yes | | The `id` of the agent command or tool approval from `approval list`, a GUID | Path |
| `--yes`, `-y` | No | Off | `approve` only; rejecting runs nothing. Without it, the CLI shows the agent command or tool call and asks first, and without a terminal it fails with an error that shows it and names `--yes`. For one waiting for authorization, `--yes` alone fails and names `--use-my-permissions` | |
| `--use-my-permissions` | No | Off | `approve` only. Approves an agent command or tool call waiting for authorization without the question, with or without `--yes`; it runs with the caller's own permissions. One waiting with status `Pending` runs with the agent's identity, so it doesn't apply, and the CLI warns | |
| `--allow-in-thread` | No | Off | `approve` only, for a tool call. Also lets the agent make the calls that match the approval's `promotionPattern` in the same thread without asking. The question names the pattern; with `--yes`, which skips the question, the CLI warns with the pattern instead. The CLI refuses it for a tool call that needs an approval each time (`perInvocationApproval`), has no `promotionPattern` or waits for authorization, and warns that it doesn't apply to an agent command. A broad pattern allows a lot: in a lab, `RunAzCliWriteCommands(*az containerapp *)` let the agent redo, without asking, a change the user had undone | `approveScope: "thread"` |

REST for agent commands (confirmed):
- The CLI reads the thread's messages for the agent command, to get its `executionType`, its text
  and its status, and refuses an agent command that isn't `Pending` or `PendingAuthorization`. It
  finds the agent command whatever the case of `--approval-id`, and sends its `id` as the message
  has it, since the routes may not match it otherwise.
- `approve`'s question shows the agent command as the agent wrote it, except for characters that
  aren't printable, such as a line break, a carriage return or an escape sequence. Those could make
  the terminal show something other than the agent command that runs, so the question shows them
  as escapes, such as `\r` or `\x1b`, and says so. The scope that an agent command waiting for
  authorization runs with is shown the same way, in the question and in the errors that name it.
  So are the agent command's `requiredScopes` in the error after approving, when the agent command
  then waits for authorization; the service's answer when the agent can't get the caller's
  permissions; and the error output of an agent command that didn't complete, which keeps its line
  breaks and tabs.
- `POST /api/v1/{executionType}/{threadId}/{executionId}/action` with
  `{"action": "run" or "cancel", "user": "<caller's object ID>"}`. `user` is required: a request
  without it got 400. Every run sent the caller's own object ID, and the answer named the caller.
  The CLI reads the object ID from the token it sends to the agent. In the API checks on Nov 30
  ([their record][api-checks]), with an agent command ID that didn't exist, it
  answered 404 `{"error": "Execution not found"}` for `azCliExecution`, `kubectlExecution` and
  `psqlExecution`, and 405 with no body for `mcpToolExecution` and `genevaActionExecution`, other
  execution fields of a message, as for a made-up kind. Those checks sent the kinds in lower case;
  the same checks decided waiting agent commands through both `azcliexecution` and
  `azCliExecution`, as the CLI spells it.
- **Reject** (`cancel`) returns 200 `{"status": "Cancelled", "cancelledBy", "cancelledById",
  "cancelledTimestamp"}`, and the agent replies that the request was denied. The agent command's tag
  write never happened in the live check. `reject` takes the status from that answer and prints the
  answer, so a later read of the status that lags behind can't fail a rejection that took effect.
  It exits with code 0 only when the status is `Cancelled`; with any other status, it exits with an
  error that names it. When the answer has no status, or there's no answer, it reads the agent
  command's status instead, as `approve` does, and reads it again while it's still the status
  from before the rejection, for up to 60 seconds.
- **Approve** (`run`) returns 200 `{"status": "Running", ...}`. The CLI then reads `/status` every
  second until it's no longer `Pending` or `Running`, and prints it. In the live check, an approved
  `az tag update` was `Completed` after about 14 seconds, with `executedBy` naming the agent's
  identity, and the agent went on with the thread. `approve` doesn't take the status from the
  answer: in a live check, the answer to a run with the caller's permissions came back after the
  agent command had finished, with `completedTimestamp` set, and still said `Running`. In case a
  read right after the answer still gives the status from before the decision, such as
  `PendingAuthorization`, which no run saw, the CLI counts the agent command as not started until
  the status moves, unless the answer itself gives that status.
  - The CLI stops waiting with an error that names the last status it saw: 60 seconds after the
    decision's request ended if the agent command is still `Pending`, since it hasn't started, and
    in any case once 10 minutes have passed since it sent the decision. In the live checks and the
    lab runs, approved agent commands left `Pending` within about 10 seconds, so an agent command
    that stays `Pending` after it's approved is covered offline only (to confirm live).
  - If the agent's own identity can't run the agent command, the status becomes
    `PendingAuthorization` and the item lists its `requiredScopes`. `approve` then exits with an
    error that names that status and gives the CLI command that approves it with
    `--use-my-permissions`.
  - An agent command that fails for another reason went `PendingAuthorization` too when the agent's
    identity ran it: a tag update on a storage account that doesn't exist, in a group where that
    identity has Tag Contributor. Run with the caller's permissions, it then ended `Failed` with
    ResourceNotFound, and the service added "Access was still denied after running with your
    delegated (on-behalf-of) credentials, so re-granting will not help" to its `error`, which
    `approve` prints as the service wrote it.
  - Approving a `PendingAuthorization` agent command asks first with the scope it runs under, and
    sends `run` again with the header `x-sreagent-obo-scope: <scope>`, so the agent command runs
    with the caller's permissions. The scope is that of the token the agent gets on the caller's
    behalf to run the agent command, a downstream one such as Azure Resource Manager's, not the
    agent API's own. It's the scope, if any, that the agent's oboScope route,
    `GET /api/v1/agentIdentity/oboScope`, gives, or else the agent command's `requiredScopes`, such
    as `https://management.core.windows.net/.default`: the route returned `{"scope": null}` in
    every live check and lab run. With neither, the CLI points to the portal.
  - Because that runs with the caller's own permissions, `--yes` alone doesn't approve it: the
    CLI fails, names `--use-my-permissions`, and says the agent command would run with the caller's
    permissions. `--use-my-permissions` approves it without the question, with or without `--yes`.
    Without a terminal and without that flag, the CLI fails and names it.
  - In the live runs, that second call returned only when the agent command had finished, after
    about 40 seconds, and for an agent command that ran longer than about 100 seconds, a gateway
    answered 504 while it ran on (see below). So the CLI gives that call a read timeout of 10
    minutes, all of approve's wait, and reads the agent command's status for what's left of them
    after it. Other decisions are answered at once, so they keep azure-core's read timeout. The
    agent command was then `Completed`, with
    `executedBy` naming the caller. Whether an agent command can ask for another scope after that
    is to confirm live.
  - `requiredScopes` can name several scopes, joined by commas, and the CLI sends them as they
    are. In the lab runs, Azure Resource Manager's two scopes together, and a kubectl agent
    command's three, ran with the caller's permissions. Two lists couldn't run with the caller's
    permissions:
    - With a container registry's scope, `https://containerregistry.azure.net/.default`, the
      service answered 200 `{"status": "PendingAuthorization", "reason":
      "additional-scope-required"}`, after about 43 seconds in the live run on Dec 11, and the
      agent command stayed `PendingAuthorization`. That scope alone got 400 with Entra ID's
      AADSTS65002: the agent's app isn't allowed to ask for it.
    - With the agent API's own scope, `https://azuresre.dev/.default`, the service answered 401.
      That scope alone got 400 with AADSTS90009.

    The caller's sign-in was fine: the requests before the decision, with the same token,
    succeeded. In direct calls in the lab runs, Azure Resource Manager's scope alone, for agent
    commands whose `requiredScopes` named more, also got `additional-scope-required`, so the answer
    doesn't say which scope failed, and approving again got the same answer. So after a decision
    with the scope header, the CLI takes an answer of `PendingAuthorization`, a 401, or a 400 with
    an AADSTS error, to mean that the agent couldn't run the agent command with the caller's
    permissions. `approve` then exits with an error that names the scopes and the service's
    answer, says that approving it again won't help, and says to reject it or to give the agent's
    own identity the permission instead. A read of `/status` that still says
    `PendingAuthorization` after an answer of `Running` doesn't count: the CLI reads it again, and
    if it doesn't move within 60 seconds, or by the end of `approve`'s 10 minutes if that comes
    first, exits with the status it last saw.
  - If the agent command ends with a status other than `Completed`, such as `Failed` or
    `Cancelled`, it didn't complete, so `approve` exits with an error that gives the status and the
    agent command's `error`. `Failed` was seen live, both for an agent command run with the agent's
    identity and for one run with the caller's permissions. `Cancelled` after approving is covered
    by offline tests only: cancelling the thread's run (`POST /api/v1/threads/{threadId}/cancel`)
    or sending the thread a message didn't stop an agent command that was already running, which
    went on to `Completed`.
  - So `approve` exits with code 0 only when the agent command completed. The other outcomes after
    the decision, such as `Failed`, `PendingAuthorization` or a wait that ended first, exit with
    code 1, and the error names the agent command's status: Azure CLI documents only exit codes 0
    to 3 (success, an error, a parser error and a missing resource), so the outcomes don't get codes
    of their own.
- A gateway in front of the agent can give up on the decision's call before the agent answers. In a
  lab run, it answered 504 after about 108 seconds to the call that ran `az cosmosdb update` with
  the caller's permissions. The agent command ran on, and ended `Failed` about 50 seconds later,
  when the agent's runner timed it out (exit code 124). In the live run on Dec 11, the gateway
  answered 504 after about 101 seconds, and the runner ended agent commands with the same exit
  code after 121 seconds with the agent's identity, and after 132 and 153 seconds with the
  caller's permissions. So when the decision gets no answer or a
  gateway error (502, 503 or 504), the CLI says so in a warning, reads the agent command's status,
  as `approve` does after an answer, and reports how the agent command ended. Its messages then
  start with "Sent the decision on agent command ..." instead of "Approved" or "Rejected", since
  the agent may not have received it. It fails, saying the agent may not have received the
  decision, only if the status is still what it was before the decision when it stops reading it:
  60 seconds after the decision's request ended, or, for `approve`, when its 10 minutes end, if
  that comes first. When the decision is interrupted, the CLI says it may have taken effect, and
  names the CLI command that shows the agent command's status.
- In the live check, Reader got 403 from both `approve` and `reject`, the agent command stayed
  `Pending`, and `approval list` worked. Back as Administrator, `reject` then cancelled it.

REST for tool approvals (confirmed on 2026-12-09 and 2026-12-10, and in the lab runs, except as
noted):
- The CLI finds the tool approval in the thread's messages, as it finds an agent command, and
  refuses one that isn't `Pending` or `PendingAuthorization`. As for an agent command, it sends
  the approval's `id` as the message has it. `approve` asks first, with the tool call as
  `approval list` shows it, unless `--yes`.
- `POST /api/v1/approvals/{threadId}/{id}/decision` with
  `{"status", "user": "<caller's object ID>", "scope": "<the approval's oboTokenScope>",
  "approveScope": "none" or "thread"}`, as the portal sends it. `status` is `Approved` or
  `Cancelled` for a `Pending` approval; the portal sends `Authorized` for one waiting for
  authorization, with the header `x-sreagent-obo-scope`: the agent's `oboScope`, or else the
  approval's `oboTokenScope`. `POST /api/v1/approvals/{id}/approve` doesn't exist (405).
  - `Approved` returned 200 `{decisionMaker, decisionMakerName, decisionMakerId, decisionTimestamp,
    status}`; the response's `decisionTimestamp` wasn't the time of the decision, while the record's
    was. The agent then ran its `command` as an agent command with its own identity, not the
    approver's, despite `oboTokenScope`, and went on with the thread. In the live run on Dec 11, the
    agent command record that such a write left had `executedBy` with role `User`, but the activity
    log gave the agent's identity as the caller.
  - The service records the `user` it's sent as both `decisionUser.userId` and
    `decisionUser.displayName`, whatever the string is, so the record of a decision the CLI made
    shows the caller's object ID. The answer's `decisionMaker` is that string too, while its
    `decisionMakerName` and `decisionMakerId` come from the caller's token. The portal sends the
    `puid` claim of the user's token, or the object ID when the token has none, so its records show
    an ID too. Decided on Dec 11: the CLI keeps sending the caller's object ID, and the help of
    `approve` and `reject` says what the record shows.
  - `Cancelled` returned 200, with the same fields as `Approved`'s answer, and the agent replied
    that it hadn't run the call. It's the only way to decline: `Rejected`, `Denied` and other words
    returned 400 "Invalid status value: ...".
  - A scope other than the approval's returned 400 "Requested scope mismatch: expected ...,
    received ...", and `{}` 400 naming `status`, `user` and `scope`. `approveScope` is optional.
  - A decided approval returned 409 "Cannot re-approve. This operation was already Approved by ...",
    and an unknown one 404 `{"error": "Approval not found"}`. `Authorized` on a `Pending` approval
    returned 500.
  - `approveScope: "thread"` added the approval's `promotionPattern` to the thread's permissions
    (`GET /api/v2/threads/{threadId}/permissions` returned
    `{"allow": ["RunAzCliWriteCommands(*az tag *)"], "ask": [], "deny": []}`), and the agent's next
    tag write in the thread ran without asking. The record's own `approveScope` stayed `none`.
    For a tool call without a `promotionPattern`, in the lab runs on 2026-12-11, the service also
    answered 200, but saved nothing: the thread's permissions stayed empty. So `approve` refuses
    `--allow-in-thread` for such a call, and its question offers it only with a pattern, which it
    names.
- `approve` then reads the thread's messages until the record shows the decision, up to 30
  seconds after the decision's request ended; the record showed the decision at once in the live
  checks. As for an agent command, an answer that gives the status from before the decision ends
  that wait at once.
- Approving a tool call with a `command` field, such as an Azure CLI write, doesn't run what the
  field holds: the agent then runs it as an agent command, which can complete, fail or wait for
  authorization. In the live checks, that agent command appeared in the thread within a second of
  the decision, after the approval, with the approval's `command` and `agentContextId`; the
  approval's `toolCallId` was null, so it doesn't link them. Nor did anything else: the approval's
  `orchestrationId` and `consumedTimestamp` were null, and the agent command's
  `originalFunctionCall` named only its own call. So the CLI's match is a best guess: the first
  agent command after the approval with the same `command`, and the same `agentContextId` when both
  have one. `approve` waits for that agent command as for one it approves, prints its status, and
  exits with code 0 only when it completes.
  For `PendingAuthorization`, the error gives the CLI command that approves that agent command with
  `--use-my-permissions`. If none appears within 60 seconds after the decision's request ended,
  `approve` fails, since it can't tell whether the agent ran the call.
- As for an agent command it approves, `approve`'s limits count from the decision on the tool
  call. The waits for the record to show the decision, for the agent command to appear and for it
  to start all end 60 seconds after the decision's request ended. The whole wait ends 10 minutes
  after the decision was sent, so after a decision that takes most of them, as one with the
  caller's permissions can, the other waits get only what's left. The errors give the seconds
  since the decision was sent.
- A tool call without a `command` field, such as a container app restart, isn't run as an agent
  command, so `approve` prints the record and exits with code 0 once it shows `Approved` or
  `Authorized`, which says only that the approval was recorded.
- `reject` takes the status from the decision's answer and prints the answer, as it does for an
  agent command, so a later read of the record that lags behind can't fail a rejection that took
  effect. The answer's `decisionTimestamp` isn't the decision's time; `approval show` gives the
  record's. `reject` exits with code 0 only when the status is `Cancelled`. When the answer has no
  status, or there's no answer, it reads the record instead, as `approve` does.
- When the agent's identity lacked the permission, the tool approval was decided `Approved`, and
  its `command` then waited as an agent command with status `PendingAuthorization`, which
  `approve --use-my-permissions` ran with the caller's permissions. A tool approval that waits for
  authorization itself wasn't seen, so the `Authorized` decision the portal sends is to confirm
  live. The CLI gives that decision a read timeout of 10 minutes, all of approve's wait, as it does
  for an agent command run with the caller's permissions, since the service may answer it only once
  the call has run. `Approved` and `Cancelled` were answered at once, so they keep azure-core's read
  timeout. The CLI also reads that decision's outcome as it reads an agent command's run with the
  caller's permissions: an answer of 401, or 400 with Entra ID's AADSTS error, the tool approval
  still `PendingAuthorization` after the decision, or the agent command the agent then starts for
  the call ending `PendingAuthorization`, means that the agent couldn't get the caller's
  permissions. So `approve` fails, saying that approving it again won't help, and names the tool
  approval or that agent command to reject. Whether the service answers that way is to confirm
  live, with the rest of `Authorized`.
- A decision that gets no answer or a gateway error is checked as an agent command's is: the CLI
  says so in a warning and reads the record, and fails, saying the agent may not have received the
  decision, only if the record still shows the status it had before once that read's 30 seconds
  end. When the decision is interrupted, the CLI says it may have taken effect and names
  `approval show`.
- Reader and Author got 403 from the decision route.

## knowledge (existing group)

Memory commands join `knowledge`: the portal treats memory and knowledge as one feature, and
`knowledge create` files appear in the agent's memory as `knowledge_<name>.<ext>`.

### az sre knowledge search (built)

**Phase 2. Who:** Reader and Standard User. Author gets 403.

| Option | Required | Default | Description | Sent as |
|---|---|---|---|---|
| `--text` | Yes | | What to search for. `--query` is taken by Azure CLI's global JMESPath option | `query` |
| `--top` | No | 10 | Maximum number of matches | Applied by the CLI |

REST:
- `GET /api/v1/agentmemory/documents?query=<text>` returns 200 `{"results": ["<string>", ...]}`,
  most relevant first.
- Each string is a piece of a document of up to about 4,000 characters. A small text file's match
  is the file's whole stored JSON document, `{"Id", "Title", "Type", "Filter", "Contents",
  "DerivedTypeName"}` followed by a newline. A longer text file's matches are pieces of that
  JSON's text, which don't parse: in the labs they were cut at spaces, the first started with
  `{"Id":...,"Contents":"`, the last ended with `","DerivedTypeName":"UserDocument"}`, and all
  kept the JSON's escapes, such as `\n` and `\u0060`. PDF and Office files' matches may be plain
  text (to confirm live).
- So the CLI prints every match as a document with those six fields. A match that parses as a
  JSON object prints as that object. For a piece, the CLI takes Id, Title, Type and Filter from a
  first piece and DerivedTypeName from a last one, and reads the JSON escapes in the piece of
  Contents when they're all valid; the fields a piece doesn't hold are null.
- On a test agent with a small file and a 28,000-character one, every search returned all 9 pieces.
  In a live check on 2026-12-10, a 9,600-character Markdown file's search returned 3 pieces, and
  each printed as a document: the first with its Title, the last with its DerivedTypeName, and all
  with their Contents' escapes read.
- `q` returns 400. `k` is accepted but doesn't limit the results, so the CLI cuts the list to
  `--top` itself.

### az sre knowledge show-status (built)

**Phase 2. Who:** Reader and Standard User.

Show whether the memory index is ready. This explains the 405 that knowledge writes get while
indexing runs. Only the common options.

REST:
- `GET /api/v1/agentmemory/status` returns
  `{enabled, documentRetrievalEnabled, trajectoryRetrievalEnabled, userMemoryRetrievalEnabled, message}`.
- `GET /api/v1/agentmemory/indexer-status` returns
  `{status, lastRunTime, lastExecution: {status, startTime, endTime, documentsProcessed, documentsFailed, itemErrors, ...}, warnings, errors}`.
  Its `status` stayed `Running` even when idle, so the help points to `lastExecution`.
- Output: the first response, with the second under `indexer`.
- `GET /api/v1/AgentMemory/files/count` returns a file count; `show-status` doesn't call it.

### az sre knowledge reindex (built)

**Phase 3. Who:** Standard User. Reader and Author get 403.

REST: `POST /api/v1/agentmemory/rebuildIndex` (any case; a body is ignored) returns 200
`{"message": "Indexing triggered successfully."}`, and the CLI prints it. `knowledge show-status`
shows the run as `indexer.lastExecution`. There's no `--no-wait`, so the group doesn't need a
`knowledge wait`.

## knowledge file

The files in the agent's memory: the files of knowledge sources, which `knowledge list` also
shows, and files uploaded directly to the agent's API with `POST /api/v1/agentmemory/upload`
(multipart, field `files`), as some labs' setup does. Such a file is searchable, but no
`knowledge` CLI command listed or deleted it before.

### az sre knowledge file list (built)

**Phase 3. Who:** Reader and Standard User. Author gets 403.

| Option | Required | Default | Description | Sent as |
|---|---|---|---|---|
| `--prefix` | No | | Only the files whose names start with this, such as `knowledge_` | `prefix` |

REST: `GET /api/v1/agentmemory/files` returns `{"files": [{name, isIndexed, errorReason}],
"continuationToken"}`. The CLI reads every page, as `knowledge list` does (see Changes to existing
commands), and doesn't take `pageSize` or `continuationToken`. An uploaded file showed `isIndexed`
false for about 30 seconds, then true. The memories the agent saves itself aren't listed.

### az sre knowledge file delete (built)

**Phase 3. Who:** Administrator only.

| Option | Required | Default | Description | Sent as |
|---|---|---|---|---|
| `--name`, `-n` | Yes | | The file's name, from `knowledge file list` | Path |
| `--yes`, `-y` | No | Off | Don't ask for confirmation | |

REST: `DELETE /api/v1/agentmemory/document/{name}` returns 200
`{"message": "Document '<name>' deleted successfully"}`, and the file is no longer listed. Again,
or for a name that isn't there, 404 `{"error": "Document '<name>' not found or could not be
deleted"}`. `GET` on that path returns 404, and a search for its content 26 seconds later found
nothing. The CLI command asks first, naming the file, since the agent no longer finds its content,
and so does its error without a terminal; a knowledge source itself is deleted with `knowledge
delete`.

## automation scheduled-task (existing group)

### az sre automation scheduled-task run (built)

**Phase 2. Who:** Standard User.

Run a scheduled task now, even if it's paused.

| Option | Required | Default | Description | Sent as |
|---|---|---|---|---|
| `--name`, `-n` | Yes | | The task's name, or its ID | Looked up, then path |

REST:
- The CLI finds the task's ID by name with `GET /api/v1/scheduledtasks`, which returns a bare array
  of `{id, name, status, cronExpression, threadId, ...}`. In every recorded case, a task's name
  there was its resource name in Azure Resource Manager: for tasks created through Azure Resource
  Manager, through the agent's own API, and by the agent in a chat. Whether that holds however a
  task was created is to confirm live: an HTTP trigger created through the agent's own API has its
  ID as its resource name instead.
- The CLI takes the task with the name in the case given; if none has it, the task with the name
  in another case, as Azure Resource Manager matches names; and if none has that, the task with
  `--name` as its ID. When several tasks match, it fails and lists their IDs, which `--name`
  takes, and when none does, it fails with code 3.
- `POST /api/v1/scheduledtasks/{taskId}/execute` returns 200
  `{"message": "Task execution initiated successfully", "execution": {executionTime, threadId, success, durationMs, completed, ...}}`.
  Output: the `execution` object.
- After a gateway's 502 or 504, or no answer, to that request, the run may or may not have started,
  as for `thread create`, so the CLI says so and names `list-runs` to check before running it again.
  An error in the lookup before it keeps its own message, since nothing was sent to run the task.
- It runs paused tasks too, and the help says so. The task stayed `Paused` afterwards.
- The run started with `success` true and `completed` false, and `list-runs` showed it with
  `completed` true and its `durationMs` once the agent had stopped working on it. In the labs that
  was also while a review-mode run's thread still waited for an approval. `success` was false only
  for a cancelled run: it stayed true for runs that didn't do the task's job, such as one whose
  subagent didn't exist and that got a 401 from GitHub. So the `list-runs` help says to check the
  thread.
- The run's thread has `source: "ScheduledTask"` and the title "Scheduled Task: <name>", and opens
  with the task's prompt as the agent's message, `[SCHEDULED_TASK_EXECUTION]{...}`, with the same
  `author` and `messageType` as the agent's own messages; only those markers tell it apart. With no
  user message in the thread, `thread wait` returned that message as part of the reply in the live
  check. So the CLI treats it like a user's message: the reply is the agent's answer to it, and
  `thread list-messages` still lists it. On 2026-12-03, `thread wait` right after `run` replied
  with only the agent's answer, and `list-messages` listed the prompt first.

### az sre automation scheduled-task list-runs (built)

**Phase 2. Who:** Standard User. Reader and Author get 403.

| Option | Required | Default | Description | Sent as |
|---|---|---|---|---|
| `--name`, `-n` | Yes | | The task's name, or its ID | Looked up as for `run`, then path |

REST:
- `GET /api/v1/scheduledtasks/{taskId}/executions` returns a bare array of the `execution` objects
  above, newest first. Each run's thread has `source: "ScheduledTask"`, so `thread list-messages`
  shows what happened.
- An unknown ID returns 200 `[]`, so the CLI fails when `--name` doesn't resolve.

## connector (existing group)

### az sre connector test (built)

**Phase 2. Who:** Author. Standard User gets 403.

| Option | Required | Default | Description | Sent as |
|---|---|---|---|---|
| `--name`, `-n` | Yes | | The connector's name. Names such as `..` are refused before sending | Path |

REST:
- First `GET /api/v2/extendedAgent/connectors/{name}`. Then
  `POST /api/v2/extendedAgent/connectors/{name}/testconnection`, with that definition as the body.
  It returns 200 `{connectorName, success, tools, totalCount, errorMessage, responseTimeMs, clusterResults}`.
- The body is required: `{}` returns 400 and no body returns 415. The CLI sends the definition as
  the agent returned it, nulls included. In a live check its `endpoint` read null, yet the test of
  a working MCP server succeeded and listed its 3 tools, named with the connector's name as a
  prefix.
- The service tests MCP, Kusto, AWS and GCP connectors; others, including knowledge sources, get
  400 "Test connection is only supported for MCP, KustoClient, AWSCloudProvider, and
  GcpCloudProvider connectors." The labs' newer service also tests Prometheus connectors, and its
  message names them.
- A Kusto connector made with `az sre connector create --data-source` failed its test with
  "KustoClient test connection requires extendedProperties.kustoConnectors with Kusto cluster
  URIs": its definition has no `extendedProperties`.
- `errorMessage` is many lines long for an MCP connector: the agent's log of the connection, with
  tracebacks, twice. When `success` is false the CLI command fails with the log's ERROR lines and
  the errors its tracebacks end in, each once, or else with its last line; `--debug` shows the whole
  log. The log can hold text from the connector's own server, so both show characters that aren't
  printable as escapes, as the thread CLI commands show text the agent wrote.

### az sre connector show-status (built)

**Phase 2. Who:** Standard User and Author. Reader gets 403.

| Option | Required | Default | Description | Sent as |
|---|---|---|---|---|
| `--name`, `-n` | Yes | | The connector's name. Names such as `..` are refused before sending | Path |

REST: `GET /api/v2/extendedAgent/connectors/{name}/status` returns 200
`{name, type, healthy, message, details, status, executionTimeMs}`, for example
`"status": "Connecting"` with `"healthy": false`. A working MCP connector showed `Connected`,
`healthy` true, and `details` with `tools`, `lastHeartbeat` and `consecutivePingFailures`. A Kusto
connector showed `type` `Mcp`. Knowledge connectors and unknown names return 404. The CLI then
reads the connector's definition, as `connector test` does. For a knowledge source, whose
definition has the `dataConnectorType` ARM shows (in a live check on 2026-12-10, a file source's
was `KnowledgeFile`, with `type` `KnowledgeItem`), it says that knowledge sources have no status
and points to `knowledge show-status`, and to `knowledge list` unless `--agent-url` named the
agent. Otherwise, or when the definition can't be read, it says the connector wasn't found. In
that check, the CLI said the first for the file source and the second for an unknown name. In the
labs the response also had `requiredAction`, null for every connector seen; what it says when the
user must act, such as sign in, is to confirm live.

## response-plan (existing group)

### az sre response-plan preview (built)

**Phase 3. Who:** all four roles, on an agent with Azure Monitor as its incident platform; every
role got 500 without an incident platform.

Show which incidents a plan would match: a saved plan's (`--name`), or the criteria the match
options give, as the portal's plan editor previews them.

| Option | Required | Default | Description | Sent as |
|---|---|---|---|---|
| `--name`, `-n` | No | | A saved plan; the CLI reads its criteria. Not with the match options | `Filter` |
| `--priority`, `--title-contains`, `--title-not-contains`, `--incident-type`, `--impacted-service`, `--owning-team` | No | | `response-plan create`'s match options, other than Azure Monitor's own | `Filter`, as the plan saves them |
| `--keywords` | No | | Words, any of which must be in the title or description, ignoring case. Goes with either. The CLI applies them to the incidents the query returns | Not sent; with keywords, `PageSize` is 5,000 |
| `--status` | No | All | Incident statuses, ignoring case. The platform decides what each matches: with Azure Monitor, the alert's own state, which can differ from the incident's `status` in the list | `Statuses` |
| `--days` | No | 7 | How far back to look, as the portal's preview does by default | `DurationInDays` |
| `--top` | No | 50 | Maximum number of incidents, up to 4,999. If more match, a warning says so | `PageSize`, plus one, and `PageNumber` 1 |

REST:
- `POST /api/v2/incidentManagement/incidents/query` with `{"Filter": {...}, "DurationInDays",
  "Statuses": [...], "PageSize", "PageNumber"}` (names ignore case) returns
  `{"items": [incident], "totalCount"}`. With Azure Monitor, an item is the platform's incident:
  `id` (the alert's GUID), `alertId`, `title`, `description`, `status`, `priority`, `incidentType`,
  `createdAt`, `targetResourceId`, `threadId` and `properties.essentials`. Items came newest first
  in every live check, from one page to the next too, so the first page holds the newest; the CLI
  lists them newest first.
- Neither `Filter` nor `Keywords` returns 400 "Invalid query request", so the CLI always sends a
  `Filter`; an empty one matches every incident, as a plan without criteria does. A `null`
  `Filter` returns 400 "Invalid incident filter document". `Keywords` as a string returns 500.
- The query ignores `Keywords` whenever it has a `Filter`, even an empty one. In the lab runs and in
  a live check on 2026-12-11 with eight Azure Monitor incidents, `{"Filter": {}, "Keywords":
  ["zzzqqq"]}` returned all eight, and so did a `Filter` of `priorities` with a keyword no title
  had, while `Statuses` and `DurationInDays` still applied. Without a `Filter`, the query matched
  only the first keyword, against the title alone, ignoring case: `["alpha", "charlie"]` returned
  only the incidents with "alpha" in their title, and a word only in the description matched
  nothing. (On 2026-12-09 the CLI's own check used a keyword every title had, so it missed this.)
  So the CLI doesn't send `Keywords`. It asks for the largest page, 5,000 incidents, and keeps
  those whose title or description contains any of the keywords, ignoring case, before `--top`
  applies. If the page is full, it warns that the search stopped there, and says to narrow it with
  `--days` or the match options.
- With Azure Monitor, `priorities`, `titleContains` and `titleNotContains` limited the incidents,
  but `impactedService`, `incidentTypes`, `owningTeamIds`, `alertId` and `targetResourceType` were
  ignored, and `targetResource` matched no incident, not even one on that resource, in either case.
  `azMonitorFilterSettings`, where `create` keeps those three, returns 400 "Unknown incident filter
  properties: azMonitorFilterSettings", as does any field the query doesn't know. The portal's
  preview sends none of Azure Monitor's criteria, so the CLI command doesn't take them, and for a
  saved plan that has them it leaves them out with a warning.
- For `--name`, `GET /api/v2/incidentManagement/incidentFilters/{name}` returns `{name, type, tags,
  properties}`, and 404 with problem details for an unknown plan. Sent back as the `Filter`, a
  plan's settings, such as `etag`, `incidentPlatform`, `handlingAgents`, `isEnabled`, `createdAt`
  and `icmFilterSettings`, returned 400 as unknown filter properties, so the CLI sends only its
  criteria, without the empty ones (`""` and `[]`) a plan saved from the portal has. If the query
  still names a criterion as unknown, the CLI warns and sends the query again without it.
- `PageSize` 5,000 worked, and `PageSize` 0 or a `PageNumber` below 1 got the default.
  `totalCount` counted the incidents up to the end of the page asked for, not all that match, so
  the CLI asks for one incident more than `--top` to tell whether there are more. `DurationInDays`
  0 returned none. `Statuses` as a string returned 500. A status filter of `closed` returned the
  `acknowledged` incidents, so the platform decides what a status matches, and the help says so.
  An incident's `threadId` was null in the lab runs and the live checks, even for an incident the
  agent had a thread for, so the help points to `incident show --incident-id <id>`, which finds it.
- Without an incident platform, as phase 2's check found, a query with a `Filter` or `Keywords`
  returns 500 "Failed to query incidents", and the CLI says the agent may have no incident
  platform and how to check.
- With `-o table`, the columns are `IncidentId`, `Priority`, `Status`, `Created` and `Title`.
- This replaces `incident query` from the earlier CLI commands at tag `data-plane-thread-incident`.

## live-report

Live reports are web pages the agent writes and saves when asked to in a thread, such as with
`thread create`; a report can query the agent's connectors each time it's opened in the portal.
The agent's message then holds a `liveReportCard` with the report's `reportId` and
`versionNumber`. The CLI commands view the reports; writing and changing one happens in a thread.

On the test agent, the agent wouldn't save a report that queries a Log Analytics or MCP connector,
saying their query tools weren't available to live reports, even after a restart; it saved a
static report. A lab's agent saved one that queries Application Insights.

The routes take the agent's resource name, ignoring case:
`/api/v1/agents/{agentName}/reports`. The portal reads the name from the agent's resource ID, or
else from its endpoint: the hostname's first label, up to its last `--`. The CLI uses
`--agent-name`, or the endpoint with `--agent-url`, for every request, including `download`'s
read of the current version. Another agent's name lists no reports.

### az sre live-report list (built)

**Phase 3. Who:** all four roles.

REST: `GET /api/v1/agents/{agentName}/reports` returns a bare array of `{id, agentId, name,
description, createdAt, updatedAt, currentVersionNumber, authoringThreadId, hasThumbnail}`. `id`
is `livereport-<GUID>`, and `authoringThreadId` the thread where the agent wrote it. With
`-o table`, the columns are `ReportId`, `Name`, `Version`, `Updated` and `AuthoringThreadId`.

### az sre live-report show (built)

**Phase 3. Who:** Reader and Administrator; Standard User and Author, which can list the reports,
are to confirm live, so the help and a 403 name only Reader and Administrator.

| Option | Required | Default | Description | Sent as |
|---|---|---|---|---|
| `--report-id` | Yes | | The report's `id` | Path |

REST: `GET .../reports/{reportId}` returns `{"report": {...}, "currentHtml": "<html>"}`, and 404
with problem details for an unknown report. The CLI prints the report, without its HTML, which
`download` saves, and adds `link`: the report's link in the portal, as its "Copy link to report"
gives it, `https://sre.azure.com/agents<agent's resource ID>/views/liveReports/<id>`, or with
`--agent-url`,
`https://sre.azure.com/externalagents/<hostname's first label>/?agentUrl=<endpoint>#/views/liveReports/<id>`.
Outside Azure's public cloud, whose portal the CLI doesn't know, `link` is null. Opening the link
wasn't checked.

### az sre live-report list-versions (built)

**Phase 3. Who:** Reader and Administrator; Standard User and Author, which can list the reports,
are to confirm live, so the help and a 403 name only Reader and Administrator.

REST: `GET .../reports/{reportId}/versions` returns a bare array of `{versionNumber, createdAt,
createdByUserId, name, description}`; `createdByUserId` was `agent`.

### az sre live-report download (built)

**Phase 3. Who:** Reader and Administrator; Standard User and Author, which can list the reports,
are to confirm live, so the help and a 403 name only Reader and Administrator.

| Option | Required | Default | Description | Sent as |
|---|---|---|---|---|
| `--report-id` | Yes | | The report's `id` | Path |
| `--version` | No | The current one | A version's number | Path |
| `--file`, `-f` | Yes | | Where to save the HTML, as for `thread download-file` | |
| `--overwrite` | No | Off | Replace `--file` if it exists | |

REST: `GET .../reports/{reportId}/versions/{versionNumber}` returns `{versionNumber, createdAt,
createdByUserId, name, description, html}`, and 404 for a version the report doesn't have. Without
`--version`, the CLI first reads the report's `currentVersionNumber`. The HTML is the page as the
agent wrote it; opened outside the portal, it doesn't query the agent's connectors. Output:
`{"file", "size", "versionNumber"}`.

## Changes to existing commands

- `thread send` (phase 2, built): `--subagent`, sent as the message's `agent` and checked like
  `create --subagent`. `create --subagent` reaches only the first message, so follow-ups go to the
  main agent unless they name the subagent too.
- `knowledge list` (phase 2, built): adds `memoryFiles` to each knowledge source that has a file
  in the agent's memory: the file's name there, `isIndexed` and `errorReason`.
  - REST: `GET /api/v1/agentmemory/files?prefix=knowledge_` returns
    `{"files": [{name, isIndexed, errorReason}], "continuationToken"}`. The CLI follows
    `continuationToken` until it's empty, and stops if a token comes back a second time. It
    doesn't send `pageSize`, which pages too.
  - `knowledge create` names a source's file `knowledge_<name>.<extension>`: `.txt` for
    `--type text`, also when the text comes from a `.md` file, the file's own extension for
    `--type file`, and `.html` for `--type webpage`. A source's name can have a dot, and the
    service still adds an extension: in a lab, source `zava-architecture.md`'s file was
    `knowledge_zava-architecture.md.bin`. So the CLI gives a file to the source whose name,
    ignoring case as Azure Resource Manager does, follows `knowledge_` and is followed by a dot,
    the longest such name if there are several: `knowledge_zava-architecture.md` goes to source
    `zava-architecture`, and `knowledge_zava-architecture.md.bin` to `zava-architecture.md`. A
    file named `knowledge_` and a source's name, with nothing after it, goes to that source only
    when no name is followed by a dot. In a live check on 2026-12-10, source `lfdoc.md`, made
    through the agent's API, got `knowledge_lfdoc.md.bin`, and source `lfdoc`, made with
    `knowledge create`, got `knowledge_lfdoc.md`.
  - A new file showed `isIndexed` false, with an `errorReason`, for about a minute before it was
    indexed. In the live check on 2026-12-07, the text and file sources' files were indexed within
    10 seconds, but the web page's file stayed `isIndexed` false, with the same `errorReason`, for
    the 9 minutes the check watched it, and a search didn't find the page's text. In the labs, no
    web page's file was indexed in 47 to more than 70 minutes.
  - In that check, `knowledge list` sent `GET /api/v1/agentmemory/files?prefix=knowledge_` once,
    besides its two requests to Azure Resource Manager, for the connectors and the agent's
    endpoint.
  - The call needs `memory/read`, which Author lacks. When it fails, for that or because the agent
    is stopped, `knowledge list` lists the sources as before, without `memoryFiles`, and the reason
    goes to the debug log. It sends the request once: after a 429 or a gateway error it doesn't
    try again, which would print warnings and wait.
- `automation scheduled-task pause` and `resume`: no change. They set the task's `status` through
  ARM; `POST /api/v1/scheduledtasks/{taskId}/pause` and `/resume` could be a fallback.
- `usage list --by-thread` (phase 3, built): each thread's agent units, most first. It's an ARM
  call, like the rest of `usage list`.
  - REST: `GET <agent's resource ID>/dailyUsageDetails?api-version=2026-01-01&startTime=&endTime=`
    returns `{"value": [{date, name: {value: "AgentUnits", localizedValue}, source, threadId,
    value}], "nextLink"}`, one row per thread and day, as the portal's usage page reads it. `source`
    was `Thread` or `Incident`. `startTime` and `endTime` take dates or times, and without them the
    service picks the days; more than 60 days apart returns 400 "Time range cannot exceed 60 days",
    and an end before the start 400 too. In the live check, the rows of threads that ran in the
    evening were there within the hour.
  - The CLI follows `nextLink`, and sums each thread's rows, by thread, `source` and meter, into
    `{threadId, source, name, value, dates}`, rounded to six decimals. `--daily` with
    `--by-thread` lists the rows as the service gives them. `--start-time` and `--end-time` are
    sent as `startTime` and `endTime`, and apply only with `--by-thread`.
  - The portal's usage page leaves out rows whose `source` is `Eval`; the CLI lists them, with that
    source. None was seen on the test agent.
  - In a lab run, `usage list` gave 192.76 agent units for the month while `--by-thread` added up
    to about 296: the monthly and daily totals can lag the per-thread rows. `--by-thread` also
    listed threads that had been deleted. The help says both.

## Dropped

- `thread count`: `threadsCountByStatus` counts incident threads only, so it would repeat
  `incident count`.
- `--status` on `thread list`: threads have no status field to filter on.
- `workflow generate`: `/api/v1/workflows` isn't deployed (POST returns 405).
- `memory add` and `memory list`: `POST /api/v1/agentmemory/documents` doesn't exist (405), `GET`
  on that path is the search route, and `knowledge create` already writes to the same index. If a
  direct upload is ever needed, `POST /api/v1/agentmemory/upload` (multipart, field `files`) works.
- `memory delete`: `knowledge delete` covers it.
- `thread create --mode`: the request that creates a thread ignored `agentMode`, at its top and in
  `startMessage`, and a mode set right after the create came too late for the first message.
  `thread update --mode` changes it before the next message instead.
- Browsing the memories the agent saves itself, such as "memory: team-notes.md": the
  agent's API doesn't serve them. Their links, `/api/files/memories/synthesizedKnowledge/<file>`,
  return 400 as written and after any thread's ID; they aren't in `GET /api/v1/agentmemory/files`;
  and the agent workspace's file routes refuse the path as outside the workspace. The message where
  the agent wrote a memory has its content in `fileWriteResult`, which `thread list-messages`
  shows.
- Which subagent answered a message: the subagent's replies had the main agent's author (`Azure SRE
  Agent`, `agent-default`), and no field named the subagent.
- The agent's live steps while `thread send` waits: the portal streams them through the agent's
  SignalR hub, which a CLI request can't follow, and `GET /api/v1/threads/{threadId}/todo-plans`
  returned `{"value": []}` for short runs. `thread wait` shows the reply and the agent's reasoning
  summaries once the run is over, and `thread list-messages` shows the steps so far.
- A CLI command for what an `IncidentInput` item wants: the item names no input; its `reason` was
  null, or the alert rule's name in a lab, and the incident's `userInputRequested` and
  `targetResourceInputRequested` were false. On the test agent, the threads it named waited for an
  approval at the same time, which `thread show`'s `state` and `approval list` show, and `thread
  wait` shows a question the agent asks.

## Still open

1. **Incident platforms other than Azure Monitor, and the rest of the incident routes:** the lab
   runs on Dec 9, with Azure Monitor, answered what this item asked of that platform: when an
   incident's thread appears, its `incidentId` (the alert's GUID in lower case), `byAlertId` for
   an alert merged into an incident, the statuses `incident list --status` and `incident count`
   see, one thread per incident, or per alert with merging off, and the messages a platform's
   thread opens with. Phase 3's test agent checked `response-plan preview` on Azure Monitor: with
   a response plan for every alert, and the agent's identities given Reader and Monitoring
   Contributor on its resource group and Tag Contributor for its user-assigned identity, one tag
   write fired six activity log alerts, which opened six incident threads within two minutes.
   Still to check: another platform's IDs and statuses, and `response-plan preview` on it, whether
   one incident can get several threads, such as one per response plan, and whether a filter can
   match `incidentSource.incidentId`. In a lab run on Dec 10-11, an Azure Monitor alert that
   `response-plan preview` matched to a plan never got an incident thread; `incident create
   --incident-id` with the alert's GUID opened one instead.
2. **Tool approvals waiting for authorization:** none was seen. When the agent's identity lacked
   the permission, the approved tool call waited as an agent command instead. `approve` decides one
   as the portal does (`Authorized`, with the `x-sreagent-obo-scope` header), which a live check
   still needs to confirm.
3. **Thread details marked "to confirm live" above:** whether the reply being written counts toward
   `top`, how a failed run ends, and when `ne` on a nested field fails. In the lab runs, `eq` on
   `incidentDetails/investigationStatus` matched the incident threads, but `ne 'Completed'` returned
   500 while the list also held threads without `incidentDetails`, on Dec 9 and again on Dec 10-11.
   The next disposable agent can check them.
4. **Approval details marked "to confirm live" above:** `psqlExecution` agent commands, an agent
   whose `oboScope` isn't null, whether an agent command can ask for another scope after it ran
   with the caller's permissions, and whether an approved agent command can stay `Pending`. The lab
   runs saw a thread wait on two agent commands at once, and kubectl agent commands, which
   `approval list` and `approve` handled like Azure CLI ones; `oboScope` was always null, and every
   approved agent command left `Pending` within about 10 seconds. An agent command that ends
   `Cancelled` after it was approved is covered offline only. `approval show`'s route for an agent
   command's status was checked with Reader and Administrator only. In the lab runs on Dec 10-11,
   rejecting an agent command switched the thread to review mode, with writes blocked; whether the
   service always does that isn't known.
5. **Which agent commands the agent runs without approval in review mode:** in the live checks and
   the lab runs, every agent command that changed resources waited, and read-only ones ran without
   asking, although in the live run on Dec 11 the agent's read tool refused `az group wait` (see
   `approval`). `az vm run-command invoke` waited even with a read-only script. Whether that's the
   rule isn't known, so the `approval` help says only that the agent can ask before it runs an
   agent command, such as an Azure CLI or kubectl call that changes resources.
6. **What changed after e18550e has run offline only, except what the runs of Dec 14 and Dec 15
   checked:** the live run on Dec 11 used a build of e18550e, and its report is in two PR comments:
   [the run, check by check][run-checks], and [the bug it found][run-bug]. Two live runs on Dec 14
   ran `thread send` and `wait` around an approved agent command with a build of d795cf7, in runs
   1 to 6 of the first and in all of the second, and their records are in two more:
   [the first][send-run], and [the second][send-run-2], in which the earlier turn's agent command
   ended during the turn for the new message (see `thread send`). A live run on Dec 15, with a
   build of 42ac7fed, checked when the thread reads `Idle` against when the answer is listed
   ([record][idle-run]; see `thread wait`). The next live run should check:
   - `thread wait` started while an approved agent command runs for longer than 60 seconds, with
     nothing sent during the run, as in the first record's control, and `thread wait --timeout` on
     a thread that reads `PendingApproval` with nothing waiting, which none of these runs produced;
   - `thread wait` while an approved agent command runs on a thread of more than 100 messages,
     which it reads whole only at its first check that reads `PendingApproval`;
   - an earlier turn's ending written after a message sent during a run, which the CLI would print
     as the reply, with a warning only when the CLI saw that turn's agent command run and it
     finished before the agent started on the message: none came in the 21 threads of the two runs
     on Dec 14, including 9 where the new message asked for an agent command of its own and the
     earlier turn's agent command ended during the new turn. They ran one kind of agent command,
     `az group wait`, and in those 9 the earlier one always ended before the one for the new
     message did, never while the agent wrote its answer after it;
   - `approve --use-my-permissions` for an agent command that runs for longer than the gateway
     waits, which should stop 10 minutes after the decision was sent, and `approve` and `reject`
     with `--approval-id` in upper case;
   - what the last runs couldn't produce: a `/status` that still reads `PendingAuthorization` right
     after an answer of `Running`, a rejection without an answer, a gateway's 502 or 504, or no
     answer, to the request that starts a thread or sends a message, and a thread that reads `Idle`
     or `Waiting` after `Processing` before its reply is listed;
   - `incident show` with an alert's resource ID under a resource inside a group;
   - phase 3's changes since its live checks on Dec 9 and 10. A wheel of the fixes ran
     `response-plan preview --keywords` and `approval show` on a tool approval on Dec 11; the rest
     has run offline only:
     - `approve` following the agent command that an approved tool call starts, and its read of
       a tool approval after an answer that keeps its status;
     - a tool decision's read timeout, long only for `Authorized`; `approve`'s limits for a tool
       call, counted from the decision; and the approval's `id` as its message has it, which
       `approval show` also sends for an agent command;
     - a tool decision that gets no answer, and `reject` taking a tool approval's status from the
       answer;
     - the checks of route names and of `--file`'s folder before anything is sent;
     - the fixes from the macOS lab runs on Dec 10-11: `thread download-file` refusing another
       thread's file after `tmp/ThreadFiles/`, `approve --allow-in-thread` refused for a tool call
       without a pattern, the warnings that list each waiting agent command or tool call on a line
       of its own, the question warning's quoted answer, the reply without a tool approval's card,
       `thread create --no-wait`'s `threadId`, `thread list-needs-attention`'s table for a tool
       approval, the deletes' questions and their errors without a terminal, and
       `thread rename`'s error for a long title;
     - the errors of an `Authorized` decision on a tool call, the same as for an agent command run
       with the caller's permissions (see item 2);
     - `live-report download`'s read of the report's current version by `--agent-name`, for an
       agent whose resource name isn't its endpoint's first label;
     - `approval show` keeping a tool approval's `command` as the service returned it, with the
       call as `call`;
     - the warning that names the pattern `approve --allow-in-thread --yes` allows;
     - the refusal of any value for a route's path that would change the route, which also covers
       `--subagent` in the route `thread create` and `send` check it with;
     - `thread download-file` and `live-report download` saving through a temporary file beside
       `--file`;
     - a tool approval for a connector's operation set to Ask, such as a Teams post or an Outlook
       email: the tool approvals seen in the live checks and lab runs were for Azure CLI writes and
       a container app restart, while the [handoff guide](portal-cli-handoff.md) now gives
       `approval approve` for those chat steps.
7. **Phase 2 details marked "to confirm live" above:** incident IDs longer than 1,000 characters or
   with other characters, and whether an incident's title has a length limit; what PDF and Office
   files' search matches look like, and what `connector show-status`'s `requiredAction` says when
   the user must act; whether `thread cancel` stops an approved agent command that runs, or a
   deep investigation; whether the service matches a message's `agent` ignoring case; and whether a
   scheduled task's name on the agent's API is its resource name however the task was created. In
   the labs, `requiredAction` was null for every connector, and a web page knowledge source's file
   was never indexed: it stayed `isIndexed` false for 47 to more than 70 minutes on Dec 9, and 24 to
   more than 52 minutes on Dec 10-11, with an `errorReason` that names an unsupported format among
   the possible reasons.
   Phase 2's changes in behavior from the lab runs ran on a disposable agent on Dec 9 and 10, apart
   from the incident tables' Status and `approval list`'s Command column, which have run offline
   only. So have the changes since then: `thread cancel` counting an approved agent command that
   runs as the agent working, and checking again a thread that reads `PendingApproval` with nothing
   waiting; `--subagent` sent as the agent spells the name; the error that says `incident create`
   or `scheduled-task run` may have taken effect without a clear answer; the scheduled-task lookup's
   match in the case given and by ID; `thread delete`'s error without a terminal;
   `thread cancel --timeout`; `managed-resource grant` and `revoke` saving the managed resources
   with a PATCH through the generated agent operation, which Azure CLI's poller follows; and what
   phase 1's later changes to the shared code changed under phase 2's CLI commands, such as the
   wording of a 403.
8. **Kusto connectors and `connector test`:** in the phase 2 live check, a Kusto connector made
   with `az sre connector create --data-source` couldn't be tested, because the test route wants
   `extendedProperties.kustoConnectors`. The labs tested no Kusto connector; their service also
   tested Prometheus connectors.
9. **Live reports from connectors, and with Standard User and Author:** `live-report show`,
   `list-versions` and `download` ran as Reader and Administrator, on a static report; the test
   agent wouldn't save one that queries its connectors. Until Standard User and Author are checked,
   their help and a 403 name only Reader and Administrator. The report's portal link wasn't opened.

[run-checks]: https://github.com/charan-kamasani/az-sre-ext/pull/99#issuecomment-7637654163
[run-bug]: https://github.com/charan-kamasani/az-sre-ext/pull/99#issuecomment-7637655043
[api-checks]: https://github.com/charan-kamasani/az-sre-ext/pull/99#issuecomment-7634169702
[send-run]: https://github.com/charan-kamasani/az-sre-ext/pull/99#issuecomment-7713778143
[send-run-2]: https://github.com/charan-kamasani/az-sre-ext/pull/99#issuecomment-7716423135
[idle-run]: https://github.com/charan-kamasani/az-sre-ext/pull/99#issuecomment-7741259533

## How the commands are built

The [provisional API description](../specification/README.md#agent-data-plane-provisional), in
TypeSpec, declares each route. `scripts/generate_sre_extension.py` compiles it to Swagger and
generates the CLI commands from it with aaz-dev, like the ARM ones. Six are written by hand on
generated operations: `thread wait` on the message list, `incident list` and `show` on the thread
list, `approval list` on the attention list and the message list, `approval show` on an agent
command's status, and `approval reject` on the operation `approve` sends. The next-generation Azure
CLI preview's generator reads the TypeSpec itself, so one description can serve both. The
description is replaced by the service's own once one is published. What the generator expresses and
what `azext_sre/data_plane.py` adds:

| Generated from the API description and generator settings | Added in `data_plane.py` |
|---|---|
| CLI command and option names, help, examples, the preview flag, and the questions `thread delete` and `knowledge file delete` ask | `--agent-url`, which skips the ARM lookup, and the https `*.azuresre.ai` check on any endpoint |
| The agent endpoint from ARM and the `https://azuresre.dev` token | A clear error for an agent without an endpoint yet. Per-call options: no redirects, since azure-core keeps the token from a request redirected to another host but some versions send it again when that request is retried; and none of azure-core's status retries, so that `agent_api.py`'s rules decide what's sent again |
| Requests: paths, escaped IDs, query parameters including `--orderby` and its default, and JSON bodies with `--message`, `--subagent`, `--title`, `--description`, `--incident-id` and `--mode` | Readable errors for the five error shapes and the HTML pages, roles on a 403, and the stopped-agent 404, also from `agent_api.py` |
| Checks before sending: GUID thread IDs, `--top` and `--skip` from 0 to 2147483647, no empty message, subagent name, title, description, incident ID or search text, thread titles up to 500 characters, and the modes `--mode` takes | `--title-contains`, and the warning when there are more threads than `--top`, on `thread list` |
| Lists returned as plain arrays, without `--max-items` or `--next-token` | Paging in `list-messages` without the reply still being written, the subagent check, the 422 hint, the question `send` asks before it cancels pending approvals, and `thread wait` with its approval and question hints and a reply with only the agent's answer, without a trigger's prompt, which `create` and `send` run, saying how to keep waiting if it fails. Text the agent wrote shows its characters that aren't printable as escapes |
| Operations only the CLI commands written by hand call: the lookup by alert ID, an agent command's status, the scope for a run with the caller's permissions, the decision on a tool approval, the files in the agent's memory, and a response plan's filter | The incident filter from `--status` and `--title-contains`, and the newest-first order, which `incident list` and `show` send without taking `--orderby`; the warning when there are more incidents than `--top`, as on `thread list`; `incident show`'s pick among several threads and its lookup by alert ID; `approval list` and `show` from the attention list and each thread's messages, with tool approvals; and for `approve` and `reject`, the agent command or tool approval found in its thread, the caller's object ID, the question with its text, its characters that aren't printable shown as escapes, the authorization scope, the decision's body for a tool approval, the agent command the agent starts for an approved tool call, the long wait and the status they print |
| | The state check after `thread cancel`, `thread delete`'s and `knowledge file delete`'s questions, asked as `send` asks its own, the 204 `thread rename` gets for a missing thread, the run state `thread show` adds, the hook `thread hook enable` and `disable` print, the path and the saved bytes of `thread download-file`, `knowledge search --top` and its matches as documents, the indexer in `knowledge show-status`, the files in the agent's memory, read from every page and, for `knowledge list`, sent once, the scheduled task's ID that `run` and `list-runs` look up by `--name`, the error that says `incident create` or `run` may have taken effect when its request gets no clear answer, the connector names refused before sending, as are hook, file and response plan names and report IDs that are empty or only dots, or that hold `/`, `\` or control characters, which would change the route, and any such value for a route's path, such as `--subagent` in the route that checks it, the definition `connector test` sends and the failed test it reports, with the log's characters that aren't printable shown as escapes, the query `response-plan preview` sends, the agent's name in the live reports' routes, and the report's portal link and the saved HTML |

The generator only accepts error responses shaped like `{"error": {"code", "message"}}`, so the
other shapes can't be declared. It also has no hook for options that change which route is called,
and it gives a request body that's an open-ended object, such as the definition `connector test`
sends, the decision on a tool approval or the incident query, no option. It refuses a response
body of bytes (`type: file`), so the file route declares a string, and `thread download-file`
reads the response as a stream and saves its bytes.
The generated client always reads the endpoint from ARM, and AAZ has no public way for a command to
give a client its endpoint, so `--agent-url` is the one part that needs a subclass of the generated
client, registered under its own name. That client checks the endpoint, from `--agent-url` or from
ARM, when it's built, before any request sends a token. Every data-plane command extends
`_AgentDataPlaneCommand`, which points the generated operations at that client, gives them their
per-call options, and builds the client in `pre_operations`. `agent_api.py` holds the
rules for sending a request again, the error parsing and the 403 role messages, which custom.py's
other calls to the agent's API share. Generated string options read their value as AAZ shorthand
syntax, so the help of those that take free text links to Azure CLI's
[guide to shorthand syntax](https://aka.ms/cli-shorthand).
