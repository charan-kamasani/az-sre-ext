"""Data-plane `sre live-report` CLI commands, run through the real Azure CLI with a fake network."""

import os
import tempfile
import unittest

from azext_sre import data_plane

from .test_generated_thread import ENDPOINT, NOT_FOUND, SUBSCRIPTION, AgentApiTestCase

REPORT = "livereport-0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
REPORTS = "/api/v1/agents/myagent/reports"
HTML = "<!doctype html><html><body><table><tr><td>Alpha</td><td>1</td></tr></table></body></html>"


def _report(**fields):
    """A live report as the agent's API returned it in a live check."""
    return {"id": REPORT, "agentId": "myagent", "name": "Checkout health", "description": "A static table.",
            "createdAt": "2026-12-10T00:03:26.7847773+00:00", "updatedAt": "2026-12-10T00:03:26.7847773+00:00",
            "currentVersionNumber": 2, "authoringThreadId": "66666666-7777-4888-9999-aaaaaaaaaaaa",
            "hasThumbnail": False, **fields}


class LiveReportCommandTests(AgentApiTestCase):

    def _run(self, *arguments, **kwargs):
        return super()._run(*arguments, group="live-report", **kwargs)

    def test_the_route_takes_the_agents_name(self):
        # From --agent-name, or from the endpoint with --agent-url, as the portal reads it: the hostname's first label,
        # up to its last "--".
        self._route("GET", REPORTS, (200, [_report()]))
        self.assertEqual(self._invoke("list"), [_report()])
        self.assertEqual(self._invoke("list", target=("--agent-url", ENDPOINT)), [_report()])
        self.assertEqual([call[1] for call in self._calls()], [REPORTS, REPORTS])
        self.assertEqual(data_plane._endpoint_agent_name(  # pylint: disable=protected-access
            "https://my--agent--1a2b3c4d.5e6f7a8b.eastus2.azuresre.ai"), "my--agent")

    def test_show_gives_the_reports_link_in_the_portal(self):
        self._route("GET", f"{REPORTS}/{REPORT}", (200, {"report": _report(), "currentHtml": HTML}))
        # The HTML, which 'download' saves, is left out.
        self.assertEqual(self._invoke("show", "--report-id", REPORT), {**_report(), "link": (
            f"https://sre.azure.com/agents/subscriptions/{SUBSCRIPTION}/resourceGroups/myrg/providers/Microsoft.App/"
            f"agents/myagent/views/liveReports/{REPORT}")})
        self.assertEqual(self._invoke("show", "--report-id", REPORT, target=("--agent-url", ENDPOINT))["link"], (
            "https://sre.azure.com/externalagents/myagent/?agentUrl=https%3A%2F%2Fmyagent.hash.eastus2.azuresre.ai"
            f"#/views/liveReports/{REPORT}"))
        self._route("GET", f"{REPORTS}/{REPORT}", (404, NOT_FOUND, "application/problem+json"))
        code, _, errors = self._run("show", "--report-id", REPORT)
        self.assertEqual(code, 3)
        self.assertIn(f"Live report '{REPORT}' wasn't found on the agent. 'az sre live-report list' lists its reports.",
                      errors)

    def test_download_saves_the_current_version_or_another(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        target = os.path.join(directory.name, "report.html")
        self._route("GET", f"{REPORTS}/{REPORT}", (200, {"report": _report(), "currentHtml": HTML}))
        self._route("GET", f"{REPORTS}/{REPORT}/versions/2", (200, {"versionNumber": 2, "html": HTML}))
        self._route("GET", f"{REPORTS}/{REPORT}/versions/1", (404, NOT_FOUND, "application/problem+json"))
        self.assertEqual(self._invoke("download", "--report-id", REPORT, "--file", target),
                         {"file": target, "size": len(HTML), "versionNumber": 2})
        with open(target, encoding="utf-8") as file:
            self.assertEqual(file.read(), HTML)
        # Without --version, the report's current version, which the report names.
        self.assertEqual([call[1] for call in self._calls()], [f"{REPORTS}/{REPORT}", f"{REPORTS}/{REPORT}/versions/2"])
        self.requests.clear()
        code, _, errors = self._run("download", "--report-id", REPORT, "--version", "1", "--file", target,
                                    "--overwrite")
        self.assertEqual(code, 3)
        self.assertIn(f"Live report '{REPORT}' wasn't found on the agent, or it has no version 1.", errors)
        self.assertEqual([call[1] for call in self._calls()], [f"{REPORTS}/{REPORT}/versions/1"])

    def test_download_reads_the_current_version_in_the_agent_that_agent_name_names(self):
        # Without --version, download reads the report for its current version first. That read takes the agent's name
        # from --agent-name too, as the other live-report CLI commands do, rather than from the endpoint's first label,
        # which needn't be the agent's resource name.
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        target = os.path.join(directory.name, "report.html")
        self.arm_routes[f"/subscriptions/{SUBSCRIPTION}/resourceGroups/myrg/providers/Microsoft.App/agents/checkout"] = (
            200, {"location": "eastus2", "properties": {"agentEndpoint": ENDPOINT}})
        reports = "/api/v1/agents/checkout/reports"
        self._route("GET", f"{reports}/{REPORT}", (200, {"report": _report(), "currentHtml": HTML}))
        self._route("GET", f"{reports}/{REPORT}/versions/2", (200, {"versionNumber": 2, "html": HTML}))
        self.assertEqual(self._invoke("download", "--report-id", REPORT, "--file", target,
                                      target=("-g", "myrg", "--agent-name", "checkout")),
                         {"file": target, "size": len(HTML), "versionNumber": 2})
        self.assertEqual([call[1] for call in self._calls()], [f"{reports}/{REPORT}", f"{reports}/{REPORT}/versions/2"])

    def test_commands_name_the_roles_that_can_run_them(self):
        # Listing the reports worked with every role. The others were checked only as Reader and Administrator, so
        # a 403 names only those two.
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        for route in (REPORTS, f"{REPORTS}/{REPORT}", f"{REPORTS}/{REPORT}/versions",
                      f"{REPORTS}/{REPORT}/versions/2"):
            self._route("GET", route, (403, None))
        any_role = ("one of these roles on the agent: SRE Agent Reader, SRE Agent Standard User, SRE Agent Author or "
                    "SRE Agent Administrator.")
        checked = "one of these roles on the agent: SRE Agent Reader or SRE Agent Administrator."
        for command, said in ((("list",), any_role), (("show", "--report-id", REPORT), checked),
                              (("list-versions", "--report-id", REPORT), checked),
                              (("download", "--report-id", REPORT, "--file", os.path.join(directory.name, "r.html")),
                               checked)):
            with self.subTest(command=command[0]):
                code, _, errors = self._run(*command)
                self.assertNotEqual(code, 0)
                self.assertIn(said, errors)

    def test_commands_refuse_a_report_id_that_changes_the_route(self):
        # requests drops '.' and '..' path segments, so 'show --report-id ..' would send GET /api/v1/agents/myagent/.
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        target = os.path.join(directory.name, "report.html")
        for command in (("show",), ("list-versions",), ("download", "--file", target)):
            for report_id in ("", ".", ".."):
                with self.subTest(command=command[0], report_id=report_id):
                    code, _, errors = self._run(*command, "--report-id", report_id)
                    self.assertNotEqual(code, 0)
                    self.assertIn("isn't a valid report ID", errors)
        self.assertEqual(self.requests, [])
        self.assertFalse(os.path.exists(target))

    def test_download_needs_a_folder_that_exists(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        missing = os.path.join(directory.name, "missing", "report.html")
        code, _, errors = self._run("download", "--report-id", REPORT, "--file", missing)
        self.assertEqual(code, 1)
        self.assertIn(f"The folder of --file '{missing}' doesn't exist.", errors)
        self.assertEqual(self.requests, [])


if __name__ == "__main__":
    unittest.main()
