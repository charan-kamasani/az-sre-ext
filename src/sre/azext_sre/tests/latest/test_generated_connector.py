"""Data-plane `sre connector` CLI commands, run through the real Azure CLI with a fake network."""

import json
import unittest

from azext_sre import data_plane

from .test_generated_thread import ENDPOINT, NOT_FOUND, AgentApiTestCase


CONNECTORS = "/api/v2/extendedAgent/connectors"
# An MCP connector's definition as the agent's API returned it in a live check. The endpoint reads null, yet the
# connection test used the saved one.
MCP_CONNECTOR = {"name": "my-mcp", "type": "AgentConnector", "tags": None, "properties": {
    "dataConnectorType": "Mcp", "extendedProperties": {"transport": None, "endpoint": None}, "identity": "",
    "keyVaultUri": None, "endpoint": None, "source": "Agent"}}
# A knowledge source's definition, shaped like the MCP connector's.
KNOWLEDGE_SOURCE = {"name": "runbook.md", "type": "AgentConnector", "tags": None, "properties": {
    "dataConnectorType": "KnowledgeFile", "extendedProperties": None, "identity": "", "keyVaultUri": None,
    "endpoint": None, "source": "Agent"}}
# The log of one attempt in a failed MCP connection test, shortened from a live check's. The log repeats it for the
# second attempt.
_MCP_ATTEMPT = """\
2026-11-30 16:48:42,856 mcp_broker.upstream INFO Initializing target 'remote' (transport=http, startup=eager, \
endpoint=https://example.com/mcp)
2026-11-30 16:48:42,965 httpx INFO HTTP Request: POST https://example.com/mcp "HTTP/1.1 405 Method Not Allowed"
2026-11-30 16:48:42,966 mcp_broker.upstream ERROR Failed to initialize target 'remote' (transport=http, \
endpoint=https://example.com/mcp)
  + Exception Group Traceback (most recent call last):
  |   File "mcp_broker/upstream.py", line 203, in initialize
  |   File "anyio/_backends/_asyncio.py", line 871, in __aexit__
  | ExceptionGroup: unhandled errors in a TaskGroup (1 sub-exception)
  +-+---------------- 1 ----------------
    | Traceback (most recent call last):
    |   File "httpx/_models.py", line 829, in raise_for_status
    | httpx.HTTPStatusError: Client error '405 Method Not Allowed' for url 'https://example.com/mcp'
    | For more information check: https://developer.mozilla.org/en-US/docs/Web/HTTP/Status/405
    +------------------------------------
"""
MCP_LOG = ("2026-11-30 16:48:42,856 mcp_broker.server INFO Initializing eager upstream targets...\n" + _MCP_ATTEMPT
           + "2026-11-30 16:48:42,966 mcp_broker.server INFO Starting MCP broker stdio server...\n" + _MCP_ATTEMPT)


