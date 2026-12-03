"""Data-plane `sre incident` commands, run through the real Azure CLI with a fake network."""

import json
import unittest

from .test_generated_thread import NOT_FOUND, THREAD, THREADS, AgentApiTestCase, _numbered_id, _pages

OTHER_THREAD = "22222222-3333-4444-5555-666666666666"
ALERT = "33333333-4444-5555-6666-777777777777"
COUNTS = f"{THREADS}/threadsCountByStatus"
INCIDENTS = f"{THREADS}/incidents"


def _incident(thread_id, incident_id, status=""):
    """An incident thread, with its incident's ID and status where the API returns them."""
    return {"id": thread_id, "title": "Disk full on web-1", "source": "Incident",
            "status": {"actionsStatus": {"hasCriticalActions": False, "hasWarningActions": False},
                       "incidentStatus": {"incidentId": incident_id, "status": status}}}


class IncidentCommandTests(AgentApiTestCase):

    def test_list_filters_incident_threads_by_status_and_title(self):
        self._route("GET", THREADS, (200, {"value": [_incident(THREAD, "12345")]}))
        for options, expected in (
                ((), "source eq 'Incident'"),
                (("--status", "Resolved"), "source eq 'Incident' and tolower(incidentStatus) eq 'resolved'"),
                # These three also match an incident without a status.
                (("--status", "NEW"),
                 "source eq 'Incident' and (tolower(incidentStatus) eq 'new' or incidentStatus eq '')"),
                (("--status", "it's", "--title-contains", "O'Brien"),
                 "source eq 'Incident' and tolower(incidentStatus) eq 'it''s' and contains(tolower(title),'o''brien')"),
        ):
            with self.subTest(options=options):
                self.requests.clear()
                self.assertEqual(self._invoke("list", *options, group="incident"), [_incident(THREAD, "12345")])
                self.assertEqual(self._calls(), [("GET", THREADS, {
                    "orderby": ["modifiedTimestamp desc"], "top": ["26"], "filter": [expected]})])

    def test_list_warns_when_there_are_more_incidents_than_top(self):
        # As thread list does, it asks for one incident more than --top, since the API gives no nextLink or total.
        incidents = [_incident(_numbered_id(number), str(number)) for number in range(3)]
        self._route("GET", THREADS, _pages(incidents))
        code, output, errors = self._run("list", "--top", "1", "--skip", "1", group="incident")
        self.assertEqual((code, json.loads(output)), (0, incidents[1:2]), errors)
        self.assertIn("There are more incidents than the 1 listed. Run the same command with --skip 2 to list the "
                      "next ones, or with a larger --top.", errors)
        # No warning when the incidents end at exactly --top, when the request is capped at the largest top, or for
        # --top 0, which still asks for none.
        for top, listed in (("3", incidents), ("2147483647", incidents), ("0", [])):
            with self.subTest(top=top):
                code, output, errors = self._run("list", "--top", top, group="incident")
                self.assertEqual((code, json.loads(output)), (0, listed), errors)
                self.assertNotIn("more incidents", errors)
        self.assertEqual([call[2]["top"] for call in self._calls()], [["2"], ["4"], ["2147483647"], ["0"]])

    def test_list_and_show_set_the_order_so_they_take_no_orderby(self):
        for arguments in (("list",), ("show", "--incident-id", "12345")):
            with self.subTest(command=arguments[0]):
                code, _, errors = self._run(*arguments, "--orderby", "title", group="incident")
                self.assertEqual(code, 2)
                self.assertIn("unrecognized arguments: --orderby title", errors)
        self.assertEqual(self._calls(), [])

    def test_count_sends_the_list_filter_and_nothing_that_limits_the_count(self):
        counts = {"incidentStatusCounts": [{"status": "active", "count": 2}, {"status": "", "count": 1}],
                  "investigationStatusCounts": [{"status": "InProgress", "count": 3}], "futureField": 1}
        self._route("GET", COUNTS, (200, counts))
        self.assertEqual(self._invoke("count", "--status", "Active", "--title-contains", "disk", group="incident"), counts)
        self.assertEqual(self._calls(), [("GET", COUNTS, {"filter": [
            "source eq 'Incident' and (tolower(incidentStatus) eq 'active' or incidentStatus eq '') "
            "and contains(tolower(title),'disk')"]})])

    def test_show_finds_the_incident_by_its_id(self):
        self._route("GET", THREADS, (200, {"value": [_incident(THREAD, "O'Neil-7")]}))
        self.assertEqual(self._invoke("show", "--incident-id", "O'Neil-7", group="incident"), _incident(THREAD, "O'Neil-7"))
        # Without top, the service returns every thread the filter matches.
        self.assertEqual(self._calls(), [("GET", THREADS, {
            "orderby": ["modifiedTimestamp desc"], "filter": ["source eq 'Incident' and incidentId eq 'O''Neil-7'"]})])

    def test_show_names_the_incidents_other_threads(self):
        newest, older = _incident(THREAD, "12345", "active"), _incident(OTHER_THREAD, "12345", "active")
        self._route("GET", THREADS, (200, {"value": [newest, older]}))
        code, output, errors = self._run("show", "--incident-id", "12345", group="incident")
        self.assertEqual(code, 0, errors)
        self.assertEqual(json.loads(output), newest)
        self.assertIn(f"The agent has 2 threads for incident '12345', and this is the most recently active one. "
                      f"'az sre thread show --thread-id <thread-id>' shows the others: {OTHER_THREAD}.", errors)

    def test_show_looks_a_guid_up_as_an_azure_monitor_alert_too(self):
        by_alert = f"{THREADS}/byAlertId/{ALERT}"
        self._route("GET", THREADS, (200, {"value": []}))
        self._route("GET", by_alert, (200, _incident(THREAD, "an-earlier-alert")))
        self.assertEqual(self._invoke("show", "--incident-id", ALERT, group="incident"), _incident(THREAD, "an-earlier-alert"))
        self.assertEqual([call[:2] for call in self._calls()], [("GET", THREADS), ("GET", by_alert)])
        self.assertEqual(self._arm_lookups(), 1)

        self._route("GET", by_alert, (404, NOT_FOUND, "application/problem+json"))
        code, _, errors = self._run("show", "--incident-id", ALERT, group="incident")
        self.assertEqual(code, 3)
        self.assertIn(f"Incident '{ALERT}' wasn't found on the agent, as an incident ID or as an Azure Monitor alert ID",
                      errors)

    def test_show_without_a_match_exits_with_not_found(self):
        self._route("GET", THREADS, (200, {"value": []}))
        code, _, errors = self._run("show", "--incident-id", "INC0012345", group="incident")
        self.assertEqual(code, 3)
        self.assertIn("Incident 'INC0012345' wasn't found on the agent.", errors)
        self.assertEqual([call[:2] for call in self._calls()], [("GET", THREADS)])

    def test_create_sends_the_title_and_description(self):
        # Without an incident ID, the service keeps the title and gives the thread no status.
        created = {"id": THREAD, "title": "Checkout latency", "source": "Incident", "status": None}
        self._route("POST", INCIDENTS, (201, created))
        self.assertEqual(self._invoke("create", "--title", "Checkout latency", "--description",
                                      "p95 latency of checkout-api doubled", group="incident"), created)
        self.assertEqual([call[:2] for call in self._calls()], [("POST", INCIDENTS)])
        self.assertEqual(json.loads(self.requests[-1].body),
                         {"title": "Checkout latency", "description": "p95 latency of checkout-api doubled"})

    def test_create_sends_the_incident_id(self):
        # The service keeps it as status.incidentStatus.incidentId, which 'incident show' filters on.
        self._route("POST", INCIDENTS, (201, _incident(THREAD, "INC0012345")))
        self._invoke("create", "--title", "Disk full", "--description", "web-1", "--incident-id", "INC0012345",
                     group="incident")
        self.assertEqual(json.loads(self.requests[-1].body),
                         {"title": "Disk full", "description": "web-1", "incidentId": "INC0012345"})

    def test_create_names_the_roles_that_can_open_an_incident(self):
        self._route("POST", INCIDENTS, (403, None))
        code, _, errors = self._run("create", "--title", "Disk full", "--description", "web-1", group="incident")
        self.assertNotEqual(code, 0)
        self.assertIn("SRE Agent Standard User or SRE Agent Administrator", errors)
        self.assertNotIn("SRE Agent Reader", errors)
        self.assertIn("--role user", errors)


if __name__ == "__main__":
    unittest.main()
