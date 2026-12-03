"""Data-plane `sre knowledge` commands, run through the real Azure CLI with a fake network."""

import json
import unittest

from .test_generated_thread import AgentApiTestCase


class KnowledgeCommandTests(AgentApiTestCase):

    def _run(self, *arguments, **kwargs):
        return super()._run(*arguments, group="knowledge", **kwargs)

    def test_search_keeps_top_matches_and_reads_json_ones(self):
        document = {"Id": "knowledge_runbook.md", "Title": "knowledge_runbook.md", "Type": "UserDocument",
                    "Filter": "", "Contents": "Restart the checkout service.\n", "DerivedTypeName": "UserDocument"}
        # A small text file's match is its stored JSON document, with a newline, as in the live checks.
        others = ['"Contents":"Restart the checkout', "Text from a PDF", "[1, 2]", *(f"match {i}" for i in range(10))]
        self._route("GET", "/api/v1/agentmemory/documents", (200, {"results": [json.dumps(document) + "\n", *others]}))
        self.assertEqual(self._invoke("search", "--text", "checkout restart"), [document, *others[:9]])
        self.assertEqual(self._calls()[0][2], {"query": ["checkout restart"]})
        self.assertEqual(len(self._invoke("search", "--text", "checkout", "--top", "2")), 2)

        self.requests.clear()
        code, _, _ = self._run("search", "--text", "checkout", "--top", "0")
        self.assertNotEqual(code, 0)
        self.assertEqual(self.requests, [])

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


if __name__ == "__main__":
    unittest.main()
