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

`app/data-plane/Microsoft.App/preview/2026-11-20-preview/threads.json` is
**not** an upstream copy: no published data-plane contract exists yet. It
describes the agent's own API (the endpoint in the agent's
`properties.agentEndpoint`) for the generated `az sre thread` commands:

- Routes and bodies come from the
  [API reference](https://learn.microsoft.com/azure/sre-agent/api-reference)
  and the [Azure MCP Server](https://github.com/microsoft/mcp)'s SRE Agent
  tools (`tools/Azure.Mcp.Tools.SreAgent`).
- Paging, ordering, fields, status codes and error bodies were checked
  against a running agent. Lists have no `nextLink`, so they're declared with
  `"x-ms-pageable": {"nextLinkName": null}`, and the fixed sort orders are
  required one-value enums, which the generator sends as constants.
- Threads, messages, attention items and subagents are open objects
  (`"additionalProperties": true`), so fields the service adds are kept.
- The `default` error responses use the `{"error": {"code", "message"}}`
  shape, the only one aaz-dev accepts. The service also returns problem
  details, `{"error": "..."}`, `{"message": "..."}`, bare strings and an HTML
  page for invalid OData; `src/sre/azext_sre/data_plane.py` handles those.

The version folder is a local snapshot label, not a wire `api-version`.
[CONTRIBUTING.md](../CONTRIBUTING.md#adding-an-agent-data-plane-command)
explains how to add a route. Replace this file with the service's contract
once one is available, and keep the commands' names in the generator's
`DATA_PLANE_*` tables so they don't change.
