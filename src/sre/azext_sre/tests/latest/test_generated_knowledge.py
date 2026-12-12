"""Data-plane `sre knowledge` CLI commands, run through the real Azure CLI with a fake network."""

import json
import unittest
from unittest.mock import patch

from .test_generated_thread import AGENT_ID, AgentApiTestCase, no_answer

FILES = "/api/v1/agentmemory/files"
# What the service says about a file the indexer hasn't added yet, as it said it in a live check.
NOT_INDEXED = ("File could not be indexed. Possible reasons: file is encrypted, password-protected, corrupted, or in "
               "an unsupported format.")
# A search match that holds none of a document's fields.
EMPTY_DOCUMENT = {"Id": None, "Title": None, "Type": None, "Filter": None, "Contents": None, "DerivedTypeName": None}


def _source(name, connector_type):
    """A connector as Azure Resource Manager lists it."""
    return {"id": f"{AGENT_ID}/connectors/{name}", "name": name, "type": "Microsoft.App/agents/connectors",
            "properties": {"dataConnectorType": connector_type}}


def _listed(source, files=None):
    """A knowledge source as 'knowledge list' prints it: as Azure CLI lists the connector, with its files, if any."""
    return {**source, "resourceGroup": "myrg", **({"memoryFiles": files} if files else {})}


def _file(name, indexed=True):
    return {"name": name, "isIndexed": indexed, "errorReason": None if indexed else NOT_INDEXED}