class ConnectorCommandTests(AgentApiTestCase):

    def _run(self, *arguments, **kwargs):
        return super()._run(*arguments, group="connector", **kwargs)

    def test_test_sends_the_connectors_own_definition(self):
        result = {"connectorName": "my-mcp", "success": True, "tools": [{"name": "my-mcp_search"}], "totalCount": 1,
                  "errorMessage": None, "responseTimeMs": 812, "clusterResults": None}
        self._route("GET", f"{CONNECTORS}/my-mcp", (200, MCP_CONNECTOR))
        self._route("POST", f"{CONNECTORS}/my-mcp/testconnection", (200, result))
        self.assertEqual(self._invoke("test", "-n", "my-mcp"), result)
        self.assertEqual(json.loads(self.requests[-1].body), MCP_CONNECTOR)
        self.assertEqual(self._arm_lookups(), 1)

    def test_a_failed_test_fails_with_the_errors_from_the_agents_log(self):
        self._route("GET", f"{CONNECTORS}/my-mcp", (200, MCP_CONNECTOR))
        for log, summary in (
                (MCP_LOG, "Failed to initialize target 'remote' (transport=http, endpoint=https://example.com/mcp); "
                          "httpx.HTTPStatusError: Client error '405 Method Not Allowed' for url "
                          "'https://example.com/mcp'"),
                # A log without error lines, as a Kusto connector's test gave in a live check, is shown as it is.
                ("KustoClient test connection requires extendedProperties.kustoConnectors with Kusto cluster URIs.",
                 "KustoClient test connection requires extendedProperties.kustoConnectors with Kusto cluster URIs")):
            with self.subTest(summary=summary):
                self._route("POST", f"{CONNECTORS}/my-mcp/testconnection", (200, {
                    "connectorName": "my-mcp", "success": False, "tools": [], "totalCount": 0, "errorMessage": log}))
                with self.assertLogs(data_plane.logger.name, "DEBUG") as logs:
                    code, output, errors = self._run("test", "-n", "my-mcp")
                self.assertEqual(code, 1)
                self.assertEqual(output, "")
                self.assertIn(f"The agent's test of connector 'my-mcp' failed: {summary}. Run the CLI command with "
                              "--debug", errors)
                # --debug shows the whole log.
                self.assertIn(log, "\n".join(logs.output))

        # The log can hold text from the connector's own server, so characters that aren't printable are shown
        # escaped, in the error and with --debug.
        log = "2026-11-30 16:48:42,966 mcp_broker.upstream ERROR Upstream said: \x1b[8mhidden\x1b[0m\n"
        self._route("POST", f"{CONNECTORS}/my-mcp/testconnection", (200, {
            "connectorName": "my-mcp", "success": False, "tools": [], "totalCount": 0, "errorMessage": log}))
        with self.assertLogs(data_plane.logger.name, "DEBUG") as logs:
            code, _, errors = self._run("test", "-n", "my-mcp")
        self.assertEqual(code, 1)
        self.assertIn("Upstream said: \\x1b[8mhidden\\x1b[0m. Run the CLI command with --debug", errors)
        self.assertIn("Upstream said: \\x1b[8mhidden\\x1b[0m", "\n".join(logs.output))
        self.assertNotIn("\x1b", errors + "\n".join(logs.output))

        self._route("POST", f"{CONNECTORS}/my-mcp/testconnection", (200, {
            "connectorName": "my-mcp", "success": False, "tools": [], "totalCount": 0, "errorMessage": None}))
        code, _, errors = self._run("test", "-n", "my-mcp")
        self.assertEqual(code, 1)
        self.assertIn("failed: the agent gave no details.", errors)

    def test_commands_check_the_name_and_explain_a_missing_connector(self):
        self._route("GET", f"{CONNECTORS}/nope", (404, NOT_FOUND))
        self._route("GET", f"{CONNECTORS}/nope/status", (404, NOT_FOUND))
        for command in ("test", "show-status"):
            with self.subTest(command=command):
                self.requests.clear()
                code, _, errors = self._run(command, "-n", "nope")
                self.assertEqual(code, 3)
                self.assertIn("Connector 'nope' wasn't found on the agent.", errors)
                self.assertNotIn("nowledge", errors)
                self.assertNotIn("POST", [call[0] for call in self._calls()])

                # A name of dots would address another route once the path is normalized.
                self.requests.clear()
                code, _, errors = self._run(command, "-n", "..")
                self.assertNotEqual(code, 0)
                self.assertIn("is not a valid connector name", errors)
                self.assertEqual(self.requests, [])

    def test_show_status_of_a_knowledge_source_points_to_the_knowledge_commands(self):
        # The agent's API defines a knowledge source, but answers 404 for its status, as for a name it doesn't have.
        self._route("GET", f"{CONNECTORS}/runbook.md", (200, KNOWLEDGE_SOURCE))
        self._route("GET", f"{CONNECTORS}/runbook.md/status", (404, NOT_FOUND))
        code, _, errors = self._run("show-status", "-n", "runbook.md")
        self.assertEqual(code, 1)
        self.assertIn("'runbook.md' is a knowledge source, and knowledge sources have no status. 'az sre knowledge "
                      "show-status' shows the agent's indexer, and 'az sre knowledge list' whether each knowledge "
                      "source's file is indexed.", errors)
        # 'knowledge list' needs the agent's resource, which --agent-url doesn't name.
        code, _, errors = self._run("show-status", "-n", "runbook.md", target=("--agent-url", ENDPOINT))
        self.assertEqual(code, 1)
        self.assertIn("'az sre knowledge show-status' shows the agent's indexer.", errors)

        # When the definition can't be read either, the status is just not found.
        self._route("GET", f"{CONNECTORS}/runbook.md", (403, None))
        code, _, errors = self._run("show-status", "-n", "runbook.md")
        self.assertEqual(code, 3)
        self.assertIn("Connector 'runbook.md' wasn't found on the agent.", errors)

    def test_commands_name_the_roles_that_can_run_them(self):
        definition = ("GET", f"{CONNECTORS}/my-mcp")
        for command, refused, roles, grant in (
                ("test", definition, ("Author", "Administrator"), "author"),
                # Standard User can read the connector, but not test it.
                ("test", ("POST", f"{CONNECTORS}/my-mcp/testconnection"), ("Author", "Administrator"), "author"),
                ("show-status", ("GET", f"{CONNECTORS}/my-mcp/status"), ("Standard User", "Author", "Administrator"),
                 "user")):
            with self.subTest(command=command, refused=refused[0]):
                self.routes = {definition: [(200, MCP_CONNECTOR)]}
                self._route(*refused, (403, None))
                code, _, errors = self._run(command, "-n", "my-mcp")
                self.assertNotEqual(code, 0)
                for role in ("Reader", "Standard User", "Author", "Administrator"):
                    if role in roles:
                        self.assertIn(f"SRE Agent {role}", errors)
                    else:
                        self.assertNotIn(f"SRE Agent {role}", errors)
                self.assertIn(f"--role {grant}", errors)


if __name__ == "__main__":
    unittest.main()
