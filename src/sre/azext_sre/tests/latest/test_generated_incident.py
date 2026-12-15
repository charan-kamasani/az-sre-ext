"""Data-plane `sre incident` CLI commands, run through the real Azure CLI with a fake network."""

import json
import unittest

from requests.exceptions import ReadTimeout

from .test_generated_thread import (
    NOT_FOUND, SUBSCRIPTION, THREAD, THREADS, AgentApiTestCase, _numbered_id, _pages)

OTHER_THREAD = "22222222-3333-4444-5555-666666666666"
# An Azure Monitor alert's ID, which the API has in lower case, and its resource ID, as the incident's portalUrl has it.
ALERT = "a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d"
ALERT_RESOURCE_ID = (f"/subscriptions/{SUBSCRIPTION}/resourcegroups/myrg/providers/microsoft.app/containerapps/web"
                     f"/providers/Microsoft.AlertsManagement/alerts/{ALERT}")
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
                # active, new and triggered also match an incident without a status.
                (("--status", "Active"),
                 "source eq 'Incident' and (tolower(incidentStatus) eq 'active' or incidentStatus eq '')"),
                (("--status", "NEW"),
                 "source eq 'Incident' and (tolower(incidentStatus) eq 'new' or incidentStatus eq '')"),
                (("--status", "triggered"),
                 "source eq 'Incident' and (tolower(incidentStatus) eq 'triggered' or incidentStatus eq '')"),
                (("--status", "it's", "--title-contains", "O'Brien"),
                 "source eq 'Incident' and tolower(incidentStatus) eq 'it''s' and contains(tolower(title),'o''brien')"),
        ):
            with self.subTest(options=options):
                self.requests.clear()
                self.assertEqual(self._invoke("list", *options, group="incident"), [_incident(THREAD, "12345")])
                self.assertEqual(self._calls(), [("GET", THREADS, {
                    "orderby": ["modifiedTimestamp desc"], "top": ["26"], "filter": [expected]})])

    def test_list_table_shows_the_thread_and_the_incident_ids(self):
        # Azure CLI's default table leaves out a field named id, so it showed no thread ID. Status is the status that
        # --status matches, which in a lab read resolved where status.incidentStatus.status read closed.
        incident = {**_incident(THREAD, "INC0012345", "closed"), "incidentDetails": {"incidentStatus": "resolved"},
                    "modifiedTimestamp": "2026-12-07T22:47:05.5570971Z", "evaluatedTimestamp": "0001-01-01T00:00:00",
                    "trajectoryGeneratedTimestamp": "0001-01-01T00:00:00"}
        # An incident from 'incident create' without --incident-id has neither an ID nor a status.
        created = {**_incident(OTHER_THREAD, ""), "title": "Checkout latency", "incidentDetails": None,
                   "modifiedTimestamp": "2026-12-07T22:47:03.0355949Z"}
        self._route("GET", THREADS, (200, {"value": [incident, created]}))
        self.assertEqual(self._table("list", group="incident"), (
            ["ThreadId", "IncidentId", "Status", "Modified", "Title"], [
                {"ThreadId": THREAD, "IncidentId": "INC0012345", "Status": "resolved",
                 "Modified": "2026-12-07T22:47:05Z", "Title": "Disk full on web-1"},
                {"ThreadId": OTHER_THREAD, "IncidentId": "", "Status": "", "Modified": "2026-12-07T22:47:03Z",
                 "Title": "Checkout latency"}]))

    def test_create_and_show_tables_show_the_thread_and_the_incident_ids(self):
        # Each prints one incident's thread, which Azure CLI's default table shows without its ID.
        placeholders = {"evaluatedTimestamp": "0001-01-01T00:00:00",
                        "trajectoryGeneratedTimestamp": "0001-01-01T00:00:00"}
        # Without --incident-id, the new incident's thread has no status.
        created = {"id": THREAD, "title": "Checkout latency", "source": "Incident", "status": None, "type": "Prod",
                   "modifiedTimestamp": "2026-12-03T21:05:10.0582709Z", **placeholders}
        self._route("POST", INCIDENTS, (201, created))
        self.assertEqual(self._table("create", "--title", "Checkout latency", "--description", "p95 doubled",
                                     group="incident"), (
            ["ThreadId", "IncidentId", "Status", "Modified", "Title"], [
                {"ThreadId": THREAD, "IncidentId": "", "Status": "", "Modified": "2026-12-03T21:05:10Z",
                 "Title": "Checkout latency"}]))
        # A new incident, as in the labs: its status under incidentDetails stays empty until the agent acknowledges it.
        found = {**_incident(OTHER_THREAD, "INC0012345", "new"), **placeholders,
                 "incidentDetails": {"incidentStatus": None, "investigationStatus": "InProgress"},
                 "modifiedTimestamp": "2026-12-07T22:47:05.5570971Z"}
        self._route("GET", THREADS, (200, {"value": [found]}))
        self.assertEqual(self._table("show", "--incident-id", "INC0012345", group="incident"), (
            ["ThreadId", "IncidentId", "Status", "Modified", "Title"], [
                {"ThreadId": OTHER_THREAD, "IncidentId": "INC0012345", "Status": "",
                 "Modified": "2026-12-07T22:47:05Z", "Title": "Disk full on web-1"}]))

    def test_list_warns_when_there_are_more_incidents_than_top(self):
        # As thread list does, it asks for one incident more than --top, since the API gives no nextLink or total.
        incidents = [_incident(_numbered_id(number), str(number)) for number in range(3)]
        self._route("GET", THREADS, _pages(incidents))
        code, output, errors = self._run("list", "--top", "1", "--skip", "1", group="incident")
        self.assertEqual((code, json.loads(output)), (0, incidents[1:2]), errors)
        self.assertIn("There are more incidents than the 1 listed. Run the same CLI command with --skip 2 to list the "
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

    def test_count_table_has_a_row_per_count(self):
        # Both counts are lists, which Azure CLI's default table leaves out, so it showed nothing.
        self._route("GET", COUNTS, (200, {
            "incidentStatusCounts": [{"status": "active", "count": 2}, {"status": "", "count": 1}],
            "investigationStatusCounts": [{"status": "InProgress", "count": 3}]}))
        self.assertEqual(self._table("count", group="incident"), (["CountedBy", "Status", "Count"], [
            {"CountedBy": "Incident status", "Status": "active", "Count": "2"},
            {"CountedBy": "Incident status", "Status": "", "Count": "1"},
            {"CountedBy": "Investigation status", "Status": "InProgress", "Count": "3"}]))

    def test_show_finds_the_incident_by_its_id(self):
        self._route("GET", THREADS, (200, {"value": [_incident(THREAD, "O'Neil-7")]}))
        self.assertEqual(self._invoke("show", "--incident-id", "O'Neil-7", group="incident"), _incident(THREAD, "O'Neil-7"))
        # The CLI command sends no top.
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

    def test_show_finds_an_alerts_incident_by_its_guid_in_any_case_or_its_resource_id(self):
        # An ID that only matches as given, as another platform's could.
        other_id = "0F0F0F0F-0000-4000-8000-0F0F0F0F0F0F"
        incident, other = _incident(THREAD, ALERT, "acknowledged"), _incident(OTHER_THREAD, other_id)
        # The API matches incident IDs exactly, as it does an incident's in the filter here.
        self._route("GET", THREADS, lambda query: (200, {"value": [
            thread for thread in (incident, other)
            if f"incidentId eq '{thread['status']['incidentStatus']['incidentId']}'" in query["filter"][0]]}))
        subscription_scoped = f"/subscriptions/{SUBSCRIPTION}/providers/Microsoft.AlertsManagement/alerts/{ALERT.upper()}"
        for given, found in ((ALERT.upper(), incident), (ALERT_RESOURCE_ID, incident), (subscription_scoped, incident),
                             (other_id, other)):
            with self.subTest(given=given):
                self.requests.clear()
                self.assertEqual(self._invoke("show", "--incident-id", given, group="incident"), found)
                self.assertEqual([call[:2] for call in self._calls()], [("GET", THREADS)])
        self.requests.clear()
        self._invoke("show", "--incident-id", ALERT.upper(), group="incident")
        self.assertEqual(self._calls()[0][2]["filter"], [
            f"source eq 'Incident' and (incidentId eq '{ALERT.upper()}' or incidentId eq '{ALERT}')"])

    def test_show_looks_an_alert_up_by_its_guid_when_no_thread_has_it_as_its_incident_id(self):
        # As for an alert once another one was merged into its incident, whose ID is then the newest alert's.
        by_alert = f"{THREADS}/byAlertId/{ALERT}"
        self._route("GET", THREADS, (200, {"value": []}))
        self._route("GET", by_alert, (200, _incident(THREAD, "a-newer-alert")))
        for given in (ALERT, ALERT.upper(), ALERT_RESOURCE_ID):
            with self.subTest(given=given):
                self.requests.clear()
                self.assertEqual(self._invoke("show", "--incident-id", given, group="incident"),
                                 _incident(THREAD, "a-newer-alert"))
                self.assertEqual([call[:2] for call in self._calls()], [("GET", THREADS), ("GET", by_alert)])
                self.assertEqual(self._arm_lookups(), 1)

        self._route("GET", by_alert, (404, NOT_FOUND, "application/problem+json"))
        code, _, errors = self._run("show", "--incident-id", ALERT_RESOURCE_ID, group="incident")
        self.assertEqual(code, 3)
        self.assertIn(f"Incident '{ALERT_RESOURCE_ID}' wasn't found on the agent, as an incident ID or as an Azure "
                      "Monitor alert ID.", errors)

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

    def test_create_says_the_incident_may_have_been_opened_when_its_request_gets_no_clear_answer(self):
        # A gateway's 502 or 504 can come back after the agent got the request, and so can a request that gets no
        # answer, so running the CLI command again could open a second incident. A 503 says the agent's API didn't
        # take the request on.
        may = ("from the agent's API, so the incident may or may not have been opened. Before you run the CLI command "
               "again, check with 'az sre incident list --top 5' with the same agent options.")
        for answer, got in (((502, b"<html>Bad Gateway</html>", "text/html"), "502 (no details)"),
                            ((504, None), "504 (no details)"),
                            (ReadTimeout("Read timed out."), "no answer (Read timed out.)")):
            with self.subTest(got=got):
                self.requests.clear()
                self._route("POST", INCIDENTS, answer)
                code, output, errors = self._run("create", "--title", "Disk full", "--description", "web-1",
                                                 group="incident")
                self.assertEqual((code, output), (1, ""), errors)
                self.assertIn(f"The request that opens the incident got {got} {may}", errors)
                self.assertEqual([call[0] for call in self._calls()], ["POST"])
        self._route("POST", INCIDENTS, (503, b"<html>Service Unavailable</html>", "text/html"))
        code, _, errors = self._run("create", "--title", "Disk full", "--description", "web-1", group="incident")
        self.assertNotEqual(code, 0)
        self.assertIn("The agent's API isn't answering (503: no details).", errors)
        self.assertNotIn("may or may not", errors)

    def test_create_names_the_roles_that_can_open_an_incident(self):
        self._route("POST", INCIDENTS, (403, None))
        code, _, errors = self._run("create", "--title", "Disk full", "--description", "web-1", group="incident")
        self.assertNotEqual(code, 0)
        self.assertIn("SRE Agent Standard User or SRE Agent Administrator", errors)
        self.assertNotIn("SRE Agent Reader", errors)
        self.assertIn("--role user", errors)


if __name__ == "__main__":
    unittest.main()