class KnowledgeCommandTests(AgentApiTestCase):

    def _run(self, *arguments, **kwargs):
        return super()._run(*arguments, group="knowledge", **kwargs)

    def _connectors(self, *connectors):
        self.arm_routes[f"{AGENT_ID}/connectors"] = (200, {"value": list(connectors)})

    @staticmethod
    def _notices(errors):
        """What a CLI command logged, without the warning Azure CLI gives in a test environment without its
        `azure.cli.command_modules` package, such as CI's."""
        return [line for line in errors.splitlines() if line != "No module named 'azure.cli.command_modules'"]

    def test_list_adds_each_sources_files_in_the_agents_memory(self):
        sources = [_source("runbook", "KnowledgeFile"), _source("notes", "KnowledgeText"),
                   _source("notes-archive", "KnowledgeText"), _source("Guide", "KnowledgeFile"),
                   _source("faq", "KnowledgeFile"), _source("docs-site", "KnowledgeWebPage"),
                   _source("draft", "KnowledgeText")]
        self._connectors(*sources, _source("kusto1", "Kusto"))
        runbook, notes = _file("knowledge_runbook.md"), _file("knowledge_notes.txt", indexed=False)
        # Another source's name can start with this one's. Names in Azure Resource Manager ignore case, so the join
        # does too. A web page's file is .html, and in a live check it stayed unindexed. A file uploaded to the memory
        # directly keeps its own name, so it belongs to no source, and a source whose file isn't listed gets none.
        archive, guide = _file("knowledge_notes-archive.txt"), _file("knowledge_guide.pdf")
        faq, page = _file("knowledge_FAQ.md"), _file("knowledge_docs-site.html", indexed=False)
        upload = _file("runbook.md")
        self._route("GET", FILES, (200, {"files": [archive, page, faq, guide, notes, runbook, upload],
                                         "continuationToken": ""}))
        self.assertEqual(self._invoke("list"), [
            _listed(sources[0], [runbook]), _listed(sources[1], [notes]), _listed(sources[2], [archive]),
            _listed(sources[3], [guide]), _listed(sources[4], [faq]), _listed(sources[5], [page]),
            _listed(sources[6])])
        self.assertEqual(self._calls(), [("GET", FILES, {"prefix": ["knowledge_"]})])

    def test_list_gives_a_file_to_the_longest_source_name_followed_by_a_dot(self):
        # As in a lab: its setup made source zava-architecture.md through the agent's API, whose file the service
        # named knowledge_zava-architecture.md.bin, and 'knowledge create -n zava-architecture' a file named
        # knowledge_zava-architecture.md.
        sources = [_source("zava-architecture.md", "KnowledgeFile"), _source("pg-networking", "KnowledgeWebPage"),
                   _source("zava-architecture", "KnowledgeFile"), _source("runbook", "KnowledgeText")]
        self._connectors(*sources)
        dotted = _file("knowledge_zava-architecture.md.bin", indexed=False)
        plain = _file("knowledge_zava-architecture.md")
        page = _file("knowledge_pg-networking.html", indexed=False)
        # A file name without an extension goes to the source it names, when no name is followed by a dot.
        bare = _file("knowledge_runbook")
        self._route("GET", FILES, (200, {"files": [dotted, page, plain, bare], "continuationToken": ""}))
        self.assertEqual(self._invoke("list"), [
            _listed(sources[0], [dotted]), _listed(sources[1], [page]), _listed(sources[2], [plain]),
            _listed(sources[3], [bare])])

    def test_list_reads_every_page_of_files(self):
        sources = [_source("runbook", "KnowledgeFile"), _source("notes", "KnowledgeText")]
        self._connectors(*sources)
        runbook, notes = _file("knowledge_runbook.md"), _file("knowledge_notes.txt")
        token = "2!112!MDAwMDM5IWRvY3VtZW50YXRpb24va25vd2xlZGdlX25vdGVzLnR4dCE-"

        def page(query):
            if "continuationToken" not in query:
                return 200, {"files": [runbook], "continuationToken": token}
            return (200, {"files": [notes], "continuationToken": ""}) if query["continuationToken"] == [token] \
                else (400, {"error": "Unexpected continuationToken."})

        self._route("GET", FILES, page)
        listed = [_listed(sources[0], [runbook]), _listed(sources[1], [notes])]
        self.assertEqual(self._invoke("list"), listed)
        self.assertEqual(len(self._calls()), 2)

        # A token the service gave before would read the same pages again, so the list ends there.
        self.requests.clear()
        self._route("GET", FILES, (200, {"files": [runbook], "continuationToken": token}),
                    (200, {"files": [notes], "continuationToken": token}), (200, {"files": [], "continuationToken": ""}))
        self.assertEqual(self._invoke("list"), listed)
        self.assertEqual(len(self._calls()), 2)

    def test_list_lists_the_sources_without_their_files_when_the_agents_api_fails(self):
        sources = [_source("runbook", "KnowledgeFile")]
        self._connectors(*sources)
        # SRE Agent Author can't read the memory (403), and a stopped agent's API answers 404 without details. A
        # gateway error isn't sent again, which would print warnings and wait.
        for status in (403, 404, 503):
            with self.subTest(status=status):
                self.requests.clear()
                self._route("GET", FILES, (status, None),
                            (200, {"files": [_file("knowledge_runbook.md")], "continuationToken": ""}))
                with self.assertLogs("cli.azext_sre.data_plane", "DEBUG") as logs:
                    code, output, errors = self._run("list")
                self.assertEqual((code, json.loads(output)), (0, [_listed(sources[0])]))
                self.assertEqual(self._notices(errors), [])
                self.assertEqual(len(self._calls()), 1)
                if status == 403:
                    # Only the debug log says why, with the roles that can read the memory.
                    self.assertIn("SRE Agent Reader, SRE Agent Standard User or SRE Agent Administrator",
                                  "\n".join(logs.output))
        self.retry_waits.assert_not_called()

    def test_list_without_knowledge_sources_leaves_the_agents_api_alone(self):
        # With another connector, and with none, when 'connector list' alone would advise adding a connector.
        for connectors in ([_source("kusto1", "Kusto")], []):
            with self.subTest(connectors=len(connectors)):
                self.requests.clear()
                self._connectors(*connectors)
                code, output, errors = self._run("list")
                self.assertEqual((code, json.loads(output)), (0, []))
                notices = self._notices(errors)
                self.assertEqual(len(notices), 1, notices)
                self.assertIn("No knowledge sources found on agent 'myagent'", notices[0])
                # Only the connector list: no lookup of the agent's endpoint, and no request to its API.
                self.assertEqual(self._arm_lookups(), 1)
                self.assertEqual(self._calls(), [])

    def test_search_keeps_top_matches_and_reads_json_ones(self):
        document = {"Id": "knowledge_runbook.md", "Title": "knowledge_runbook.md", "Type": "UserDocument",
                    "Filter": "", "Contents": "Restart the checkout service.\n", "DerivedTypeName": "UserDocument"}
        # A small text file's match is its stored JSON document, with a newline, as in the live checks.
        others = ['"Contents":"Restart the checkout', "Text from a PDF", "[1, 2]", *(f"match {i}" for i in range(10))]
        self._route("GET", "/api/v1/agentmemory/documents", (200, {"results": [json.dumps(document) + "\n", *others]}))
        self.assertEqual(self._invoke("search", "--text", "checkout restart"),
                         [document, *({**EMPTY_DOCUMENT, "Contents": other} for other in others[:9])])
        self.assertEqual(self._calls()[0][2], {"query": ["checkout restart"]})
        self.assertEqual(len(self._invoke("search", "--text", "checkout", "--top", "2")), 2)

        self.requests.clear()
        code, _, _ = self._run("search", "--text", "checkout", "--top", "0")
        self.assertNotEqual(code, 0)
        self.assertEqual(self.requests, [])

    def test_search_reads_the_pieces_of_a_longer_files_document(self):
        # As in the labs: the pieces of a longer text file's stored JSON document, cut at spaces, with its escapes.
        first = ('{"Id":"knowledge_zava.md","Title":"knowledge_zava.md","Type":"UserDocument","Filter":"",'
                 '"Contents":"# Zava\\n\\nRun \\u0060kubectl get pods\\u0060 first. ')
        middle = "Don\\u0027t restart the \\u0022api\\u0022 pod \\u2014 ever. "
        last = 'Check \\u003Clogs\\u003E.\\n","DerivedTypeName":"UserDocument"}\n'
        # A PDF's text stays as it is: its line break can't be in a JSON string, so its backslash isn't an escape.
        pdf = "Disk full on C:\\temp\nClear the cache."
        self._route("GET", "/api/v1/agentmemory/documents", (200, {"results": [middle, first, pdf, last]}))
        self.assertEqual(self._invoke("search", "--text", "zava"), [
            {**EMPTY_DOCUMENT, "Contents": "Don't restart the \"api\" pod \u2014 ever. "},
            {**EMPTY_DOCUMENT, "Id": "knowledge_zava.md", "Title": "knowledge_zava.md", "Type": "UserDocument",
             "Filter": "", "Contents": "# Zava\n\nRun `kubectl get pods` first. "},
            {**EMPTY_DOCUMENT, "Contents": pdf},
            {**EMPTY_DOCUMENT, "Contents": "Check <logs>.\n", "DerivedTypeName": "UserDocument"}])

    def test_show_status_adds_the_indexers_status(self):
        status = {"enabled": True, "documentRetrievalEnabled": True, "trajectoryRetrievalEnabled": True,
                  "userMemoryRetrievalEnabled": True, "message": "AgentMemory is enabled"}
        indexer = {"status": "Running", "lastRunTime": "2026-11-30T16:48:02.147", "lastExecution": {
            "status": "Success", "documentsProcessed": 1, "documentsFailed": 0, "itemErrors": []},
            "warnings": [], "errors": []}
        self._route("GET", "/api/v1/agentmemory/status", (200, status))
        self._route("GET", "/api/v1/agentmemory/indexer-status", (200, indexer))
        self.assertEqual(self._invoke("show-status"), {**status, "indexer": indexer})
        self.assertEqual(self._arm_lookups(), 1)

    def test_search_and_show_status_name_the_roles_that_can_run_them(self):
        for arguments, refused in ((("search", "--text", "x"), "/api/v1/agentmemory/documents"),
                                   (("show-status",), "/api/v1/agentmemory/status")):
            with self.subTest(command=arguments[0]):
                self._route("GET", refused, (403, None))
                code, _, errors = self._run(*arguments)
                self.assertNotEqual(code, 0)
                self.assertIn("SRE Agent Reader, SRE Agent Standard User or SRE Agent Administrator", errors)
                self.assertNotIn("SRE Agent Author", errors)
                self.assertIn("--role reader", errors)

    def test_file_list_lists_every_page_of_the_agents_memory(self):
        upload, runbook = _file("runbook.md"), _file("knowledge_runbook.md", indexed=False)
        token = "2!112!MDAwMDM5IWRvY3VtZW50YXRpb24va25vd2xlZGdl"
        self._route("GET", FILES, lambda query: (200, {"files": [upload], "continuationToken": token})
                    if "continuationToken" not in query else (200, {"files": [runbook], "continuationToken": None}))
        self.assertEqual(self._invoke("file", "list"), [upload, runbook])
        self.assertEqual([call[2] for call in self._calls()], [{}, {"continuationToken": [token]}])
        self._invoke("file", "list", "--prefix", "knowledge_")
        self.assertEqual(self._calls()[2][2], {"prefix": ["knowledge_"]})
        # The CLI command reads every page, so it doesn't take the paging options.
        code, _, _ = self._run("file", "list", "--page-size", "1")
        self.assertNotEqual(code, 0)

    def test_file_delete_asks_first_and_names_a_missing_file(self):
        document = "/api/v1/agentmemory/document/runbook.md"
        self._route("DELETE", document, (200, {"message": "Document 'runbook.md' deleted successfully"}),
                    (404, {"error": "Document 'runbook.md' not found or could not be deleted"}))
        # The question names the file.
        with patch("knack.prompting.prompt_y_n", return_value=False) as prompt:
            code, _, errors = self._run("file", "delete", "-n", "runbook.md")
        self.assertNotEqual(code, 0)
        self.assertIn("Operation cancelled", errors)
        self.assertIn("The agent will no longer find the content of 'runbook.md'.", prompt.call_args.args[0])
        # Without an answer, nothing is deleted, and the error says what the question was about.
        for unanswered in no_answer():
            with self.subTest(unanswered=unanswered.attribute):
                with unanswered:
                    code, _, errors = self._run("file", "delete", "-n", "runbook.md")
                self.assertNotEqual(code, 0)
                self.assertIn("Unable to prompt for confirmation as no tty available. The agent will no longer find "
                              "the content of 'runbook.md'. To delete it without the question, use --yes.", errors)
        self.assertEqual(self._calls(), [])
        self.assertEqual(self._invoke("file", "delete", "-n", "runbook.md", "--yes"),
                         {"message": "Document 'runbook.md' deleted successfully"})
        code, _, errors = self._run("file", "delete", "-n", "runbook.md", "--yes")
        self.assertEqual(code, 3)
        self.assertIn("The agent's memory has no file 'runbook.md' that it could delete. 'az sre knowledge file list' "
                      "lists the files in its memory.", errors)

    def test_file_delete_refuses_a_name_that_changes_the_route(self):
        # requests drops '.' and '..' path segments, so '..' would send DELETE /api/v1/agentmemory/, and an empty name
        # or '.' DELETE /api/v1/agentmemory/document/.
        for name in ("", ".", "..", "notes/../..", "a\\b"):
            with self.subTest(name=name):
                code, _, errors = self._run("file", "delete", "-n", name, "--yes")
                self.assertNotEqual(code, 0)
                self.assertIn("isn't a valid file name: it can't be empty or only dots, or contain '/', '\\' or "
                              "control characters.", errors)
        self.assertEqual(self.requests, [])

    def test_reindex_names_the_roles_that_can_run_it(self):
        self._route("POST", "/api/v1/agentmemory/rebuildIndex", (403, None))
        code, _, errors = self._run("reindex")
        self.assertNotEqual(code, 0)
        self.assertIn("one of these roles on the agent: SRE Agent Standard User or SRE Agent Administrator", errors)


if __name__ == "__main__":
    unittest.main()
