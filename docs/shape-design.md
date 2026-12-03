# CLI shape design: alternatives and decisions

This document records the structural ("shape") decisions behind the `az sre`
command surface -- not what each command does, but how the whole noun/verb
hierarchy is organized, what alternatives were considered, and why we picked
what we picked. Written in response to Paul's shape-review feedback (points
#1 and #13): decide and document the shape as priority zero, and show
alternatives/tradeoffs rather than just the final answer.

See [docs/cli-reference.md](cli-reference.md) for the generated, exhaustive
listing of the resulting shape (27 groups, 106 CLI commands).

## Decision 1: Is `agent` a useful top-level group for everything?

**Question Paul raised:** should every agent-scoped resource (connectors,
tools, skills, hooks, etc.) live *under* `agent` -- e.g.
`az sre agent connector create` -- or stand on their own as flat, top-level
nouns -- e.g. `az sre connector create`?

### Alternative A: Nest everything under `agent`

```
az sre agent create
az sre agent connector create
az sre agent tool create
az sre agent skill create
az sre agent identity assign
az sre agent access grant
```

**Pros:**
- Mirrors the underlying ARM resource hierarchy exactly (every one of these
  is a sub-resource, or an extension, of a single `Microsoft.App/agents`
  resource) -- arguably the most "honest" shape.
- One mental anchor: "everything starts with `az sre agent ...`."
- Matches how a few other `az` extensions nest tightly-coupled children under
  their parent resource (e.g. `az webapp config ...`).

**Cons:**
- Every command line gets longer and more repetitive (`agent` appears in
  100% of commands, carrying zero information once the user already knows
  this is the SRE Agent CLI).
- Tab-completion and `--help` under `az sre agent` would have to list 10+
  unrelated subgroups (`connector`, `tool`, `skill`, `hook`, `identity`,
  `access`, `knowledge`, `managed-resource`, `network`, `repo`, `plugin`,
  `usage`, `endpoint`, `automation`...) in one flat list -- the opposite of the
  discoverability Paul asked for; it just moves the flat list one level
  deeper instead of removing it.
- Inconsistent with how the Azure CLI generally treats child/extension
  resources of a parent ARM resource when there are many unrelated ones
  (most `az` extensions with >5 child resource types promote them to
  top-level nouns once the list gets large -- e.g. `az keyvault key`,
  `az keyvault secret`, `az keyvault certificate` are top-level under
  `keyvault`, not `keyvault vault key`).
- `agent` already has its own real verbs that are NOT about child resources
  (`create`, `delete`, `start`, `stop`, `list-models`, `wait`) -- mixing
  "manage the agent resource itself" and "manage everything attached to an
  agent" under the same noun conflates two different concerns.

### Alternative B (chosen): Flat top-level nouns, `agent` scoped to core lifecycle only

```
az sre agent create / delete / list / show / start / stop / update / wait / list-models
az sre connector create / delete / list / show / update / list-secret
az sre tool create / delete / list / show
az sre skill create / delete / list / show
az sre identity assign / remove / show
az sre access grant / revoke
...
```

Every command still requires `--agent-name`/`-n` + `--resource-group` to say
*which* agent a connector/tool/skill/etc. belongs to -- so the ARM parent-child
relationship is still fully expressed in the arguments, just not in the noun
path.

**Pros:**
- Matches the majority convention in large `az` extensions once a resource
  has more than a handful of distinct child/extension types (same pattern as
  `az keyvault key/secret/certificate`, `az sql server/db/firewall-rule`).
- Each top-level noun's own `--help` is short and scoped to just that
  resource's own verbs -- much better cold-start discoverability (directly
  verified in this session's live grading exercise: a brand-new user found
  `az sre connector --help` / `az sre tool --help` self-explanatory without
  needing to first discover they live under `agent`).
- Keeps `agent`'s own command group small and focused on actual agent
  lifecycle (9 commands), instead of ballooning to 15 subgroups covering
  unrelated concerns.
- `az sre <noun> --help` at the top level (`az sre --help`) gives one flat
  list of ~15 nouns with one-line summaries each -- a single scan tells you
  everything the CLI can touch, which is what `docs/cli-reference.md`'s
  top-level table now shows.

