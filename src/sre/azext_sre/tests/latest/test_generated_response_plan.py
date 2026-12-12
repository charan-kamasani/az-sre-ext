"""Data-plane `sre response-plan preview`, run through the real Azure CLI with a fake network."""

import json
import unittest

from .test_generated_thread import NOT_FOUND, AgentApiTestCase

QUERY = "/api/v2/incidentManagement/incidents/query"
PLAN = "/api/v2/incidentManagement/incidentFilters/sev4-api"


def _incident(number, created):
    """An Azure Monitor incident as the query returns it, with a few of its fields."""
    return {"documentType": "AzMonitorIncident", "id": f"incident-{number}", "title": "tag-write-alert",
            "status": "new", "priority": "Sev4", "createdAt": created}


class ResponsePlanPreviewTests(AgentApiTestCase):

    def _run(self, *arguments, **kwargs):
        return super()._run(*arguments, group="response-plan", **kwargs)

    def _queries(self):
        return [json.loads(request.body) for request in self.requests if request.method == "POST"]

    def test_preview_sends_its_options_as_the_query(self):
        incidents = [_incident(1, "2026-12-01T00:00:00Z"), _incident(3, "2026-12-03T00:00:00Z"),
                     _incident(2, "2026-12-02T00:00:00Z")]
        self._route("POST", QUERY, (200, {"items": incidents, "totalCount": 3}))
        code, output, errors = self._run(
            "preview", "--priority", "Sev1", "Sev2", "--title-contains", "api", "--title-not-contains", "test",
            "--status", "new", "--days", "3", "--top", "2")
        self.assertEqual(code, 0, errors)
        # One incident more than --top shows whether more match; the newest come first.
        self.assertEqual(self._queries(), [{
            "Filter": {"priorities": ["Sev1", "Sev2"], "titleNotContains": ["test"], "titleContains": "api"},
            "DurationInDays": 3, "PageSize": 3, "PageNumber": 1, "Statuses": ["new"]}])
        self.assertEqual([incident["id"] for incident in json.loads(output)], ["incident-3", "incident-2"])
        self.assertIn("More incidents match than the 2 listed. Run the CLI command with a larger --top", errors)
        # The query needs a filter or keywords; an empty filter matches every incident, as a plan without criteria
        # does.
        self._invoke("preview")
        self.assertEqual(self._queries()[1], {"Filter": {}, "DurationInDays": 7, "PageSize": 51, "PageNumber": 1})

    def test_preview_keeps_the_incidents_that_contain_a_keyword_itself(self):
        # In a live check, the agent's query ignored Keywords whenever it had a Filter, which a preview always sends,
        # and without one it matched only the first keyword against the title. So the CLI keeps the incidents whose
        # title or description contains any keyword, ignoring case, from the largest page the query gives.
        incidents = [
            {**_incident(1, "2026-12-01T00:00:00Z"), "title": "Checkout latency", "description": "p95 over 2 s"},
            {**_incident(2, "2026-12-02T00:00:00Z"), "description": "Tag WRITES on the group"},
            {**_incident(3, "2026-12-03T00:00:00Z"), "title": "disk full", "description": None}]
        self._route("POST", QUERY, (200, {"items": incidents, "totalCount": 3}))
        code, output, errors = self._run("preview", "--priority", "Sev4", "--keywords", "CHECKOUT", "writes",
                                         "--top", "1")
        self.assertEqual(code, 0, errors)
        self.assertEqual(self._queries(), [{"Filter": {"priorities": ["Sev4"]}, "DurationInDays": 7,
                                            "PageSize": 5000, "PageNumber": 1}])
        # --top counts the incidents that match.
        self.assertEqual([incident["id"] for incident in json.loads(output)], ["incident-2"])
        self.assertIn("More incidents match than the 1 listed.", errors)
        self.assertNotIn("searched only", errors)
        # A full page means the window has incidents that the CLI couldn't search.
        self.requests.clear()
        many = [{**_incident(number, "2026-12-01T00:00:00Z"), "title": "disk full"} for number in range(5000)]
        self._route("POST", QUERY, (200, {"items": many[:4999] + incidents[:1], "totalCount": 5000}))
        code, output, errors = self._run("preview", "--keywords", "checkout")
        self.assertEqual(code, 0, errors)
        self.assertEqual([incident["id"] for incident in json.loads(output)], ["incident-1"])
        self.assertIn("The agent returned 5000 incidents from the last 7 days, the most it returns at once, so "
                      "--keywords searched only those. Narrow the preview with --days or the match options.", errors)

    def test_preview_of_a_saved_plan_sends_its_criteria(self):
        # A plan saved from the portal has "" or [] for the criteria it leaves empty, and settings the query refuses.
        properties = {
            "name": "sev4-api", "incidentPlatform": "AzMonitor", "handlingAgent": "meta_agent", "handlingAgents": None,
            "agentMode": "review", "isEnabled": True, "etag": "\"1\"", "createdAt": "2026-12-09T23:14:23Z",
            "mergeEnabled": False, "maxAutomatedInvestigationAttempts": 3, "priorities": ["Sev4"],
            "titleContains": "api", "titleContainsAll": ["checkout"], "impactedService": "", "incidentTypes": [],
            "alertId": "", "azMonitorFilterSettings": {"targetResource": "/subscriptions/x/resourcegroups/rg"}}
        self._route("GET", PLAN, (200, {"name": "sev4-api", "type": "IncidentFilter", "properties": properties}))
        self._route("POST", QUERY, (400, b"Unknown incident filter properties: titleContainsAll", "text/plain"),
                    (200, {"items": [], "totalCount": 0}))
        code, output, errors = self._run("preview", "--name", "sev4-api")
        self.assertEqual((code, json.loads(output)), (0, []), errors)
        # Like the portal's preview, it leaves out Azure Monitor's criteria, which the query doesn't apply, and a
        # criterion the query refuses, and says so.
        criteria = {"priorities": ["Sev4"], "titleContains": "api", "titleContainsAll": ["checkout"]}
        self.assertEqual([query["Filter"] for query in self._queries()],
                         [criteria, {"priorities": ["Sev4"], "titleContains": "api"}])
        self.assertIn("leaves out the plan's Azure Monitor criteria (targetResource)", errors)
        self.assertIn("The agent's incident query doesn't take the plan's titleContainsAll, so the preview leaves it "
                      "out", errors)

    def test_preview_of_a_saved_plan_takes_no_match_options(self):
        code, _, errors = self._run("preview", "--name", "sev4-api", "--priority", "Sev1")
        self.assertNotEqual(code, 0)
        self.assertIn("--name previews the saved plan with its own criteria, so it doesn't take the match options",
                      errors)
        self._route("GET", "/api/v2/incidentManagement/incidentFilters/nope", (404, NOT_FOUND,
                                                                               "application/problem+json"))
        code, _, errors = self._run("preview", "--name", "nope")
        self.assertEqual(code, 3)
        self.assertIn("Response plan 'nope' wasn't found on the agent. List its plans with 'az sre response-plan "
                      "list'.", errors)
        self.assertEqual([call[0] for call in self._calls()], ["GET"])

    def test_preview_refuses_a_plan_name_that_changes_the_route(self):
        # requests drops '.' and '..' path segments, so '--name .' would send GET .../incidentFilters/.
        for name in (".", "..", "a/b"):
            with self.subTest(name=name):
                code, _, errors = self._run("preview", "--name", name)
                self.assertNotEqual(code, 0)
                self.assertIn("isn't a valid response plan name", errors)
        self.assertEqual(self.requests, [])

    def test_preview_explains_the_500_an_agent_without_an_incident_platform_gives(self):
        self._route("POST", QUERY, (500, b"Failed to query incidents", "text/plain"))
        code, _, errors = self._run("preview")
        self.assertEqual(code, 1)
        self.assertIn("The agent couldn't query incidents (500: Failed to query incidents). It answers this way when "
                      "it has no incident platform.", errors)


if __name__ == "__main__":
    unittest.main()
