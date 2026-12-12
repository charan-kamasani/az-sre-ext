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

The agent's own API has no published contract yet. The preview
`az sre thread`, `incident`, `approval` and `live-report` CLI commands, and some
`knowledge`, `automation scheduled-task`, `connector` and `response-plan`
CLI commands, are generated from a provisional description of it, written in
TypeSpec. It's based on the public
[API reference](https://sre.azure.com/docs/reference/api-reference) and
checked against a running agent.

The files are in `app/data-plane/Microsoft.App/`:

- [`SreAgent/main.tsp`](app/data-plane/Microsoft.App/SreAgent/main.tsp) is
  the description, and the file to edit. Its `//` comments say where its
  facts come from.
- [`SreAgent/client.tsp`](app/data-plane/Microsoft.App/SreAgent/client.tsp)
  holds renames that only generated client code needs. Point a client
  generator at it.
- `SreAgent/tspconfig.yaml` tells the compiler which Swagger to write.
- `preview/2026-11-20-preview/threads.json` is that Swagger, compiled from
  `main.tsp`. aaz-dev reads it. Don't edit it.

To regenerate the commands, install the pinned TypeSpec compiler with
`npm ci`, then run `scripts/generate_sre_extension.py`. It compiles
`main.tsp` before it generates anything.
[CONTRIBUTING.md](../CONTRIBUTING.md#regenerating-the-generated-code) has
the full command and the tool versions, and explains
[how to add a route](../CONTRIBUTING.md#adding-an-agent-data-plane-command).
To compile without generating, run
`python scripts/compile_data_plane_spec.py`. It also deletes a Swagger file
`main.tsp` no longer emits. With `--check`, it only reports whether the
committed Swagger is stale. CI runs it that way.

Why TypeSpec: aaz-dev, which generates this extension, reads the Swagger
compiled from it. The next-generation Azure CLI preview's generator,
[Azure/azclips](https://github.com/Azure/azclips), reads only TypeSpec. So
one description can serve both.

Deliberate choices:

- The server is the agent's endpoint, which the commands read from the
  agent's ARM resource. The token scope is `https://azuresre.dev/.default`.
- The API's lists in `{"value": [...]}` have no next link, so the emitter
  wouldn't mark them as pageable. Each of those list operations sets
  `x-ms-pageable` itself, with `nextLinkName: null`, so the CLI commands
  print a plain array. The scheduled-task routes return bare arrays, so they
  don't need it. The files in the agent's memory come a page at a time,
  with a `continuationToken` to send for the next one, which
  `x-ms-pageable` can't express, since it follows a next link.
  `data_plane.py` follows the token for `az sre knowledge list` and
  `knowledge file list`.
- Thread list: `orderby` and `top` are optional, with no default, as in
  the service. The service returns threads oldest first by default. So the
  generator gives `az sre thread list` its defaults: `--orderby` is
  `modifiedTimestamp desc`, and `--top` is 25.
- Message list: no `orderby` is declared. The service returns messages oldest
  first, which is the order the CLI wants.
- Service models, such as `Thread`, `Message` and `AttentionItem`, spread
  `Record<unknown>`, so fields the service adds to them are kept. The list
  wrappers, `ThreadList`, `AttentionItemList` and `MessageList`, and the
  error body, `ErrorResponse` and `ErrorDetail`, don't, so a field the
  service adds at their top level isn't kept.
- A file the agent made comes as its bytes, which aaz-dev can't declare
  (`type: file`), so the file route declares a string, and `data_plane.py`
  reads the response as a stream. Its path parameter keeps its slashes.
- Every operation declares one error shape,
  `{"error": {"code", "message"}}`, because it's the only one aaz-dev
  accepts. The service returns other shapes too.
  `src/sre/azext_sre/agent_api.py` reads them all.
- `client.tsp` renames `Thread` to `AgentThread`, because `Thread` clashes
  with `System.Threading.Thread` in C#. Names on the wire don't change. The
  rename isn't scoped to C#, because the next-generation generator
  [ignores renames scoped to `"csharp"`](https://github.com/Azure/azclips/blob/4f94e6167d7b8c935649c145860ec6e6efe0ddc8/toolkit/DocDumpster/Emitter-IR-check.md#L53-L55).
  The compile script fails if a change to `main.tsp` breaks `client.tsp`.
- The `@info` version, `2026-11-20-preview`, is a local label, not an
  `api-version` the service reads. It names the Swagger's folder.
  `DATA_PLANE_VERSION` in the generator must match it. The generator stops
  if it doesn't.
- Notes for maintainers are `//` comments. `/** */` comments become the
  Swagger's descriptions and the commands' help.

When the service publishes its own contract, replace this description with
it. Keep the command names in the generator's `DATA_PLANE_*` tables, so the
commands don't change.