**Cons:**
- Loses the one-to-one mapping to the ARM resource hierarchy at a glance --
  someone reading just the command name can't immediately tell "this is a
  sub-resource of agent" vs "this is a free-standing top-level resource."
  Mitigated by: every subcommand's required `--agent-name`/`-n` argument
  makes the relationship explicit at the argument level, and every group's
  one-line `--help` summary says "...for an SRE Agent" explicitly (see the
  group table in cli-reference.md, e.g. `connector`: "Connect an SRE Agent to
  an external data source...").
- Slightly more top-level nouns to scan in `az sre --help` (15, vs. ~5 if
  only truly independent resources were top-level) -- judged an acceptable
  tradeoff against the discoverability win above.

**Decision: Alternative B.** Implemented as-is in `custom.py` today (verified
by direct inspection 2026-10-29): 15 top-level `@register_command_group("sre
...")` groups, with `agent` itself registering only the 9 core-lifecycle
commands (`create/delete/list/show/start/stop/update/wait/list-models`) and
nothing else. This was a working assumption adopted early, but had never been
written down with the alternative explicitly compared -- this document closes
that gap.

## Decision 2: How to group the 15 runbook-extension types

**Question:** the underlying service models 15 different "runbook extension"
types (`tools`, `skills`, `commonPrompts`, `hooks`, `pluginMarketplaces`,
`pluginInstallations`, `repositories`, `incidentFilters`, `incidentHandlers`,
`githubAuths`, `azureDevOpsAuths`, `scheduledTasks`, `subagents`, plus two
more) through one generic underlying REST shape
(`.../agents/{name}/{extensionType}[/{name}]`, base64-encoded YAML payload).
Should the CLI expose one generic noun (`az sre extension create
--type tool ...`) or a dedicated noun per type?

### Alternative A: One generic `extension` noun

```
az sre extension create --type tool --name mytool --value <json>
az sre extension create --type skill --name myskill --value <json>
az sre extension create --type hook --name myhook --value <json>
```

**Pros:**
- Minimal code: one set of CRUD commands handles all 15 types via a
  `--type` flag.
- New extension types the service adds later need zero new CLI code.

**Cons:**
- Every type has its own required/optional fields inside `--value`'s JSON
  blob (e.g. a hook needs a trigger event; a scheduled-task needs a cron
  expression) -- a generic noun pushes all of that type-specific validation
  and help text onto the user, with `--help` unable to say anything more
  specific than "JSON document, shape depends on --type."
  This was live-confirmed to be a real discoverability problem during this
  session's cold-start grading exercise.
- `--type` values are raw internal names (`commonPrompts`, not
  "instructions"), so users would need to already know the internal data
  model to use the CLI at all -- directly conflicts with Paul's feedback
  point #4 (use understandable names, not raw internal ones).

### Alternative B (chosen): Dedicated top-level noun per type, with type-specific help/args

```
az sre tool create --agent-name ... --name mytool --value <json>
az sre skill create --agent-name ... --name myskill --file-path SKILL.md
az sre hook create --agent-name ... --name myhook --event <event> --value <json>
az sre instructions create --agent-name ... --value <json>   # was commonPrompts
az sre plugin marketplace create ...
az sre plugin install create ...
az sre repo connect --agent-name ... --repo-url <url>
```

**Pros:**
- Each noun gets its own focused `--help`, its own examples, and (where it
  helps) convenience args that hide the raw JSON shape entirely (e.g.
  `skill create --file-path SKILL.md`, `repo connect --repo-url` auto-detects
  the provider, `tool create`'s `--value` has type-specific guidance).
- Names are user-facing and understandable (`instructions` instead of
  `commonPrompts`, `repo connect` instead of `extension create --type
  repositories`) -- directly addresses Paul's naming feedback (#4).
- Matches the structure Paul specifically asked for in feedback point #7:
  "separate instructions / skills / tools / subagents / automations" as
  distinct concepts, not one generic bucket.

**Cons:**
- More code: most of the 15 types each have their own dedicated
  create/show/list/delete command set, including `subagents` and
  `scheduledTasks` (an earlier draft left those two out of CLI scope; live
  tests showed both work).
- A brand-new extension type added by the service later needs new CLI code
  before it's usable (no auto-coverage via a generic noun). Accepted as the
  right tradeoff: discoverability for the ~15 types that exist today
  outweighs zero-code support for hypothetical future types that don't yet.

**Decision: Alternative B.** Implemented today: the generic `extension` noun
was removed entirely (confirmed in `docs/cli-reference.md`'s "Important
caveats" section: *"there is no generic `extension` escape hatch anymore"*).

## Resolved sub-question

`workflow` grouped `scheduled-task`/`http-trigger`/`incident-filter` as
subcommands, but the service/portal calls this concept "automation," not
"workflow" (see Paul's feedback point #8, tracked separately in
`paul_shape_feedback` id=8). Confirmed directly by the SRE Agent product
team (Sanchit/Dalibor, 2026-10-30 Teams thread): the portal's top-level
"Automation" tab is exactly this (Scheduled tasks + HTTP triggers); its
separate "Workflows" heading is unrelated and currently only holds Agent
Canvas. Renamed the CLI group `workflow` -> `automation` to match.
`incident-filter`'s placement under `automation` was kept as-is pending
further portal-parity confirmation (it doesn't appear under the portal's
Automation section in the screenshots shared).

**Update (2026-10-30):** a later, fuller portal screenshot tour confirmed
incident filters actually live under the portal's **Incidents** nav item,
tab "Triggers & response plans" -- a separate top-level section from
Automation (which only ever shows Scheduled tasks + HTTP triggers).
Promoted `incident-filter` out of `automation` to its own flat top-level
noun, `az sre incident-filter`, consistent with Decision 1's flat-noun
principle. This also leaves room for a future `az sre incident` noun to
cover the portal's separate read-only "Incidents" list without conflating
the two concepts.

## Decision 3: One CLI, `az sre`, for both planes

The agent exposes two different surfaces:

- **Control plane**: ARM resource lifecycle (`Microsoft.App/agents` and its
  extension sub-resources) -- idempotent PUT/GET/DELETE against
  `management.azure.com`.
- **Data plane**: the running agent's own API, at the endpoint
  `az sre endpoint show` prints -- chat threads, incidents, approvals,
  memory and run history. It's stateful and often long-running, takes a
  token for its own audience (`https://azuresre.dev`), and is authorized by
  the built-in SRE Agent roles rather than ARM roles.

**First decision (2026-10-31), since replaced:** two separate deliverables,
`az sre` for the control plane and a separate data-plane CLI (Rust or .NET
candidates), because the shapes, sign-in and lifecycle differ.

**Decision (2026-11-19): add the data plane to `az sre`.** The data-plane
commands are new groups and commands in this extension: `thread`,
`incident` and `approval`, plus additions to `knowledge`,
`automation scheduled-task`, `connector` and `response-plan` (see
[data-plane-commands.md](data-plane-commands.md)). They're marked preview,
are developed on the `feature/dataplane` branch and ship once merged to
master, and say in their help that they need an SRE Agent role and a running
agent.

### Alternative A: a separate, natively compiled CLI

**Pros:**
- Starts faster than Azure CLI, especially with its own sign-in or a
  managed identity.
- Room for an interactive chat mode and streaming.

**Cons:**
- Its own packaging, sign-in, update story and release pipeline.
- On a developer machine it would still get tokens through `az`, which
  gives back much of the startup gain.

### Alternative B: a second Azure CLI extension

No gain over adding groups to this one. An extension can't declare a
dependency on another, so it would copy the sign-in and agent-API code, and
it would need its own release. Groups in this extension can be marked
preview on their own (`register_command_group` takes `is_preview`).

### Alternative C (chosen): new groups in `az sre`

**Pros:**
- Azure CLI already ships data-plane groups next to control-plane ones
  (`az keyvault secret`, `az storage blob`, `az appconfig kv`), and Azure CLI
  extensions add chat-like commands (`az communication chat`,
  `az webpubsub client`).
- `az sre` already calls the agent's API (response-plan instructions,
  `automation http-trigger invoke`, `--agent-url` on `response-plan show`
  and `list`).
- Reuses Azure CLI's sign-in and token cache, the agent endpoint lookup,
  `--agent-url`, the test harnesses and the release pipeline, with no new
  dependencies.

**Cons:**
- Every command pays Azure CLI's startup cost, about 1.3 to 1.6 seconds on
  Windows and less on Linux.
- No interactive chat mode yet: commands poll for the agent's reply instead
  of streaming it.

If Azure CLI and Python turn out to be too slow for large agents and long
lists, revisit a separate natively compiled CLI.

### Generated from an API description

The data-plane commands are generated with the same aaz-dev pipeline as the
ARM commands, from a provisional API description under
[`specification/app/data-plane`](../specification/README.md#agent-data-plane-provisional)
that will be replaced by the service's own once it's published. The
description is TypeSpec, compiled to the Swagger aaz-dev reads. TypeSpec is
also the only input of the next-generation Azure CLI preview's generator
([Azure/azclips](https://github.com/Azure/azclips)), so the same description
can serve both CLIs.
`azext_sre/data_plane.py` adds what the description can't express, such as
`--agent-url`, the `thread wait` command, waiting for the agent's reply and
readable errors (see
[data-plane-commands.md](data-plane-commands.md#how-the-commands-are-built)).
Neither plane uses a generated SDK: the AAZ commands call the APIs
directly, so there's no SDK version to lag behind the service and no SDK
dependency to ship.
