# Azure SRE Agent CLI plan

Status: Control-plane prerequisites (agent lifecycle, identity, RBAC,
connectors, networking, runbook-extension mechanics) are built, unit-tested,
and live-verified. Priority 1 — making threads/incidents actually usable from
a terminal — has started: the data plane is part of `az sre` (see
[docs/shape-design.md](docs/shape-design.md#decision-3-one-cli-az-sre-for-both-planes)),
the 28 planned commands are in
[docs/data-plane-commands.md](docs/data-plane-commands.md), and the 23
preview commands of phases 1 and 2 are built: phase 1's 13, `az sre thread`,
`incident` and `approval`, eight generated and five written by hand on
generated operations, and phase 2's ten, all generated. All 23 are
live-verified, `thread list-needs-attention` while it was
`thread list --needs-attention`.

## Scope: control plane vs. data plane

Per guidance from Paul (2026-10-21): this is **not** a port of the Azure
portal into a CLI. The portal is a reference, not the spec — some things the
CLI needs aren't in the portal (networking, identity), and some things the
portal has, this CLI deliberately does not replicate ("live mode", full
visual runbook authoring). The job to be done: **make threads and incidents
actually usable from a terminal** — creating an empty resource is not the
hard part, creating a useful agent is.

### Control plane (`az sre` — ARM-authenticated, what this CLI builds)

| Feature | Status | Blocker | Next step |
|---|---|---|---|
| Agent CRUD (create/show/list/update/delete/start/stop/wait) | Done | None | Live-verified end-to-end against a real resource. All `agent create`/`agent update` Properties/Identity args (`--action-configuration`, `--knowledge-graph-configuration`, `--log-configuration`, `--incident-management-configuration`, `--tags`, `--upgrade-channel`, `--mi-system-assigned`/`--mi-user-assigned`) live-verified this pass against real resources (disposable App Insights + user-assigned identity); `--agent-identity` not independently tested (needs a real tenant AAD sponsor group ID, out of scope). Found and fixed a real create-time bug (service requires a managed identity; CLI now defaults to `--mi-system-assigned` with a warning instead of failing with a raw ARM error) and a Swagger/service `--action-configuration` mode enum mismatch (`ReadOnly` is rejected live; the CLI now rejects it client-side with a clear error), and documented a `--log-configuration` + `identity assign`/`remove` GET-merge-PUT interaction bug (write-only `connectionString` lost on merge), since fixed by sending a PATCH of only the identity block. See docs/operations.md. |
| `endpoint show` (was `connection show`) / `usage list` | Done | None | Live-verified. Found and fixed a real bug this pass: `dataPlaneAudience` rendered as `{"isDefault": true}` instead of the URL string when left at its default (a `knack.validators.DefaultStr` subclass leaking through az's output formatter); fixed with an explicit `str(...)` coercion. Renamed from `connection show` to `endpoint show` per live naming feedback (too visually similar to `connector`). See docs/operations.md. |
| Identity (`--system-assigned`/`--user-assigned`) | Done | None | Live-verified against a real managed identity. |
| RBAC (`access grant --role admin\|user\|author\|reader`) | Done | None | Live-verified; a real role-name-mapping bug (wrong role names, not matching Azure's actual built-ins) was found and fixed this session, now locked in with a regression test. |
| Connectors (Kusto/Mcp/Icm/KustoClient/Dgrep/Knowledge* CRUD) | 9 of 11 `--data-connector-type` values live-verified; friendly product names (Azure Data Explorer, Custom MCP, Microsoft IcM, Microsoft DGrep) now accepted as aliases, confirmed against sreagent-runtime's own portal i18n strings. `Outlook`/`Teams` no longer accepted (2026-11-10): the service now creates them as Connector Gateway managed connectors that need a portal sign-in, so the CLI points them, Gmail and the portal's other managed connectors to the portal | `Dgrep` rejected by a real server-side check in this tenant ("MDS endpoint is not approved"), not a CLI/shape defect. `Outlook` create fails with "Managed connector 'Outlook' requires connectionParameterValueSet" (the earlier `InternalServerError` was probably the same failure), and `Teams` creates a signed-out connector with no tools | Re-verify `Dgrep` once a tenant known to support it is available. See docs/operations.md for the full per-type table; a real `KnowledgeWebPage` bug (CLI was sending `--data-source` + `extended-properties` together, causing a 500) was found and fixed this pass. Per Paul's shape-review feedback (point 3/4): confirmed by reading sreagent-runtime source that the agent genuinely integrates with the real Connector Namespace/Connector Gateway platform, but none of its 30+ `*CG` managed connectors (Jira/Slack/SharePoint/etc.) are reachable through this ARM control plane today — a real platform boundary, documented in docs/operations.md, not something to paper over by adding more `--data-connector-type` values that would fail server-side. |
| Networking (`network update`, vnet/sandbox) | Done | None | Hand-written (not generated — no public Swagger exists for the real deployed api-version `2026-11-01-preview` yet) GET-merge-PUT that preserves unrelated properties. Unit-tested and live-verified end-to-end against a real agent (`sre-network-verify`; see docs/networking.md). |
| Runbook extensions — mechanism (routing/auth/base64 envelope) | Done | None | Real ARM-proxy routes confirmed (`.../agents/{name}/{extensionType}[/{name}]`), 15 extension types total. Full CRUD built and unit-tested; the 400/500s hit while probing proved it genuinely reaches the data-plane cluster, not a dead route. |
| Runbook extensions — 12 of 15 types (`tools`, `skills`, `commonPrompts`, `hooks`, `pluginMarketplaces`, `pluginInstallations`, `repositories`) | Done | None | Live-verified end-to-end (PUT + GET round-trip against a real agent), each promoted to its own dedicated top-level noun (`tool`, `skill`, `instructions`, `hook`, `plugin marketplace`/`plugin install`, `repo connect`). |
| Runbook extensions — `incidentFilters`/`incidentHandlers`/`githubAuths`/`azureDevOpsAuths` | Shape-confirmed, live-create blocked | Sandbox lacks real IcM team-identity resolution / real auth credentials, not a shape defect | Re-verify once a tenant with real credentials/IcM team identity is available. |
| Runbook extensions — `subagents`/`scheduledTasks` | Done | None | Each has its own noun (`subagent`, `automation scheduled-task`). Scheduled tasks were live-verified end to end against `mytestagent`, and sub-agent create/show/list/delete through ARM on 2026-11-05. An earlier version of this row closed both as permanently out of scope; those live tests disproved it. On tenants that ARM refuses, `subagent` commands use the agent's `/api/v2/extendedAgent/agents` route. |
| `--data-connector-type` enum validation | Done | None | Implemented via `_DataConnectorTypeArgMixin`, mirroring the `--model-provider` fix exactly: case-insensitive validation/normalization of `kusto`/`mcp` and the other types, `CLIError` on invalid input, unit-tested (`test_custom.py`). This row was stale — the fix had already landed. |
| Stale generic `Reader` role assignment cleanup | Done | None | Checked live against `mytestagent`'s scope and the `ckamasani-publishtest` resource group: no generic ARM `Reader` assignment remains, only the correct `SRE Agent Standard User` assignment. Nothing to clean up. |
| Repo + CI/CD infrastructure | Done | None | Code lives in `charan-kamasani/az-sre-ext` (private). Minimal GitHub Actions CI (install deps → run unit tests → build wheel) runs green on every push. 188+ unit tests, offline/mocked. |

### Data plane (the agent's own API — preview commands in `az sre`)

| Feature | Status | Blocker | Next step |
|---|---|---|---|
| Threads & Incidents chat UI (Priority 1 — the actual job) | In progress: phase 1 is built. `az sre thread list`, `list-needs-attention`, `show`, `create`, `send`, `list-messages` and `wait`, `az sre incident list`, `show` and `count`, and `az sre approval list`, `approve` and `reject` (preview) come from a provisional API description: eight are generated, and five are written by hand on generated operations. All thirteen are live-verified, `list-needs-attention` as `thread list --needs-attention`, and the incident commands on incident threads made through the agent's API. Phase 2's `thread cancel`, `rename` and `delete`, `thread send --subagent`, `incident create`, `knowledge search` and `show-status`, `automation scheduled-task run` and `list-runs`, and `connector test` and `show-status` are generated the same way and live-verified | The service publishes no API description yet; incident routes need an agent with an incident platform for their success paths, and tool approvals couldn't be triggered | Build phase 3 from [docs/data-plane-commands.md](docs/data-plane-commands.md). The access model per role is the built-in SRE Agent roles, measured per route there. |
| Connector consent flow (first-time auth) | Investigated, closed as not CLI-fixable | The control plane has no public ARM action to initiate/complete OAuth consent (confirmed: no `getLoginLinks`-style operation exists anywhere in the SRE Agent control-plane source) | CLI now detects `consentStatus=PendingConsent` and surfaces a direct Azure Portal deep link via `connector show`/`list`/`create`/`update`. No further CLI work possible until the service adds a public consent-initiation action. |
| Per-extension-type payload schema (field-level shapes for all 15 types) | 15 of 15 confirmed (`subagents` from live round trips on 2026-11-05); 13 of 15 live-verified end-to-end (PUT+GET round trip) against a real agent | None | None. |
| Repo (code context for investigations) | Confirmed data-plane only, not something this CLI builds | N/A — architectural, not a gap | Confirmed via spec: `PUT /api/v2/repos/{repoName}` lives entirely on the agent's own data-plane endpoint. |
| Context categories observed in the portal (Code/Logs/Deployments/Incidents/Azure resources/Knowledge files/S360) | Observed only, intentionally not built | N/A — exactly the kind of portal-parity surface Paul's guidance says to skip | Informational only — confirmed our RBAC roles are mapped correctly (reaching the real data-plane UI). No CLI work planned. |

## Implementation progress

- Third PR review, in phase 2's commands (2026-12-04): the phase 2
  commands follow the review's changes to the thread commands. With these
  ten the extension has 107 commands, and README's command table lists
  them. The help of `thread rename --title`, `knowledge search --text`
  and `incident create --title` and `--description` points to
  [docs/text-values.md](docs/text-values.md), and the help of
  `thread send --subagent` says what happens with an unknown name, as
  `thread create`'s does. The role sentences of the `knowledge`,
  `automation scheduled-task` and `connector` commands are built in
  `roles.py` beside the others, instead of in the generator, and
  `thread cancel`'s 60 seconds have one copy, in `data_plane_text.py`,
  which the generator reads for its help. The help of the `knowledge`,
  `automation`, `automation scheduled-task` and `connector` groups has
  one copy there too: their classes in `custom.py` take it, and the
  generator gives it to the groups it generates. `_call` now gives the
  options left out their defaults, which changes nothing for the commands
  these run. Checked offline only, against a fake agent API; no new live
  run.
- Third PR review, in phase 1's commands (2026-12-04): the incident and
  approval commands follow the review's changes to the thread commands.
  The plan still counts 28 commands, 13 of them in phase 1, and with
  these six the extension has 97.
  `approval list` extends the registered `thread list-needs-attention`, so
  it reads what's waiting on you as that command does. Their help ends
  with the role sentences from `roles.py`, which gains the Administrator
  one, and `--title-contains` points to
  [docs/text-values.md](docs/text-values.md). The approval wait has one
  copy, in `data_plane_text.py`, which the generator reads for `approve`'s
  help, instead of a copy a comment kept in step. When checking on a
  command fails after a decision, the error keeps its type, response and
  Azure CLI's advice, as the reply wait's does. `_call` now gives the
  options left out their defaults, which changes nothing for the commands
  these run. Checked offline only, against a fake agent API; no new live
  run.
- Phase 2 live recheck (2026-12-03): after the rebase onto the PR #98
  review changes, a disposable agent ran only what had changed since the
  phase 2 live check. `incident create` without `--incident-id` kept the
  title as sent, and `incident list` listed the incident; with one, the
  title became `#<id>: <title>` and `incident show --incident-id` found it,
  for IDs with spaces, with a single quote and of 1,000 characters too.
  `thread wait` on a scheduled task's run replied with only the agent's
  answer, and `list-messages` listed the task's prompt first. `thread send`
  and `create` with an unknown `--subagent` failed after one lookup and
  sent nothing. `thread cancel` on a missing thread read the 404 as not
  found, and `incident create --agent-url` made no ARM request. 38 checks,
  none unexpected; the agent and its group were deleted afterwards.
- Second PR review, in phase 1's commands (2026-12-03): `approval approve`
  and `reject` read the agent command's status through the generated status
  command, unregistered, run with `_call`, as `thread create` runs the
  subagent lookup, instead of borrowing its request class. A 404 on the
  decision or on that status check still names the agent command and its
  thread. The guard test from the review fails if one of the incident or
  approval commands loses `_AgentDataPlaneCommand`. Checked offline only,
  against a fake agent API; no new live run.
- Phase 1 live recheck (2026-12-03): after the rebase onto the PR #98
  review changes, a disposable agent ran only what had changed since the
  phase 1 live check, at 3069e4f. For a command waiting for authorization,
  `approve --yes` alone failed without asking and named
  `--use-my-permissions`, with no terminal and no `--yes` it failed naming
  both flags, and `--yes --use-my-permissions` ran it with the approver's
  permissions. `approve` exited 1 for a command that ended `Failed`, both
  with the agent's identity and with the approver's permissions; `Cancelled`
  after approving couldn't be produced, since cancelling the thread's run or
  sending it a message didn't stop a command already running, so it's
  covered offline only. With the agent's identity, a command that failed for
  another reason also went `PendingAuthorization`. `incident list --top 2`
  of three incidents warned with `--skip 2`, and that page listed the third.
  A 404 was readable, `--agent-url` made no ARM request, and as Reader
  `approve` got the 403 that names only Administrator. One read-only
  command ran without asking for approval, so the `approval` help now says
  the agent can ask before it runs a command, such as one that changes
  resources.
- Incident paging (2026-12-03): `incident list` is now paged as `thread list`
  is (see Paging at scale, below): it asks for one incident more than
  `--top`, and when that one comes back, leaves it out and warns that there
  are more incidents, naming the `--skip` value that lists the next ones.
  The two commands share the code, `_PagedList` in `data_plane.py`.
  Checked offline only, against a fake agent API: the warning and its
  `--skip` value, and none when the incidents end at exactly `--top`, at
  the cap, or for `--top 0`.
- Approval decisions (2026-12-03): a command waiting for authorization runs
  with the approver's own permissions, so `--yes` alone no longer approves
  it: `approve` fails and names `--use-my-permissions`, which approves it
  together with `--yes`. Without `--yes`, `approve` still asks, with the
  scope. `approve` now exits with an error when the approved
  command ends without completing, such as `Failed` or `Cancelled`, and
  exits 0 with a warning when the command waits for authorization again.
  Its question shows an agent command's characters that aren't printable
  as escapes, so a carriage return or an escape sequence can't make the
  terminal show another command. `incident show` keeps showing the most
  recently active of an incident's threads, and its option stays
  `--incident-id`. Checked offline against a fake agent API; no new live
  run.
- Scheduled task's prompt left out of the reply (2026-12-02): a scheduled
  task's run starts its thread with the task's prompt, which the service
  writes as the agent's message, so `thread wait` returned the prompt as
  part of the reply in the phase 2 live check. `thread wait` now treats it
  like a user's message: the reply is the agent's answer to it, and
  `thread list-messages` still lists it. Checked offline against a fake
  agent API returning the message shape that live check captured; no new
  live run.
- `incident create --incident-id` (2026-12-03): gives the new incident an
  ID, sent as `incidentId`, which `incident show --incident-id` finds it by;
  the service then starts the title with `#<id>: `. Phase 1's live check
  showed both, through the route itself, and the service took a second
  incident with an ID another one had as its own thread. The incident's
  opening message, which the service writes as the agent's, stays in
  `thread wait`'s reply: it has no markers, and whether an incident
  platform's threads open the same way is to confirm live.
- `incident create` (2026-12-02): opens an incident thread for the agent to
  investigate, with `--title` and `--description`, through
  `POST /api/v1/threads/incidents`. It's generated like the other phase 2
  commands, which completes phase 2. The route and its body were checked
  live by creating incident threads with it directly, on 2026-11-30 and in
  phase 1's live check; the command itself hasn't run against an agent.
- Phase 2 data-plane commands (2026-12-02): `thread cancel`, `rename` and
  `delete`, `thread send --subagent`, `knowledge search` and `show-status`,
  `automation scheduled-task run` and `list-runs`, and `connector test` and
  `show-status`, all preview and generated from the provisional TypeSpec.
  Every data-plane command is now marked preview by the generator, so the
  new commands in the `knowledge`, `automation` and `connector` groups are
  preview while those groups aren't. Live on a disposable agent: deleting a
  thread also deleted the scheduled task bound to it, so `thread delete`'s
  prompt says so; a task created through Azure Resource Manager has the same
  name in the agent's API, which `run` and `list-runs` look it up by; search
  matches are pieces of about 4,000 characters, and only a small text file's
  is a whole JSON document.
- Rest of phase 1 (2026-12-02): `az sre incident list`, `show` and `count`,
  and `az sre approval list`, `approve` and `reject`, all preview.
  `incident count` and `approval approve` are generated; the other four are
  written by hand on generated operations. `incident show` shows the most
  recently active thread when an incident has several, with a warning that
  names the others, and looks a GUID up as an Azure Monitor alert ID when no
  thread has it as its incident ID. `approve` names the command and asks
  first, `--yes` skips the question, and it then waits up to 10 minutes for
  the command to run and prints its status. A command the agent's identity
  lacks permissions for waits for authorization, and approving it again
  asks with the scope and runs it once with the caller's permissions. A 403
  for a command only one role can run now names that role. Live on a
  disposable agent: incident threads made through the agent's API with an
  incident ID for `incident list`, `show` and `count` and their filters,
  where `threadsCountByStatus` applied the filter before counting; an
  approved tag command that ran with the agent's identity; a rejected one
  that never ran; a command the agent's identity couldn't run that waited
  for authorization, then ran with the approver's permissions; and Reader,
  who could list approvals and read incidents but got the 403 naming
  Administrator from `approve` and `reject`. With Azure Monitor as the
  platform and the agent's identities limited to its resource group, fired
  activity log alerts didn't become incidents in 28 minutes, so the lookup
  by alert ID and the platform's statuses are still to confirm live.
- Third PR review (2026-12-04): the review's 15 suggestions.
  `--needs-attention` is gone from `thread list`, since it listed items
  that aren't threads and ignored the other options: the generated
  `thread list-needs-attention` is registered as its own preview command.
  The plan now counts 28 commands, 13 of them in phase 1, and the
  extension has 91.
  `thread list`'s `top` has no default in `main.tsp`; the generator gives
  `--top` its 25, as it gives `--orderby` its order. Text and values that
  the generator and `data_plane.py` share have one copy each, in
  `azext_sre/data_plane_text.py` and `roles.py`, which the generator loads
  by path. [docs/text-values.md](docs/text-values.md) explains once which
  free-text values Azure CLI reads as shorthand syntax, and how to pass
  them as written; the data-plane options' help points there, and the ARM
  commands' free-text options get the same pointer later. The client of
  the agent's API checks the endpoint itself, from `--agent-url` or from
  ARM, so it's safe however it's built, and the host check refuses a host
  with anything but letters, digits, hyphens and dots. `response-plan
  show` and `list` share the thread commands' `--agent-url` check, so a
  configured default group no longer breaks them. One helper changes an
  error's message in place, keeping its type, response and Azure CLI's
  advice. `thread wait`'s defaults live only in its options, since `_call`
  now gives a command the defaults the command line would. `thread send
  --yes` shows as a flag in the reference. The compile script reads the
  supported Node.js versions from `package.json`, and deletes a Swagger
  file the TypeSpec no longer emits. Checked offline only, against a fake
  agent API. `thread list-needs-attention` sends the request
  `thread list --needs-attention` sent in the live runs, but hasn't run
  live as its own command.
- Second PR review (2026-12-03): six suggestions from the review's second
  round. A test builds the command table the extension's loader gives az
  and fails if a command whose operations call the agent's API isn't an
  `_AgentDataPlaneCommand`, so a new route can't be exposed without the
  endpoint check, the refused redirects and the shared retry rules.
  `thread list --needs-attention` runs the generated list-needs-attention
  command, unregistered, through `_call`, as `thread create` runs the
  subagent lookup, instead of borrowing its request class.
  `_AgentApiClient._build_base_url` raises the missing-endpoint error itself
  when the agent's ARM resource has no `agentEndpoint`, which now also
  covers a null or empty one, instead of recognizing AAZ's error by its
  type. A comment in `_data_plane_request` says why its error is changed in
  place. The data-plane section of `specification/README.md` is rewritten
  for people who edit the description. Checked offline only, against a
  fake agent API; no new live run.
- `list-messages --top` while the agent writes (2026-12-03): the service
  puts a reply still being written first on every page, and whether it
  counts toward `top` is to confirm live. If it does, `--top N` listed one
  message fewer than N, and `--top 1` listed none. With `--top`, the CLI now
  asks for one message more than it still needs, up to 100, and trims the
  list, so it lists N either way; `--top 0` still asks for none. Checked
  offline only, against a fake agent API with that reply counted toward
  `top` and not: `--top` 1, 4 and 10, fewer left than `--top` after
  `--skip`, `--top 0`, and `--top 250` across pages of a 2,500-message
  thread.
- Paging at scale (2026-12-03): the API returns no `nextLink` or total, so
  `thread list` asks for one thread more than `--top`, at most 2147483647.
  If that thread comes back, it's left out, and a warning says there are
  more threads and names the `--skip` value that lists the next ones
  (`--skip` plus `--top`), or suggests a larger `--top`. `--top 0` and
  `--needs-attention` are unchanged. `--top` and `--skip` stay the paging
  options, which Event Hubs' and Service Bus's list commands also expose.
  The commands don't emulate `--max-items` and `--next-token`, which AAZ
  adds to list commands whose API returns a next-page link. Checked
  offline only, against a fake agent API: the warning, none when the
  threads end at exactly `--top`, the cap; 2,500 threads listed a thousand
  at a time by following the warnings; `list-messages` returning 2,500
  messages once each and in order while a reply being written heads every
  page, whether or not it counts toward `top`; and `thread wait` on a
  2,500-message thread, which reads the whole thread once to find the last
  user message, since the API gives no total and messages come oldest
  first, and after that reads only from there.
- Review changes (2026-12-03): the PR #98 review's six suggestions.
  `orderby` on the thread list is optional in `main.tsp`, as the service
  takes it; `thread list --orderby` defaults to `modifiedTimestamp desc`,
  set in the generator, and the messages list sends no `orderby`, since
  messages come oldest first without it. The generator no longer patches
  aaz-dev's private `_CommandGenerator`, and `data_plane.py` no longer
  patches the generated client's class methods or AAZ's private argument
  action. `--agent-url`, the one part AAZ has no hook for, is a subclass of
  the generated client registered under its own name.
  `_AgentDataPlaneCommand` points the generated operations at it with
  per-call options (no redirects, none of azure-core's status retries, a
  hook that refuses a web page) and checks the endpoint in
  `pre_operations`, before a token is sent. `azext_sre/agent_api.py` holds
  one set of rules for every call to the agent's API, shared with
  custom.py's `_data_plane_request`: a GET, PUT or DELETE is sent again
  after a 429, 502, 503 or 504, a POST only when the service sends
  `Retry-After`, and a 500 never; it also parses the five error shapes and
  words the errors, including the roles a 403 needs. For the extension's
  other calls to the agent's API, this adds retries of a 429 and of a POST
  the service asks to have sent again, honors `Retry-After`, and makes
  their errors readable, keeping each error's type, response and exit code.
  `--message`, `--filter` and `--title-contains` read a value that starts
  with `'`, or is exactly `null` or `??`, as AAZ shorthand syntax, like
  other string options; their help says to wrap such a value in single
  quotes and write each single quote in it as `'/`. The role tables are in
  `azext_sre/roles.py`, which imports nothing, so the generator reads them
  too. Text the agent wrote shows its characters that aren't printable as
  escapes in `thread send`'s question and `thread wait`'s hints and errors.
  Checked offline against a fake agent API, and on a disposable agent in
  swedencentral: the six commands; `--orderby`, newest first by default
  where the API alone lists the oldest first, `createdTimestamp` ascending
  and descending, and a field it can't sort on answered with the 500 page
  and named in the error; messages listed in the same order as with
  `orderby=timeStamp`; values passed the documented way stored as written,
  while an unwrapped `'yes' please` failed before any request; the approval
  question and hints; the stopped-agent 404 from a thread command and from
  `response-plan list --agent-url`; and `--agent-url` with no ARM request.
  The agent and its resource group were deleted.
- Reasoning left out of the reply (2026-12-02): `thread create`, `send` and
  `wait` leave the agent's reasoning summaries, which the service marks with
  `messageType` `Reasoning`, out of `reply`; a live run had shown them at its
  start. `thread list-messages` still returns them, and the checks for
  pending approvals and questions still read them. Checked offline against a
  fake agent API returning the message shape that live run captured; no new
  live run.
- Review fixes (2026-12-02): when `thread create` or `send` can't wait for
  the reply, because the wait fails or is interrupted, the error says the
  thread was started or the message sent, with the thread's ID and the
  `thread wait` command that keeps waiting, since running the command again
  would send the message again. An agent without an endpoint yet gets the
  ARM commands' error, a web page in place of data gets a clear error
  instead of a traceback, `--subagent ""` is refused before anything is
  sent, and the target checks raise one error type. Hints that need the
  agent's ARM resource point `--agent-url` users to the agent's owner.
  `thread list-messages` ends paging on a page's full length, in case the
  service counts the reply being written toward `top`. `thread wait` still
  fails when the service reports `Failed`, which the API reference lists,
  and its help now says so. Details known only from outside the live checks
  are marked to confirm live in the plan. The compile script refuses a
  Node.js version a locked package doesn't support, CI runs its tests where
  the TypeSpec compiler is installed, and the generator fails if
  `DATA_PLANE_VERSION` doesn't match the `@info` version in `main.tsp`. The
  commands' help takes its roles from `data_plane.py`, so the help and the
  403s name the same ones. These were checked offline against a fake agent
  API; no new live run.
- Client-generator customizations (2026-12-01): `client.tsp`, next to
  `main.tsp` in `specification/app/data-plane/Microsoft.App/SreAgent`,
  imports it and renames the model `Thread` to `AgentThread` in generated
  client code only, so the next-generation Azure CLI preview's generated C#
  no longer clashes with `System.Threading.Thread`; a trial `ace compile` of
  `client.tsp` builds. The rename is unscoped because that generator ignores
  `"csharp"`-scoped renames. The Swagger is still compiled from `main.tsp`
  alone, so the names on the wire and the generated commands don't change.
  `scripts/compile_data_plane_spec.py` also compiles `client.tsp`, emitting
  nothing, and fails if it doesn't compile.
- Data-plane description in TypeSpec (2026-12-01): the agent's API is now
  described in TypeSpec,
  `specification/app/data-plane/Microsoft.App/SreAgent/main.tsp`, which
  both generators can use: aaz-dev, which generates this extension, reads
  the Swagger compiled from it, and the next-generation Azure CLI preview's
  generator (Azure/azclips `ace compile`) reads only TypeSpec.
  `scripts/compile_data_plane_spec.py` compiles it with the pinned
  `@azure-tools/typespec-autorest` emitter (exact versions in `package.json`
  and `package-lock.json`, installed with `npm ci`) into the Swagger the
  generator reads. The generator runs it first, and CI rejects a Swagger that
  doesn't match the TypeSpec. The generated commands are byte-identical to
  those generated from the hand-written Swagger. A trial `ace compile`
  accepted the description and generated a model per schema and a processor
  per operation. Its C# builds once the model `Thread`, which clashes with
  `System.Threading.Thread`, is renamed, but its requests add
  `api-version=unknown` and leave out the fixed sort orders, so it isn't
  usable as generated yet.
- Agent data plane in `az sre` (2026-11-30): the data plane is part of this
  extension (one CLI for both planes, decided 2026-11-19; see
  [docs/shape-design.md](docs/shape-design.md#decision-3-one-cli-az-sre-for-both-planes)),
  replacing the 2026-11-06 scope decision below. The 27 planned commands,
  with their options, routes, roles and phases, are in
  [docs/data-plane-commands.md](docs/data-plane-commands.md); their routes,
  paging, error bodies and roles were checked against a test agent first.
  Five of the six phase-1 `thread` commands are generated by
  `scripts/generate_sre_extension.py` from a provisional API description
  (`specification/app/data-plane`), in a second aaz-dev workspace whose
  client reads the agent endpoint from ARM; `thread wait` is written by hand
  on the generated message list. The generator produces the names,
  help, preview flag, requests, the fixed sort order, and client-side checks
  of GUIDs, paging values and empty messages. `azext_sre/data_plane.py` adds
  `--agent-url`, the https `*.azuresre.ai` endpoint check, no redirects
  (azure-core keeps the token from a request redirected to another host,
  but some versions send it again when that request is retried), no
  retries of a 500 or a POST (azure-core's
  defaults retry both, so a bad filter took seconds longer and a failed
  create could be sent twice), readable errors for the API's five error
  shapes, its HTML 500 page and 403s, `--title-contains`,
  `--needs-attention` (now `thread list-needs-attention`), message paging,
  the subagent check, `thread wait`, which `create` and `send` run unless
  `--no-wait`, and, until the review changes of 2026-12-03, free-text
  options (`--message`, `--filter`, `--title-contains`) that took their
  value as typed rather than as AAZ shorthand syntax. Since then they read
  it as shorthand, like other Azure CLI options; see
  [docs/text-values.md](docs/text-values.md). `thread wait` checks every
  second, and counts a run as over only once the agent has started on the
  last message or answered it, so it never returns the state from before
  the message. `thread send` asks before it cancels approvals the agent is
  waiting for (`--yes` skips the question).
  Offline tests run the real CLI against a fake agent API. Every command and
  option passed against a disposable agent in swedencentral, including
  review-mode approvals, a stopped agent, and 403s as Reader and with no
  role; the agent and its resource group were then deleted. A second
  disposable agent confirmed the later fixes: free text sent as typed (since
  replaced, as above), a bad
  filter failing in about 4 seconds instead of 9, the reply still being
  written left out of `list-messages`, `--subagent` reaching only the first
  message, and the hint that says how to answer when the agent asks a
  question (state `Waiting`); it was deleted too. A third confirmed
  `create`, `send`, and `send --no-wait` followed at once by `wait`, each
  returning the new reply, and `send` to a thread waiting for an approval:
  without `--yes` it asked, and sent nothing when refused or without a
  terminal; when confirmed, or with `--yes`, the pending command was
  cancelled and the agent answered the new message. It was deleted too.
  A later review of all 27 commands refined the plan with points that are
  still to confirm live: whether nested filter fields such as
  `incidentDetails/investigationStatus` match, whether one incident can have
  several threads, whether deleting a thread also deletes scheduled tasks
  bound to it, and whether hook `disable` also turns off always-on hooks.
  What no live check has reached yet (incident platforms, tool approvals,
  newer connector features) is marked to confirm live too. A fourth
  disposable agent confirmed
  the filter points: nested fields are accepted, `--title-contains` ignored
  case and matched a `'`, and an `or` in `--filter` stayed inside its
  parentheses. It was deleted too.
- Scope decision (2026-11-06): `az sre` is control-plane only. The data-plane
  `thread` and `incident` groups were removed; the last version is preserved at
  git tag `data-plane-thread-incident`. `response-plan` stays ARM-first and
  replays on the data plane only to surface the real error. Threads & Incidents
  (Priority 1) would need a separate data-plane extension. Replaced on
  2026-11-19 (see the entry above).
- Incident response API correction (2026-11-06): the `response-plan` group
  (replaced the unreleased `incident-filter`/`incident-handler` commands) uses the agent's
  data-plane endpoints with audience `https://azuresre.dev`. Direct
  create/read-back on the test agent succeeded where ARM extension calls
  returned generic validation errors; the earlier IcM-identity explanation
  was unproven. Filter writes use a name/type/properties envelope; handlers
  use flat JSON with an ID matching the URL. Existing-name protection is
  preserved through `--overwrite`. Runtime source confirms plural
  `handlingAgents` is IcM-only; Azure Monitor needs singular `handlingAgent`.
  Offline regressions and rebuilt-wheel read-only calls pass; disposable-agent
  CLI write qualification passed on a disposable agent (subagent, filter,
  handler create/show/list/duplicate-guard/overwrite/delete; agent then
  deleted). `incident-filter enable`/`disable` (PATCH of `isEnabled` only)
  also passed live on a second disposable agent: other fields preserved,
  missing filter reported as not found. Duplicate-handler error now names the
  ID. Portal-vs-CLI table for tutorial Step 4 added to `docs\quickstart.md`.
  Preview of matching incidents is not implemented. Earlier scope/status rows above
  predate this correction. Real incident ingestion/investigation is not yet
  qualified by these configuration checks.
- The command surface is generated from the `Microsoft.App/agents` Swagger
  using `aaz-dev` (`scripts/generate_sre_extension.py`), directly under the
  final `az sre ...` names; `custom.py` subclasses generated commands only
  to add behavior and help the generator cannot produce.
- `API_VERSION = "2026-01-01"` is pinned to match the already-generated
  `aaz/latest` recipes. The officially published docs reference
  `2025-05-01-preview` — an unresolved discrepancy, flagged for
  reconciliation before GA, but every command in this extension must use the
  *same* version the generated code already uses or property names could
  silently mismatch between hand-written and generated calls.
- Networking (VNet injection, sandbox egress) is only supported by the real
  deployed api-version `2026-11-01-preview` (confirmed live via
  `az provider show --namespace Microsoft.App`) — not present in
  `2026-01-01`, and the `2026-07-01` public-spec version that does have the
  fields is **not actually deployed to production** (ARM rejects it
  directly). There is no public Swagger for `2026-11-01-preview` yet, so this
  shape was read directly from the internal control-plane source and is
  hand-maintained; re-verify against that source if the service's shape ever
  changes.
- Real built-in RBAC role names were confirmed live via
  `az role definition list --query "[?contains(roleName, 'SRE Agent')]"`:
  `SRE Agent Reader`, `SRE Agent Administrator`, `SRE Agent Standard User`,
  `SRE Agent Author`. An earlier draft wrongly used `"SRE Agent User"` and
  the generic ARM `Reader` role — the latter only grants ARM-level
  visibility, not data-plane agent access; the data-plane UI explicitly
  rejects Owner/Contributor/plain-Reader and requires one of the
  SRE-Agent-specific roles. Confirmed fixed by successfully reaching the
  agent's data-plane UI after the change.
- Runbook/agent extensions (`subagents`, `tools`, `skills`, `scheduledTasks`,
  `incidentFilters`, `commonPrompts`, `hooks`, `incidentHandlers`,
  `httpTriggers`, `repositories`, `pluginMarketplaces`,
  `pluginInstallations`, `githubAuths`, `azureDevOpsAuths`,
  `globalSettings`) are real, ARM-authenticated proxy endpoints
  (`.../agents/{agentName}/{extensionType}[/{name}]`) that the control plane
  forwards to the agent's data-plane cluster — but they are not modeled as
  standard ARM resource types, so no public Swagger covers them and
  `aaz-dev` could never generate commands for them. Confirmed directly from
  the internal control-plane repository's `AgentExtensionsApiController.cs`
  (route + the authoritative regex of valid `extensionType` values) and
  `AgentExtensionsApiService.cs`'s `GetExtensionTypes()` (the canonical
  type list, reproduced in `custom.py`'s `EXTENSION_TYPES`).
- `subagents` and `scheduledTasks` are deliberately gated server-side: they
  require an "approve" data-action claim supplied via an `x-allowed-actions`
  header that only the Portal's own session provides; generic ARM/CLI PUTs
  never receive it, so these two types will always fail regardless of
  payload shape. (`hooks` was originally believed to be gated the same way,
  but was later live-verified end-to-end via a real ARM PUT+GET round trip
  and promoted to its own dedicated `sre hook create/show/list/delete` noun —
  that earlier finding did not hold for `hooks` specifically.) Confirmed in
  the control-plane repo's own unit test comments, and independently
  confirmed for `subagents` by the official Microsoft Learn doc
  (`learn.microsoft.com/azure/sre-agent/create-subagent`), which documents
  subagent creation as a Portal/Agent-Canvas-only flow with a YAML edit tab
  matching the reverse-engineered schema below, and no public REST/CLI path.
- The extension `properties.value` payload format for subagent-style
  extensions is base64-encoded **YAML** (Kubernetes-CRD-style
  `api_version`/`kind`/`metadata`/`spec`), not JSON — found in the
  data-plane runtime source
  (`Agent.Web/Models/ExtendedAgents/AgentDeploymentModel.cs`,
  `YamlResourceRouter.cs`, `Agent.Framework/YamlAgentDescriptor.cs`). A
  correctly-shaped YAML subagent payload still returned a `500` live, which
  is expected and consistent with the gating finding above — the payload
  shape was never the problem for this extension type.
- 188+ offline, credential-free unit tests cover every hand-written command in
  `custom.py`: argument-validation/routing-logic tests for hand-written logic
  (constructed by pre-seeding a bare `AAZCommand` instance's `.ctx`/`.cli_ctx`
  and patching the base `AAZCommand._handler` to a no-op so the subclass's
  own `_handler` body runs against a controlled context), plus real
  `cli.invoke()` argument-enforcement tests that prove invalid/missing CLI
  arguments are rejected by argparse before any handler runs.
- A minimal GitHub Actions CI workflow (checkout → install deps → run unit
  tests → build wheel → upload artifact) runs on every push/PR against
  `charan-kamasani/az-sre-ext` (private, personal GitHub account). GitHub
  Actions is disabled by enterprise policy on the parallel EMU-account copy
  (`ckamasani_microsoft/az-sre-ext`), kept for a future migration into a
  shared org once the team is ready. A full production-grade release
  pipeline (swagger validation, codegen-drift check, SBOM, signed releases)
  is parked, unused, in `.github/workflows-future/release.yml` until signed
  releases are actually needed.

## Decisions

- Build a private Azure CLI extension first, following the standard
  AAZ-generation-plus-hand-written-overlay pattern.
- Use `az sre` as the top-level command (the generator renames the Swagger's
  default `app` group to `sre` in the aaz-dev workspace).
- Keep the noun hierarchy flat (`agent`, `connector`, `tool`, `skill`, etc.
  as independent top-level groups) rather than nesting everything under
  `agent`, and give each of the 15 runbook-extension types its own dedicated
  noun instead of one generic `extension --type` escape hatch. See
  [docs/shape-design.md](docs/shape-design.md) for the alternatives
  considered and why (Paul's shape-feedback points #1/#13).
- Do **not** aim for full portal parity ("live mode", full visual runbook
  authoring) — build discrete, scriptable jobs instead, per Paul's explicit
  guidance.
- Treat the portal as a reference for what's possible, not as the
  specification for what this CLI must build.
- Never duplicate generated request/response logic in `custom.py` — reuse it
  via `super()` wherever a generated recipe already exists; only add
  hand-written logic where no Swagger/generated command could ever cover it
  (networking, runbook extensions) or where real-world validation needs
  tightening beyond what the generated bare-string argument allows
  (`--model-provider`).
- Formally treat `subagents`/`scheduledTasks` runbook authoring as out of CLI
  scope rather than an open blocker to keep chasing — it's a deliberate
  Microsoft platform boundary (confirmed via official docs), not a missing
  schema or a coding gap. (`hooks` was re-tested and does NOT share this
  boundary — it shipped as a fully supported, live-verified, dedicated noun.)
- Keep the public-facing code repo free of internal reverse-engineered notes
  (file paths, class names, and schemas sourced from the internal
  control-plane and data-plane runtime repositories) — those stay in local,
  unpublished session notes only.
- Start the GitHub repo without an org (personal account) to unblock working
  CI immediately (GitHub Actions is disabled by policy on the EMU account);
  migrate to a shared org (`devdiv-microsoft`/`coreai-microsoft`) once the
  team is ready to collaborate on it.
- Add the agent's data plane to `az sre` as preview groups instead of a
  separate CLI, and generate its commands with aaz-dev from a provisional API
  description until the service publishes one. See
  [docs/shape-design.md](docs/shape-design.md#decision-3-one-cli-az-sre-for-both-planes).

## Open decisions needed from Paul

1. ~~**Read-write vs. read-only access model per role**, specifically for
   threads/incidents~~ — resolved by the service: the built-in SRE Agent
   roles decide what each caller can do, and each data-plane command's help
   and 403 error name the roles that can run it (measured per route in
   [docs/data-plane-commands.md](docs/data-plane-commands.md#roles)).
2. ~~Connector consent flow design~~ — investigated and closed without
   needing Paul's input: the control plane has no public ARM action to
   initiate/complete OAuth consent at all, so there is no CLI-side design
   choice to make. The CLI now surfaces a portal deep-link when it detects
   `PendingConsent`.
3. Confirm formally dropping `subagents`/`scheduledTasks` runbook authoring
   from CLI scope (recommended above) rather than carrying it as an open
   item. (`hooks` is no longer part of this question — it shipped.)

## Product evidence

The command surface and every architectural decision above is grounded in:

- Live `az rest`/`az provider show`/`az role definition list` calls against
  real Azure resources (agent CRUD, identity, RBAC, networking, connectors).
- The internal `AAPT-SREAgent-ControlPlane` ADO repository — authoritative
  source for the `2026-11-01-preview` networking shape, the runbook
  extension routing/auth mechanism, and the `subagents`/`hooks`/
  `scheduledTasks` gating root cause (read with repo access, not from any
  public spec).
- The internal `sreagent-runtime` data-plane repository — authoritative
  source for the base64-YAML extension payload schema.
- The official Microsoft Learn SRE Agent documentation
  (`learn.microsoft.com/azure/sre-agent/`), which independently corroborated
  the subagent gating finding and documents the product's organization
  around agent lifecycle, connectors, runbook/subagents, RBAC, and
  networking.
