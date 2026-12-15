"""Data-plane `sre automation scheduled-task` CLI commands, run through the real Azure CLI with a fake network."""

import unittest

from requests.exceptions import ReadTimeout

from .test_generated_thread import EMPTY_ID, ENDPOINT, TARGET, THREAD, AgentApiTestCase


TASKS = "/api/v1/scheduledtasks"
TASK = "22222222-3333-4444-5555-666666666666"


class ScheduledTaskCommandTests(AgentApiTestCase):

    def _run(self, *arguments, **kwargs):
        return super()._run(*arguments, group="automation scheduled-task", **kwargs)

    def test_run_finds_the_task_by_name_and_prints_the_run(self):
        execution = {"executionTime": "2026-12-02T10:00:00Z", "threadId": THREAD, "success": True,
                     "executionMetadata": {"TaskId": TASK, "TaskName": "daily-digest", "ManualExecution": True},
                     "completed": False}
        self._route("GET", TASKS, (200, [{"id": EMPTY_ID, "name": "nightly"}, {"id": TASK, "name": "daily-digest"}]))
        self._route("POST", f"{TASKS}/{TASK}/execute",
                    (200, {"message": "Task execution initiated successfully", "execution": execution}))
        self.assertEqual(self._invoke("run", "--name", "Daily-Digest"), execution)
        self.assertEqual([call[:2] for call in self._calls()], [("GET", TASKS), ("POST", f"{TASKS}/{TASK}/execute")])
        self.assertEqual(self._arm_lookups(), 1)

    def test_a_name_matches_in_its_own_case_first_and_the_task_id_matches_too(self):
        # Two names that differ only in case, and two the same. The API gives IDs in lower case.
        ids = ("0000000a-0000-4000-8000-00000000000a", "0000000b-0000-4000-8000-00000000000b",
               "0000000c-0000-4000-8000-00000000000c", "0000000d-0000-4000-8000-00000000000d")
        tasks = [{"id": ids[0], "name": "Digest"}, {"id": ids[1], "name": "digest"},
                 {"id": ids[2], "name": "nightly"}, {"id": ids[3], "name": "nightly"}]
        self._route("GET", TASKS, (200, tasks))
        for task_id in ids:
            self._route("GET", f"{TASKS}/{task_id}/executions", (200, []))
        for given, task_id in (("digest", ids[1]), (ids[1].upper(), ids[1]), (ids[3], ids[3])):
            with self.subTest(given=given):
                self.requests.clear()
                self._invoke("list-runs", "--name", given)
                self.assertEqual(self._calls()[-1][:2], ("GET", f"{TASKS}/{task_id}/executions"))
        # Without a single match, the error lists the IDs, which --name takes.
        for given, matched in (("DIGEST", ids[:2]), ("nightly", ids[2:])):
            with self.subTest(given=given):
                self.requests.clear()
                code, _, errors = self._run("list-runs", "--name", given)
                self.assertNotEqual(code, 0)
                self.assertIn(f"The agent has 2 scheduled tasks named '{given}', so the CLI can't tell which one you "
                              f"mean. Pass the ID of the one you mean as --name: {matched[0]}, {matched[1]}.", errors)
                self.assertEqual([call[:2] for call in self._calls()], [("GET", TASKS)])

    def test_run_says_the_run_may_have_started_when_its_request_gets_no_clear_answer(self):
        # A gateway's 502 or 504 can come back after the agent got the request, and so can a request that gets no
        # answer, so running the CLI command again could start a second run.
        may = ("from the agent's API, so the run may or may not have started. Before you run the CLI command again, "
               "check with 'az sre automation scheduled-task list-runs' with the same --name and agent options.")
        self._route("GET", TASKS, (200, [{"id": TASK, "name": "daily-digest"}]))
        for answer, got in (((502, None), "502 (no details)"), ((504, None), "504 (no details)"),
                            (ReadTimeout("Read timed out."), "no answer (Read timed out.)")):
            with self.subTest(got=got):
                self.requests.clear()
                self._route("POST", f"{TASKS}/{TASK}/execute", answer)
                code, output, errors = self._run("run", "--name", "daily-digest")
                self.assertEqual((code, output), (1, ""), errors)
                self.assertIn(f"The request that runs the task got {got} {may}", errors)
                self.assertEqual([call[:2] for call in self._calls()],
                                 [("GET", TASKS), ("POST", f"{TASKS}/{TASK}/execute")])

        # The task's lookup comes before the request. When it gets no answer, nothing was sent to run the task, so
        # the error doesn't say the run may have started.
        self.requests.clear()
        self._route("GET", TASKS, ReadTimeout("Read timed out."))
        code, _, errors = self._run("run", "--name", "daily-digest")
        self.assertEqual(code, 1, errors)
        self.assertIn("Read timed out.", errors)
        self.assertNotIn("may or may not", errors)
        self.assertNotIn("POST", [call[0] for call in self._calls()])

    def test_list_runs_fails_for_a_task_name_that_isnt_found(self):
        # The service lists no runs for a task ID it doesn't know, rather than saying the task doesn't exist.
        runs = [{"executionTime": "2026-12-02T10:00:00Z", "threadId": THREAD, "success": True, "completed": True}]
        self._route("GET", TASKS, (200, [{"id": TASK, "name": "daily-digest"}]))
        self._route("GET", f"{TASKS}/{TASK}/executions", (200, runs))
        self.assertEqual(self._invoke("list-runs", "-n", "daily-digest"), runs)

        for target, hint in ((TARGET, "'az sre automation scheduled-task list'"),
                             (("--agent-url", ENDPOINT), "Check the name with the agent's owner")):
            with self.subTest(target=target[0]):
                self.requests.clear()
                code, _, errors = self._run("list-runs", "-n", "weekly", target=target)
                self.assertEqual(code, 3)
                self.assertIn("Scheduled task 'weekly' wasn't found on the agent.", errors)
                self.assertIn(hint, errors)
                self.assertEqual([call[:2] for call in self._calls()], [("GET", TASKS)])

    def test_run_and_list_runs_name_the_roles_that_can_run_them(self):
        for command, refused in (("run", ("GET", TASKS)), ("list-runs", ("GET", TASKS)),
                                 ("run", ("POST", f"{TASKS}/{TASK}/execute"))):
            with self.subTest(command=command, refused=refused[0]):
                self.routes = {("GET", TASKS): [(200, [{"id": TASK, "name": "daily-digest"}])]}
                self._route(*refused, (403, None))
                code, _, errors = self._run(command, "-n", "daily-digest")
                self.assertNotEqual(code, 0)
                self.assertIn("SRE Agent Standard User or SRE Agent Administrator", errors)
                self.assertNotIn("SRE Agent Reader", errors)
                self.assertNotIn("SRE Agent Author", errors)
                self.assertIn("--role user", errors)


if __name__ == "__main__":
    unittest.main()
