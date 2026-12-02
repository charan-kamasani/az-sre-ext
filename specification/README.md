# Pinned API specification

These files are the input of `scripts/generate_sre_extension.py`. They are
verbatim copies from
[Azure/azure-rest-api-specs](https://github.com/Azure/azure-rest-api-specs)
at commit `2e17a47a7977184391c9ea8fd0f1e8f51d2cb563`, keeping the upstream
directory layout so relative `$ref`s resolve:

- `app/resource-manager/Microsoft.App/SreAgent/readme.md`
- `app/resource-manager/Microsoft.App/SreAgent/stable/2026-01-01/sreagent.json`
  and its `examples/`
- `common-types/resource-management/v6/types.json` and `managedidentity.json`
  (the only external references of `sreagent.json`)

To move to a newer API version, copy the new files from upstream, update the
commit above and the tag/api-version constants in the generator, then
regenerate (see [CONTRIBUTING.md](../CONTRIBUTING.md#regenerating-the-generated-code)).

## Agent data plane (provisional)

The agent's own API (the endpoint in the agent's `properties.agentEndpoint`),
which the preview `az sre thread`, `incident` and `approval` commands use, has
no published contract yet. It's described in TypeSpec, in
[`app/data-plane/Microsoft.App/SreAgent/main.tsp`](app/data-plane/Microsoft.App/SreAgent/main.tsp).
That's the file to edit. `scripts/compile_data_plane_spec.py` compiles it,
with the `@azure-tools/typespec-autorest` emitter that `tspconfig.yaml` next to
it names, into
`app/data-plane/Microsoft.App/preview/2026-11-20-preview/threads.json`, the
Swagger 2.0 file `scripts/generate_sre_extension.py` reads. Never edit that
file by hand: the generator compiles the TypeSpec before it runs, and CI fails
when the committed Swagger doesn't match the TypeSpec.

Why TypeSpec: one description serves both generators. The classic Azure CLI's
generator, aaz-dev, which generates this extension, reads the Swagger compiled
from it (its web editor also reads TypeSpec directly). The next-generation
Azure CLI preview's generator ([Azure/azclips](https://github.com/Azure/azclips),
`ace compile`) reads only TypeSpec. The ARM API's TypeSpec serves both the same
way upstream.

[`client.tsp`](app/data-plane/Microsoft.App/SreAgent/client.tsp), next to
`main.tsp`, imports it and holds customizations that only client generators
read, so point a client generator at `client.tsp`. The Swagger is never
compiled from it. It renames the model `Thread` to `AgentThread` in generated
client code only, because `Thread` clashes with `System.Threading.Thread` in
C#; the names on the wire don't change. The rename is deliberately unscoped:
the next-generation Azure CLI preview's generator
[ignores renames scoped to `"csharp"`](https://github.com/Azure/azclips/blob/4f94e6167d7b8c935649c145860ec6e6efe0ddc8/toolkit/DocDumpster/Emitter-IR-check.md#L53-L55).
`scripts/compile_data_plane_spec.py` also compiles `client.tsp`, emitting
nothing, and fails if it doesn't compile, so a change to `main.tsp` can't
leave it broken.

A trial with Azure/azclips at commit `24195dab570d906d48bf68aebb869d9251d3a047`
built its toolkit with `toolkit/build.ps1`, then ran
`node toolkit/packages/cli/dist/src/cli.js compile <folder>` with
`ACE_ALLOW_STANDALONE_SPEC=1`, where the folder holds an `aceconfig.yaml`
whose `tsp-location` is a copy of `app/data-plane/Microsoft.App/SreAgent` and
whose entrypoint is `client.tsp` with `api-version: 2026-11-20-preview`. It
generated a model per schema and a processor per operation, and `dotnet build`
of the generated project, in the clone's `src/Extensions` folder, succeeded.
Its requests still add `api-version=unknown` and leave out the fixed sort
orders, so the generated commands aren't usable yet.

What the description says:

- Routes and bodies come from the
  [API reference](https://sre.azure.com/docs/reference/api-reference) (an
  older copy is on
  [Learn](https://learn.microsoft.com/azure/sre-agent/api-reference)) and the
  [Azure MCP Server](https://github.com/microsoft/mcp)'s SRE Agent
  tools (`tools/Azure.Mcp.Tools.SreAgent`). Paging, ordering, fields, status
  codes and error bodies were checked against a running agent.
- The server is `{agentEndpoint}`, the agent's endpoint, and the token scope
  is `https://azuresre.dev/.default`. The generated commands read the
  endpoint from the agent's ARM resource.
- Lists wrapped in `{"value": [...]}` have no `nextLink`. They're `@list`
  operations with `@pageItems`, `@pageSize` and `@offset`, and they also
  carry `@extension("x-ms-pageable", #{ nextLinkName: null })`: the emitter
  writes `x-ms-pageable` only for lists with a next link, and without it the
  command wouldn't print a plain array. The scheduled-task routes return bare
  arrays, which are plain array responses.
- `orderby` on the thread list is optional, as the service takes it; without
  it threads come oldest first, so the generator gives `--orderby` a default
  of `modifiedTimestamp desc`. The message list declares no `orderby`:
  messages come oldest first without it.
- Response models spread `Record<unknown>`, so fields the service adds are
  kept.
- Every operation can return `ErrorResponse`, the
  `{"error": {"code", "message"}}` shape, the only one aaz-dev accepts. The
  service also returns problem details, `{"error": "..."}`,
  `{"message": "..."}`, bare strings and an HTML page for invalid OData;
  `src/sre/azext_sre/data_plane.py` handles those.
- The `@info` version, `2026-11-20-preview`, names the Swagger's version
  folder. It's a local snapshot label, not a wire `api-version`.
  `DATA_PLANE_VERSION` in `scripts/generate_sre_extension.py` must match it,
  and the generator fails if it doesn't, or if a folder of another version is
  left behind.
- Notes for maintainers, such as where a fact comes from, are `//` comments,
  so they stay out of the Swagger and the generated help.

The TypeSpec compiler and emitter are pinned to exact versions in the
repository root's `package.json`, and `package-lock.json` holds the SHA-512
of every package. Install them with `npm ci`, with Node.js 22.18 or a later
22 release, or 24.11 or later: the versions every locked package supports,
which `engines` in `package.json` records and the compile script checks. The
lockfile records no registry URLs (`.npmrc` sets
`omit-lockfile-registry-resolved`), so `npm ci` installs from the registry npm
is configured to use, `registry.npmjs.org` by default, and checks every
package against its hash.

[CONTRIBUTING.md](../CONTRIBUTING.md#adding-an-agent-data-plane-command)
explains how to add a route. Replace this TypeSpec with the service's contract
once one is available, and keep the commands' names in the generator's
`DATA_PLANE_*` tables so they don't change.
