"""Data-plane `sre approval` CLI commands, run through the real Azure CLI with a fake network."""

import base64
import json
import unittest
from unittest.mock import patch

import requests

from azext_sre import data_plane

from . import test_generated_thread
from .test_generated_thread import (
    CALLER, MESSAGES, NOT_FOUND, THREAD, THREADS, AgentApiTestCase, _message, _tool_approval, no_answer)

OTHER_THREAD = "22222222-3333-4444-5555-666666666666"
QUIET_THREAD = "44444444-5555-6666-7777-888888888888"
COMMAND = "0aaafbae-044e-139b-d0fd-298e78a19e7e"
SECOND_COMMAND = "128bfc4b-fc41-7997-33e3-a04cf390c699"
ARM = "https://management.core.windows.net/.default"
NEEDS_ATTENTION = f"{THREADS}/needsAttention"
OBO_SCOPE = "/api/v1/agentIdentity/oboScope"
APPROVE = ("approve", "-t", THREAD, "--approval-id", COMMAND)


def _execution(execution_id, status, command, **fields):
    """An agent command as a message holds it, with the fields a live run's had."""
    return {"id": execution_id, "command": command, "description": "Updating Azure resource", "status": status,
            "output": None, "error": None, "createdTimestamp": "2026-11-30T16:54:39.0797665Z",
            "startedTimestamp": None, "completedTimestamp": None, "executedBy": None, "requiredScopes": None,
            "callerContext": {"managementAuthority": {"userPrincipalName": "someone@example.com"}}, **fields}


def _listed(thread_id, kind, execution):
    """The item 'approval list' prints for an agent command."""
    names = ("id", "status", "command", "description", "requiredScopes", "createdTimestamp")
    return {"threadId": thread_id, "kind": "agentCommand", **{name: execution[name] for name in names},
            "executionType": kind, "toolName": None}


def _see_status(approval_id=COMMAND):
    return (f"'az sre approval show --thread-id {THREAD} --approval-id {approval_id}' with the same agent options shows "
            "its status.")


TOOL_APPROVAL = "77777777-8888-4999-aaaa-bbbbbbbbbbbb"
DECISION = f"/api/v1/approvals/{THREAD}/{TOOL_APPROVAL}/decision"
TAG_WRITE = "az tag update --resource-id /subscriptions/x/resourceGroups/rg --operation Merge --tags a=1"
# The agent command the agent starts for an approved tool call, and the agent context both name.
STARTED = "88888888-9999-4aaa-bbbb-cccccccccccc"
STARTED_STATUS = f"/api/v1/azCliExecution/{THREAD}/{STARTED}/status"
CONTEXT = "99999999-aaaa-4bbb-8ccc-dddddddddddd"


def _tool_record(status, **fields):
    """A tool approval as a message holds it, with the fields a live run's had."""
    return {"id": TOOL_APPROVAL, "threadId": THREAD, "description": "Permission rule requires approval for this tool.",
            "status": status, "createdTimestamp": "2026-12-09T23:06:09.5649013Z", "decisionTimestamp": None,
            "oboTokenScope": ARM, "decisionUser": None, "approveScope": "none", "command": TAG_WRITE,
            "agentContextId": CONTEXT, "toolCallId": None,
            "promotionPattern": "RunAzCliWriteCommands(*az tag *)",
            "display": {"toolName": "RunAzCliWriteCommands", "parameters": [{"name": "command", "value": TAG_WRITE}]},
            "perInvocationApproval": False, **fields}


def _tool_call_messages(*approvals, state="PendingApproval", then=()):
    """The thread's messages: the user's, each tool approval's, then each agent command in then."""
    return 200, {"value": [_message("User", "Tag it"), *(_message("SREAgent", "", approval=approval)
                                                          for approval in approvals),
                           *(_message("SREAgent", "", azCliExecution=execution) for execution in then)],
                 "state": state}


def _started(status="Running", command=TAG_WRITE, **fields):
    """The agent command that the agent started for an approved tool call, as in a live check: with the call's command
    field and agentContextId, and a toolCallId of its own."""
    return _execution(STARTED, status, command, **{"agentContextId": CONTEXT, "toolCallId": "call_1", **fields})


def _messages_of(thread_id):
    return f"{THREADS}/{thread_id}/messages"


def _command_route(verb, kind="azCliExecution"):
    return f"/api/v1/{kind}/{THREAD}/{COMMAND}/{verb}"


class ApprovalCommandTests(AgentApiTestCase):

    def _waiting(self, execution, kind="azCliExecution"):
        """The thread's messages, ending with the agent's message that holds the agent command."""
        self._route("GET", MESSAGES, (200, {"value": [_message("User", "Tag it"), _message("SREAgent", "", **{
            kind: execution})], "state": "PendingApproval"}))

    def _post(self):
        return next(request for request in self.requests if request.method == "POST")

    def _read_timeouts(self):
        """The read timeout of the decision's request, and of the request before it, which keeps azure-core's."""
        post = self.requests.index(self._post())
        return self.timeouts[post][1], self.timeouts[post - 1][1]

    def test_list_reads_each_thread_that_waits_for_an_approval(self):
        pending = _execution(COMMAND, "Pending", "az group update -n rg --set tags.a=1")
        authorizing = _execution(SECOND_COMMAND, "PendingAuthorization", "kubectl rollout restart deployment/web",
                                 requiredScopes=ARM)
        cancelled = _execution("55555555-6666-7777-8888-999999999999", "Cancelled", "az group delete -n rg")
        self._route("GET", NEEDS_ATTENTION, (200, {"value": [
            {"threadId": THREAD, "pendingOn": "Approval, CliExecution", "executionId": COMMAND,
             "executionType": "azCliExecution"},
            {"threadId": OTHER_THREAD, "pendingOn": "Question"},
            {"threadId": QUIET_THREAD, "pendingOn": "Approval"}]}))
        self._route("GET", _messages_of(THREAD), (200, {"value": [], "state": "PendingApproval"}), (200, {"value": [
            _message("SREAgent", "", azCliExecution=cancelled), _message("User", "Tag it"),
            _message("SREAgent", "", azCliExecution=pending), _message("SREAgent", "", kubectlExecution=authorizing)],
            "state": "PendingApproval"}))
        self._route("GET", _messages_of(QUIET_THREAD), (200, {"value": [], "state": "PendingApproval"}),
                    (200, {"value": [_message("User", "Open port 22"), _tool_approval("RestartContainerApp")],
                           "state": "PendingApproval"}))
        code, output, errors = self._run("list", group="approval")
        self.assertEqual(code, 0, errors)
        # A tool call is listed with its tool and parameters, as there's no command field.
        tool_call = {"threadId": QUIET_THREAD, "id": "44444444-5555-4666-8777-888888888888", "kind": "toolCall",
                     "status": "Pending", "command": "RestartContainerApp(revisionName=ca-api--0000001)",
                     "description": "Tool 'RestartContainerApp' requires approval before execution.",
                     "requiredScopes": None, "createdTimestamp": None, "executionType": None,
                     "toolName": "RestartContainerApp"}
        self.assertEqual(json.loads(output), [_listed(THREAD, "azCliExecution", pending),
                                              _listed(THREAD, "kubectlExecution", authorizing), tool_call])
        self.assertNotIn("SRE Agent portal", errors)
        # The thread waiting for an answer to the agent's question isn't read.
        self.assertEqual([call[1] for call in self._calls()], [
            NEEDS_ATTENTION, _messages_of(THREAD), _messages_of(THREAD), _messages_of(QUIET_THREAD),
            _messages_of(QUIET_THREAD)])

        # Azure CLI's default table leaves out a field named id, which is the ID 'approve' and 'reject' take.
        self.assertEqual(self._table("list", group="approval"), (
            ["ThreadId", "ApprovalId", "Kind", "Status", "Command", "Description"], [
                {"ThreadId": THREAD, "ApprovalId": COMMAND, "Kind": "agentCommand", "Status": "Pending",
                 "Command": "az group update -n rg --set tags.a=1", "Description": "Updating Azure resource"},
                {"ThreadId": THREAD, "ApprovalId": SECOND_COMMAND, "Kind": "agentCommand",
                 "Status": "PendingAuthorization", "Command": "kubectl rollout restart deployment/web",
                 "Description": "Updating Azure resource"},
                {"ThreadId": QUIET_THREAD, "ApprovalId": "44444444-5555-4666-8777-888888888888", "Kind": "toolCall",
                 "Status": "Pending", "Command": "RestartContainerApp(revisionName=ca-api--0000001)",
                 "Description": "Tool 'RestartContainerApp' requires approval before execution."}]))

    def test_list_of_one_thread_doesnt_warn_while_an_approved_command_runs_or_just_ran(self):
        # The thread can still read PendingApproval while an approved agent command runs, and for a moment after it
        # has run.
        for status in ("Running", "Completed"):
            with self.subTest(status=status):
                approved = _execution(COMMAND, status, "az group update -n rg --set tags.a=1")
                self._route("GET", MESSAGES, (200, {"value": [], "state": "PendingApproval"}), (200, {"value": [
                    _message("SREAgent", "", azCliExecution=approved), _tool_approval("RestartContainerApp", "Approved")],
                    "state": "PendingApproval"}))
                self.requests.clear()
                code, output, errors = self._run("list", "--thread-id", THREAD, group="approval")
                self.assertEqual(code, 0, errors)
                self.assertEqual(json.loads(output), [])
                self.assertNotIn("tool approval", errors)
                self.assertEqual([call[1] for call in self._calls()], [MESSAGES, MESSAGES])

    def test_list_of_one_thread_lists_a_waiting_command_whatever_the_threads_state(self):
        # approve takes an agent command waiting for a decision whatever the thread's state, so the list shows it too.
        authorizing = _execution(COMMAND, "PendingAuthorization", "az group update -n rg --set tags.a=2",
                                 requiredScopes=ARM)
        self._route("GET", MESSAGES, (200, {"value": [], "state": "Idle"}),
                    (200, {"value": [_message("SREAgent", "", azCliExecution=authorizing)], "state": "Idle"}))
        code, output, errors = self._run("list", "--thread-id", THREAD, group="approval")
        self.assertEqual(code, 0, errors)
        self.assertEqual(json.loads(output), [_listed(THREAD, "azCliExecution", authorizing)])

    def test_list_table_shortens_each_command(self):
        # Each value in the Command column is 60 characters at most: the agent command's first line, with
        # characters that aren't printable escaped, and '...' when there's more.
        commands = {
            COMMAND: ("az network nsg rule create -g rg --nsg-name web-nsg -n deny-5432 --priority 100 --access Deny",
                      "az network nsg rule create -g rg --nsg-name web-nsg -n de..."),
            SECOND_COMMAND: ("kubectl apply -f - <<'EOF'\napiVersion: v1\nkind: ConfigMap\nEOF",
                             "kubectl apply -f - <<'EOF'..."),
            "55555555-6666-7777-8888-999999999999": ("az group update -n rg\x1b[2K --set tags.a=1",
                                                     "az group update -n rg\\x1b[2K --set tags.a=1"),
        }
        self._route("GET", MESSAGES, (200, {"value": [], "state": "PendingApproval"}), (200, {"value": [
            _message("SREAgent", "", azCliExecution=_execution(approval_id, "Pending", command))
            for approval_id, (command, _) in commands.items()], "state": "PendingApproval"}))
        _, rows = self._table("list", "--thread-id", THREAD, group="approval")
        self.assertEqual({row["ApprovalId"]: row["Command"] for row in rows},
                         {approval_id: shown for approval_id, (_, shown) in commands.items()})

    def test_approve_asks_first_then_waits_while_the_agents_identity_runs_the_command(self):
        command = "az group update -n rg --set tags.a=1"
        self._waiting(_execution(COMMAND, "Pending", command))
        self._route("POST", _command_route("action"), (200, {"status": "Running"}))
        done = {"id": COMMAND, "status": "Completed", "command": command, "output": "{}", "error": None}
        self._route("GET", _command_route("status"), (200, {"id": COMMAND, "status": "Running"}), (200, done))

        with patch("knack.prompting.prompt_y_n", return_value=False) as prompt:
            code, _, errors = self._run(*APPROVE, group="approval")
        self.assertNotEqual(code, 0)
        self.assertIn("Operation cancelled", errors)
        self.assertIn(f"The agent is waiting for approval to run this agent command in thread '{THREAD}': {command}. "
                      "Approving runs it with the agent's own identity. Approve it?", prompt.call_args.args[0])
        # Without a terminal, the error names the agent command it didn't ask about.
        for unanswered in no_answer():
            with self.subTest(unanswered=unanswered.attribute):
                with unanswered:
                    code, _, errors = self._run(*APPROVE, group="approval")
                self.assertNotEqual(code, 0)
                self.assertIn("Unable to prompt for confirmation as no tty available. The agent is waiting for "
                              f"approval to run this agent command in thread '{THREAD}': {command}. Approving runs "
                              "it with the agent's own identity. To approve it without the question, use --yes.",
                              errors)
                self.assertNotIn("POST", [call[0] for call in self._calls()])

        self.requests.clear()
        self.timeouts.clear()
        with patch("knack.prompting.prompt_y_n", return_value=True):
            self.assertEqual(self._invoke(*APPROVE, group="approval"), done)
        self.assertEqual([call[:2] for call in self._calls()], [
            ("GET", MESSAGES), ("POST", _command_route("action")), ("GET", _command_route("status")),
            ("GET", _command_route("status"))])
        self.assertEqual(json.loads(self._post().body), {"action": "run", "user": CALLER})
        self.assertNotIn("x-sreagent-obo-scope", self._post().headers)
        # The agent answers a run with its own identity at once, so the decision keeps azure-core's read timeout.
        post, before = self._read_timeouts()
        self.assertEqual(post, before)
        self.sleep.assert_called_once_with(1)
        self.assertEqual(self._arm_lookups(), 1)

        self.requests.clear()
        with patch("knack.prompting.prompt_y_n") as prompt:
            self._invoke(*APPROVE, "--yes", group="approval")
        prompt.assert_not_called()

    def test_approve_shows_hidden_characters_in_the_agents_text_escaped(self):
        # On a terminal, the carriage return and the escape sequence would erase the start of the line, so the line
        # would show only the text after them, not the agent command that runs.
        command = "az group delete -n prod --yes #\r\x1b[2Kaz group show -n prod \u202eon\n tag=caf\u00e9"
        shown = "az group delete -n prod --yes #\\r\\x1b[2Kaz group show -n prod \\u202eon\\n tag=caf\u00e9"
        note = "The agent command contains invisible or control characters, shown as escapes."
        self._waiting(_execution(COMMAND, "Pending", command))
        with patch("knack.prompting.prompt_y_n", return_value=False) as prompt:
            self._run(*APPROVE, group="approval")
        self.assertIn(f"in thread '{THREAD}': {shown}. {note} Approving runs it with the agent's own identity.",
                      prompt.call_args.args[0])
        self._waiting(_execution(COMMAND, "PendingAuthorization", command, requiredScopes=f"{ARM}\r\x1b[2K"))
        self._route("GET", OBO_SCOPE, (200, {"scope": None}))
        with patch("knack.prompting.prompt_y_n", return_value=False) as prompt:
            self._run(*APPROVE, group="approval")
        self.assertIn(f"in thread '{THREAD}': {shown}. {note} Approving runs it once with your own Azure permissions, "
                      f"for {ARM}\\r\\x1b[2K. Approve it?", prompt.call_args.args[0])
        _, _, errors = self._run(*APPROVE, "--yes", group="approval")
        self.assertIn(f"would run with your own Azure permissions, for {ARM}\\r\\x1b[2K, because", errors)
        self.assertNotIn("POST", [call[0] for call in self._calls()])

    def test_approve_errors_show_hidden_characters_in_the_agents_text_escaped(self):
        self._waiting(_execution(COMMAND, "Pending", "az group update -n rg --set tags.a=1"))
        self._route("POST", _command_route("action"), (200, {"status": "Running"}))
        for result, said in (
                ({"status": "PendingAuthorization", "requiredScopes": f"{ARM}\x1b[2K"},
                 f"permissions, for {ARM}\\x1b[2K: 'az sre approval approve"),
                ({"status": "Failed", "error": "Forbidden\r\x1b[2KDone\n\tby policy"},
                 "ended with status Failed: Forbidden\\r\\x1b[2KDone\n\tby policy")):
            with self.subTest(status=result["status"]):
                self._route("GET", _command_route("status"), (200, {"id": COMMAND, **result}))
                _, _, errors = self._run(*APPROVE, "--yes", group="approval")
                self.assertIn(said, errors)

    def test_approve_runs_a_command_waiting_for_authorization_with_your_permissions(self):
        command = "az group update -n rg --set tags.a=2"
        self._waiting(_execution(COMMAND, "PendingAuthorization", command, requiredScopes=ARM))
        # Approving with your permissions answers once the agent command has run, still saying Running.
        self._route("POST", _command_route("action"), (200, {"status": "Running", "completedTimestamp": "now"}))
        self._route("GET", _command_route("status"), (200, {"id": COMMAND, "status": "Completed"}))
        # Without an oboScope, the agent command's requiredScopes; with one, the oboScope, here another downstream
        # API's.
        log_analytics = "https://api.loganalytics.io/.default"
        for obo_scope, scope in ((None, ARM), (log_analytics, log_analytics)):
            with self.subTest(obo_scope=obo_scope):
                self.requests.clear()
                self.timeouts.clear()
                self._route("GET", OBO_SCOPE, (200, {"scope": obo_scope}))
                with patch("knack.prompting.prompt_y_n", return_value=True) as prompt:
                    self.assertEqual(self._invoke(*APPROVE, group="approval"), {"id": COMMAND, "status": "Completed"})
                self.assertIn(f"The agent's own identity can't run this agent command in thread '{THREAD}': {command}. "
                              f"Approving runs it once with your own Azure permissions, for {scope}. Approve it?",
                              prompt.call_args.args[0])
                post = self.requests.index(self._post())
                self.assertEqual(self.requests[post].headers["x-sreagent-obo-scope"], scope)
                self.assertEqual(self.timeouts[post][1], 600)
                self.assertEqual(json.loads(self.requests[post].body), {"action": "run", "user": CALLER})

    def test_approve_with_your_permissions_needs_their_scope_and_the_administrator_role(self):
        self._waiting(_execution(COMMAND, "PendingAuthorization", "az group update -n rg --set tags.a=2"))
        self._route("GET", OBO_SCOPE, (200, {"scope": None}))
        code, _, errors = self._run(*APPROVE, "--yes", group="approval")
        self.assertNotEqual(code, 0)
        self.assertIn(f"The agent didn't name the permission that agent command '{COMMAND}' needs, so the CLI can't "
                      "approve it with yours. Approve it in the SRE Agent portal.", errors)

        # Only an Administrator can read the scope, and the error names that role, not the roles that read threads.
        self._route("GET", OBO_SCOPE, (403, None))
        code, _, errors = self._run(*APPROVE, "--yes", group="approval")
        self.assertNotEqual(code, 0)
        self.assertIn("This CLI command needs the SRE Agent Administrator role on the agent.", errors)
        self.assertNotIn("POST", [call[0] for call in self._calls()])

    def test_use_my_permissions_approves_with_your_permissions_without_asking(self):
        self._waiting(_execution(COMMAND, "PendingAuthorization", "az group update -n rg --set tags.a=2",
                                 requiredScopes=ARM))
        self._route("GET", OBO_SCOPE, (200, {"scope": None}))
        self._route("POST", _command_route("action"), (200, {"status": "Running"}))
        self._route("GET", _command_route("status"), (200, {"id": COMMAND, "status": "Completed"}))
        why = (f"Agent command '{COMMAND}' in thread '{THREAD}' would run with your own Azure permissions, for {ARM}, "
               "because the agent's own identity can't run it.")
        with patch("knack.prompting.prompt_y_n") as prompt:
            code, _, errors = self._run(*APPROVE, "--yes", group="approval")
        self.assertNotEqual(code, 0)
        self.assertIn(f"{why} --yes alone doesn't approve that: add --use-my-permissions, or leave out --yes to be "
                      "asked first.", errors)
        prompt.assert_not_called()
        with patch("knack.prompting.prompt_y_n", return_value=False) as prompt:
            code, _, errors = self._run(*APPROVE, group="approval")
        self.assertNotEqual(code, 0)
        self.assertIn("Operation cancelled", errors)
        self.assertIn(f"Approving runs it once with your own Azure permissions, for {ARM}. Approve it?",
                      prompt.call_args.args[0])
        for unanswered in no_answer():
            with self.subTest(unanswered=unanswered.attribute):
                with unanswered:
                    code, _, errors = self._run(*APPROVE, group="approval")
                self.assertNotEqual(code, 0)
                self.assertIn(f"Unable to prompt for confirmation as no tty available. {why} To approve it without "
                              "the question, use --use-my-permissions.", errors)
                self.assertNotIn("POST", [call[0] for call in self._calls()])

        for flags in (("--use-my-permissions",), ("--yes", "--use-my-permissions")):
            with self.subTest(flags=flags):
                self.requests.clear()
                with patch("knack.prompting.prompt_y_n") as prompt:
                    self.assertEqual(self._invoke(*APPROVE, *flags, group="approval"),
                                     {"id": COMMAND, "status": "Completed"})
                prompt.assert_not_called()
                self.assertEqual(self._post().headers["x-sreagent-obo-scope"], ARM)

    def test_use_my_permissions_doesnt_apply_to_a_command_the_agents_identity_runs(self):
        self._waiting(_execution(COMMAND, "Pending", "az group update -n rg --set tags.a=1"))
        with patch("knack.prompting.prompt_y_n", return_value=False) as prompt:
            code, _, errors = self._run(*APPROVE, "--use-my-permissions", group="approval")
        self.assertNotEqual(code, 0)
        self.assertIn("Approving runs it with the agent's own identity. Approve it?", prompt.call_args.args[0])
        self.assertIn("--use-my-permissions applies only to an agent command waiting for authorization. Approving "
                      f"agent command '{COMMAND}' runs it with the agent's own identity.", errors)
        self.assertNotIn("POST", [call[0] for call in self._calls()])

    def test_approve_fails_and_says_how_to_go_on_when_the_command_waits_again(self):
        self._waiting(_execution(COMMAND, "Pending", "az group update -n rg --set tags.a=1"))
        self._route("POST", _command_route("action"), (200, {"status": "Running"}))
        self._route("GET", _command_route("status"),
                    (200, {"id": COMMAND, "status": "PendingAuthorization", "requiredScopes": ARM}))
        code, output, errors = self._run(*APPROVE, "--yes", group="approval")
        self.assertEqual(code, 1, errors)
        self.assertEqual(output, "")
        self.assertIn(f"Approved agent command '{COMMAND}' in thread '{THREAD}', but the agent's own identity couldn't run "
                      "it, so it waits for authorization (PendingAuthorization). Approving it with --use-my-permissions "
                      f"runs it once with your own Azure permissions, for {ARM}: 'az sre approval approve --thread-id "
                      f"{THREAD} --approval-id {COMMAND} --use-my-permissions' with the same agent options.", errors)

    def test_approve_with_your_permissions_says_when_the_agent_cant_get_them(self):
        # Answers like the service's to the decision with the scope header: the 200 as a live run got it for a scope
        # list with a registry's scope, the 401 as a lab run got it for one with the agent API's own scope, and a 400
        # with Entra ID's AADSTS error, whose message a lab run got for a registry's scope sent alone by hand. The
        # 400's JSON shape is assumed.
        self._use_a_fake_clock()
        scopes = f"https://management.azure.com/.default,{ARM},https://containerregistry.azure.net/.default"
        self._waiting(_execution(COMMAND, "PendingAuthorization", "az acr repository show -n acr --repository web",
                                 requiredScopes=scopes))
        self._route("GET", OBO_SCOPE, (200, {"scope": None}))
        self._route("GET", _command_route("status"),
                    (200, {"id": COMMAND, "status": "PendingAuthorization", "requiredScopes": scopes}))
        entra = {"error": {
            "code": "invalid_request", "message": "AADSTS65002: Consent between first party application "
            "'00000000-0000-4000-8000-0000000000a1' and first party resource '00000000-0000-4000-8000-0000000000b2' "
            "must be configured via preauthorization. Trace ID: 0a1b2c3d Correlation ID: 4e5f6a7b",
            "target": "https://containerregistry.azure.net/.default",
            "additionalInfo": [{"type": "EntraError", "info": {"errorCodes": [65002]}}]}}
        unauthorized = {"type": "https://tools.ietf.org/html/rfc9110#section-15.5.2", "title": "Unauthorized",
                        "status": 401, "traceId": "00-0123456789abcdef0123456789abcdef-0123456789abcdef-00"}
        for answer, said in (
                ((200, {"status": "PendingAuthorization", "reason": "additional-scope-required"}),
                 "(PendingAuthorization: additional-scope-required)"),
                ((401, unauthorized, "application/problem+json"), "(401: Unauthorized)"),
                ((400, entra), "(400: invalid_request: AADSTS65002: Consent between first party application "
                               "'00000000-0000-4000-8000-0000000000a1' and first party resource "
                               "'00000000-0000-4000-8000-0000000000b2' must be configured via preauthorization.)")):
            with self.subTest(said=said):
                self.requests.clear()
                self._route("POST", _command_route("action"), answer)
                code, output, errors = self._run(*APPROVE, "--use-my-permissions", group="approval")
                self.assertEqual(code, 1, errors)
                self.assertEqual(output, "")
                self.assertIn(f"The agent couldn't run agent command '{COMMAND}' in thread '{THREAD}' with your "
                              f"permissions {said}: it needs permissions for {scopes} that the agent couldn't get with "
                              "your sign-in, so approving it again won't help. Reject it with 'az sre approval reject "
                              f"--thread-id {THREAD} --approval-id {COMMAND}' with the same agent options, or give the "
                              "agent's own identity the permission the agent command needs.", errors)
                self.assertNotIn("az login", errors)
                self.assertEqual([call[0] for call in self._calls()].count("POST"), 1)
                # The answer itself says so, so approve doesn't wait for the status to move.
                self.sleep.assert_not_called()

        # Without the scope header, a 401 is about the caller's sign-in.
        self._waiting(_execution(COMMAND, "Pending", "az group update -n rg --set tags.a=1"))
        self._route("POST", _command_route("action"), (401, unauthorized, "application/problem+json"))
        code, _, errors = self._run(*APPROVE, "--yes", group="approval")
        self.assertEqual(code, 1, errors)
        self.assertIn("The agent's API didn't accept your sign-in (401). Run 'az login' and try again.", errors)

    def test_approve_with_your_permissions_reads_again_a_status_that_lags_behind_the_answer(self):
        # In case a read right after the answer still gives the status from before the decision, which no run saw:
        # that isn't the agent saying the agent command didn't run with your permissions, which only an answer of
        # PendingAuthorization says.
        self._waiting(_execution(COMMAND, "PendingAuthorization", "az group update -n rg --set tags.a=2",
                                 requiredScopes=ARM))
        self._route("GET", OBO_SCOPE, (200, {"scope": None}))
        self._route("POST", _command_route("action"), (200, {"status": "Running", "completedTimestamp": "now"}))
        self._use_a_fake_clock()
        self._route("GET", _command_route("status"), (200, {"id": COMMAND, "status": "PendingAuthorization"}),
                    (200, {"id": COMMAND, "status": "Completed"}))
        self.assertEqual(self._invoke(*APPROVE, "--use-my-permissions", group="approval"),
                         {"id": COMMAND, "status": "Completed"})

        # When the status doesn't move for 60 seconds, approve fails with the status it last saw.
        self._route("GET", _command_route("status"), (200, {"id": COMMAND, "status": "PendingAuthorization"}))
        code, output, errors = self._run(*APPROVE, "--use-my-permissions", group="approval")
        self.assertEqual((code, output), (1, ""), errors)
        self.assertIn(f"Approved agent command '{COMMAND}' in thread '{THREAD}', but the agent command was still "
                      "PendingAuthorization after 60 seconds.", errors)
        self.assertNotIn("won't help", errors)

    def test_approve_fails_when_the_command_ends_without_completing(self):
        self._waiting(_execution(COMMAND, "Pending", "az group update -n rg --set tags.a=1"))
        self._route("POST", _command_route("action"), (200, {"status": "Running"}))
        # A status the CLI doesn't know means the agent command didn't complete either.
        for status, error, ended in (
                ("Failed", "ERROR: (AuthorizationFailed) The client can't write tags.\n",
                 "Failed: ERROR: (AuthorizationFailed) The client can't write tags."),
                ("Cancelled", None, "Cancelled."),
                ("Unheard-of", "Gave up", "Unheard-of: Gave up.")):
            with self.subTest(status=status):
                self._route("GET", _command_route("status"), (200, {"id": COMMAND, "status": "Running"}),
                            (200, {"id": COMMAND, "status": status, "error": error}))
                code, output, errors = self._run(*APPROVE, "--yes", group="approval")
                self.assertEqual(code, 1, errors)
                self.assertEqual(output, "")
                self.assertIn(f"Approved agent command '{COMMAND}' in thread '{THREAD}', but the agent command ended "
                              f"with status {ended} {_see_status()}", errors)
                self.assertNotIn("checking on the agent command failed", errors)

    def test_reject_cancels_without_asking(self):
        self._waiting(_execution(COMMAND, "PendingAuthorization", "kubectl delete pod web-1", requiredScopes=ARM),
                      kind="kubectlExecution")
        # An answer shaped like the one a live run's rejection got.
        answer = {"status": "Cancelled", "cancelledBy": "Someone <someone@example.com>", "cancelledById": CALLER,
                  "cancelledTimestamp": "2026-11-30T16:55:20.1714908Z"}
        self._route("POST", _command_route("action", "kubectlExecution"), (200, answer))
        # A read of the agent command's status that lags behind the rejection would still give the status before it.
        self._route("GET", _command_route("status", "kubectlExecution"),
                    (200, {"id": COMMAND, "status": "PendingAuthorization"}))
        with patch("knack.prompting.prompt_y_n") as prompt:
            self.assertEqual(self._invoke("reject", "-t", THREAD, "--approval-id", COMMAND, group="approval"), answer)
        prompt.assert_not_called()
        self.assertEqual(json.loads(self._post().body), {"action": "cancel", "user": CALLER})
        self.assertEqual([call[:2] for call in self._calls()], [
            ("GET", MESSAGES), ("POST", _command_route("action", "kubectlExecution"))])
        # The agent answers a rejection at once, so it keeps azure-core's read timeout.
        post, before = self._read_timeouts()
        self.assertEqual(post, before)

    def test_reject_fails_unless_the_command_is_then_cancelled(self):
        self._waiting(_execution(COMMAND, "Pending", "kubectl delete pod web-1"), kind="kubectlExecution")
        reject = ("reject", "-t", THREAD, "--approval-id", COMMAND)
        action_route = _command_route("action", "kubectlExecution")
        status_route = _command_route("status", "kubectlExecution")
        not_cancelled = (f"Rejected agent command '{COMMAND}' in thread '{THREAD}', but the agent command's status is "
                         f"Running, not Cancelled, so the rejection hasn't taken effect. {_see_status()}")
        # The answer's status decides, without a read of the agent command's status.
        self._route("POST", action_route, (200, {"status": "Running"}))
        self._route("GET", status_route, (200, {"id": COMMAND, "status": "Cancelled"}))
        code, output, errors = self._run(*reject, group="approval")
        self.assertEqual((code, output), (1, ""), errors)
        self.assertIn(not_cancelled, errors)
        self.assertNotIn(status_route, [call[1] for call in self._calls()])

        # Without a status in the answer, the agent command's status decides, read for its kind, and reject prints it.
        # A read that still gives the status from before the rejection is read again.
        self._route("POST", action_route, (200, {}))
        self._use_a_fake_clock()
        for statuses, expected in ((("Running",), 1), (("Cancelled",), 0), (("Pending", "Cancelled"), 0)):
            with self.subTest(statuses=statuses):
                self.requests.clear()
                self._route("GET", status_route, *((200, {"id": COMMAND, "status": status}) for status in statuses))
                code, output, errors = self._run(*reject, group="approval")
                self.assertEqual(code, expected, errors)
                if expected:
                    self.assertIn(not_cancelled, errors)
                else:
                    self.assertEqual(json.loads(output), {"id": COMMAND, "status": "Cancelled"})
                self.assertIn(status_route, [call[1] for call in self._calls()])

    def test_decisions_send_the_agent_commands_id_as_its_message_has_it(self):
        # The CLI finds the agent command whatever the case of --approval-id, and the API's routes may not match it
        # that way.
        self._waiting(_execution(COMMAND, "Pending", "az group update -n rg --set tags.a=1"))
        self._route("POST", _command_route("action"), (200, {"status": "Running"}))
        self._route("GET", _command_route("status"), (200, {"id": COMMAND, "status": "Completed"}))
        self._invoke("approve", "-t", THREAD, "--approval-id", COMMAND.upper(), "--yes", group="approval")
        self.assertEqual([call[:2] for call in self._calls()], [
            ("GET", MESSAGES), ("POST", _command_route("action")), ("GET", _command_route("status"))])

    def test_decisions_need_a_command_that_waits_for_one(self):
        self._waiting(_execution(COMMAND, "Completed", "az group update -n rg --set tags.a=1"))
        code, _, errors = self._run("reject", "-t", THREAD, "--approval-id", COMMAND, group="approval")
        self.assertNotEqual(code, 0)
        self.assertIn(f"Agent command '{COMMAND}' in thread '{THREAD}' isn't waiting for approval: its status is "
                      "Completed.", errors)
        code, _, errors = self._run("approve", "-t", THREAD, "--approval-id", SECOND_COMMAND, "--yes", group="approval")
        self.assertEqual(code, 3)
        self.assertIn(f"Thread '{THREAD}' has no agent command or tool approval '{SECOND_COMMAND}'.", errors)
        self.assertNotIn("POST", [call[0] for call in self._calls()])

    def test_a_403_names_the_role_or_roles_that_can_run_the_command(self):
        self._waiting(_execution(COMMAND, "Pending", "az group update -n rg --set tags.a=1"))
        self._route("POST", _command_route("action"), (403, None))
        code, _, errors = self._run("reject", "-t", THREAD, "--approval-id", COMMAND, group="approval")
        self.assertNotEqual(code, 0)
        self.assertIn("This CLI command needs the SRE Agent Administrator role on the agent. Someone who can assign "
                      "roles on the agent can grant it, for example with 'az sre access grant -g <group> --agent-name "
                      "<agent> --assignee <you> --role admin'.", errors)
        # With two or more roles, it names them all and asks for one.
        self._route("GET", NEEDS_ATTENTION, (403, None))
        code, _, errors = self._run("list", group="approval")
        self.assertNotEqual(code, 0)
        self.assertIn("This CLI command needs one of these roles on the agent: SRE Agent Reader, SRE Agent Standard "
                      "User, SRE Agent Author or SRE Agent Administrator. Someone who can assign roles on the agent "
                      "can grant one, for example with 'az sre access grant -g <group> --agent-name <agent> --assignee "
                      "<you> --role reader'.", errors)

    def test_a_404_names_the_agent_command(self):
        self._waiting(_execution(COMMAND, "Pending", "az group update -n rg --set tags.a=1"))
        reject = ("reject", "-t", THREAD, "--approval-id", COMMAND)
        named = f"Agent command '{COMMAND}' wasn't found in thread '{THREAD}'."
        self._route("POST", _command_route("action"), (404, NOT_FOUND, "application/problem+json"))
        code, _, errors = self._run(*reject, group="approval")
        self.assertEqual(code, 3)
        self.assertIn(named, errors)

        # The status check after an approval names it too.
        self._route("POST", _command_route("action"), (200, {"status": "Running"}))
        self._route("GET", _command_route("status"), (404, NOT_FOUND, "application/problem+json"))
        code, _, errors = self._run(*APPROVE, "--yes", group="approval")
        self.assertEqual(code, 3)
        self.assertIn(f"but checking on the agent command failed: {named}", errors)

    def test_a_decision_names_your_object_id(self):
        self._waiting(_execution(COMMAND, "Pending", "az group update -n rg --set tags.a=1"))
        # A token without an oid claim, and one whose oid is blank.
        blank = base64.urlsafe_b64encode(json.dumps({"oid": " "}).encode()).decode().rstrip("=")
        for token in ("e30.e30.sig", f"e30.{blank}.sig"):
            with self.subTest(token=token):
                with patch.object(test_generated_thread, "DATA_PLANE_TOKEN", token):
                    code, _, errors = self._run("reject", "-t", THREAD, "--approval-id", COMMAND, group="approval")
                self.assertNotEqual(code, 0)
                self.assertIn("Couldn't read your object ID from your Azure sign-in", errors)
                self.assertNotIn("POST", [call[0] for call in self._calls()])

    def test_a_decision_without_an_answer_reports_the_commands_status(self):
        # No answer came, or the gateway in front of the agent gave up, as for an agent command that runs with your
        # permissions for longer than the gateway waits. The agent may have got the decision, so the agent command's
        # status tells.
        self._route("GET", OBO_SCOPE, (200, {"scope": None}))
        self._use_a_fake_clock()
        not_received = "hasn't changed since, so the agent may not have received it."
        timeout = requests.exceptions.ReadTimeout("Read timed out.")
        for command, before, flags, answer, answered, statuses, code, said in (
                # The agent may not have received the decision, so the error doesn't say it approved.
                ("approve", "PendingAuthorization", ("--use-my-permissions",), (504, b"stream timeout", "text/plain"),
                 "504: stream timeout", ("Running", "Failed"), 1,
                 f"Sent the decision on agent command '{COMMAND}' in thread '{THREAD}', but the agent command ended "
                 "with status Failed: Command failed with exit code 124."),
                ("approve", "PendingAuthorization", ("--use-my-permissions",), timeout, "Read timed out.",
                 ("Running", "Completed"), 0, None),
                # The agent got the decision after the first look at the agent command, so approve looks again.
                ("approve", "PendingAuthorization", ("--use-my-permissions",), (504, None), "504: no details",
                 ("PendingAuthorization", "Running", "Completed"), 0, None),
                ("approve", "PendingAuthorization", ("--use-my-permissions",), (504, None), "504: no details",
                 ("PendingAuthorization",), 1, f"the agent command's status, PendingAuthorization, {not_received}"),
                ("approve", "Pending", ("--yes",), (502, None), "502: no details", ("Pending",), 1,
                 f"the agent command's status, Pending, {not_received}"),
                ("reject", "Pending", (), (504, None), "504: no details", ("Pending", "Cancelled"), 0, None),
                ("reject", "Pending", (), (504, None), "504: no details", ("Pending",), 1,
                 f"the agent command's status, Pending, {not_received}")):
            with self.subTest(command=command, answered=answered, statuses=statuses):
                self.requests.clear()
                self._waiting(_execution(COMMAND, before, "az cosmosdb update -n db", requiredScopes=ARM))
                self._route("POST", _command_route("action"), answer)
                self._route("GET", _command_route("status"), *(
                    (200, {"id": COMMAND, "status": status, "error": "Command failed with exit code 124."})
                    for status in statuses))
                exit_code, output, errors = self._run(command, "-t", THREAD, "--approval-id", COMMAND, *flags,
                                                      group="approval")
                self.assertEqual(exit_code, code, errors)
                self.assertIn(f"The agent didn't answer the decision on agent command '{COMMAND}' ({answered})", errors)
                if said:
                    self.assertIn(said, errors)
                    self.assertEqual(output, "")
                else:
                    self.assertEqual(json.loads(output)["status"], statuses[-1])
                self.assertEqual([call[0] for call in self._calls()].count("POST"), 1)

    def test_approve_stops_reading_a_status_that_hasnt_moved_when_its_10_minutes_end(self):
        # A run with your permissions whose request ends without an answer after all of approve's 10 minutes leaves no
        # time to wait for the status to move: approve reads it once and stops.
        self._waiting(_execution(COMMAND, "PendingAuthorization", "az group wait -n rg", requiredScopes=ARM))
        self._route("GET", OBO_SCOPE, (200, {"scope": None}))
        clock = self._use_a_fake_clock()

        def times_out(_query):
            clock[0] += 600
            raise requests.exceptions.ReadTimeout("Read timed out.")
        self._route("POST", _command_route("action"), times_out)
        self._route("GET", _command_route("status"), (200, {"id": COMMAND, "status": "PendingAuthorization"}))
        code, output, errors = self._run(*APPROVE, "--use-my-permissions", group="approval")
        self.assertEqual((code, output), (1, ""), errors)
        self.assertIn(f"The agent didn't answer the decision on agent command '{COMMAND}' (Read timed out.), and the "
                      "agent command's status, PendingAuthorization, hasn't changed since, so the agent may not have "
                      "received it.", errors)
        self.assertEqual([call[:2] for call in self._calls()].count(("GET", _command_route("status"))), 1)
        self.sleep.assert_not_called()

    def test_reject_reads_a_status_that_hasnt_moved_for_60_seconds(self):
        self._waiting(_execution(COMMAND, "Pending", "az group update -n rg --set tags.a=1"))
        self._use_a_fake_clock()
        self._route("POST", _command_route("action"), (504, None))
        self._route("GET", _command_route("status"), (200, {"id": COMMAND, "status": "Pending"}))
        code, _, errors = self._run("reject", "-t", THREAD, "--approval-id", COMMAND, group="approval")
        self.assertEqual(code, 1, errors)
        self.assertIn("the agent command's status, Pending, hasn't changed since", errors)
        self.assertEqual(sum(call.args[0] for call in self.sleep.call_args_list), 60)

    def test_approve_says_it_approved_when_checking_on_the_command_fails(self):
        self._waiting(_execution(COMMAND, "Pending", "az group update -n rg --set tags.a=1"))
        self._route("POST", _command_route("action"), (200, {"status": "Running"}))
        self._route("GET", _command_route("status"), (503, {"error": "Service unavailable"}))
        code, _, errors = self._run(*APPROVE, "--yes", group="approval")
        self.assertEqual(code, 1)
        self.assertIn(f"Approved agent command '{COMMAND}' in thread '{THREAD}', but checking on the agent command "
                      "failed: The agent's API isn't answering (503", errors)
        self.assertIn(_see_status(), errors)

    def test_approve_stops_waiting_with_the_status_it_last_saw(self):
        self._waiting(_execution(COMMAND, "Pending", "az group update -n rg --set tags.a=1"))
        self._route("POST", _command_route("action"), (200, {"status": "Running"}))
        self._use_a_fake_clock()
        see_status = _see_status()
        # An agent command still Pending hasn't started, so approve stops sooner than for one that's running.
        for statuses, said, seconds in (
                (("Pending",), "Pending after 2 seconds, so it hasn't started.", 2),
                (("Pending", "Running"), "Running after 5 seconds.", 5)):
            with self.subTest(statuses=statuses):
                self.sleep.reset_mock()
                self._route("GET", _command_route("status"),
                            *((200, {"id": COMMAND, "status": status}) for status in statuses))
                with patch.object(data_plane, "NOT_STARTED_SECONDS", 2), \
                        patch.object(data_plane, "APPROVAL_TIMEOUT_SECONDS", 5):
                    code, output, errors = self._run(*APPROVE, "--yes", group="approval")
                self.assertEqual(code, 1, errors)
                self.assertEqual(output, "")
                self.assertIn(f"Approved agent command '{COMMAND}' in thread '{THREAD}', but the agent command was "
                              f"still {said} {see_status}", errors)
                self.assertNotIn("checking on the agent command failed", errors)
                self.assertEqual(self.sleep.call_count, seconds)

    def test_approve_waits_10_minutes_in_all_from_the_decision(self):
        # In the live runs, the service answered a run with your permissions only after it had run the agent command,
        # or with an answer that it hadn't, so the decision's request can take nearly all of approve's 10 minutes, or
        # time out. The wait for the agent command's status after it gets only what's left of them.
        self._waiting(_execution(COMMAND, "PendingAuthorization", "az group wait -n rg", requiredScopes=ARM))
        self._route("GET", OBO_SCOPE, (200, {"scope": None}))
        clock = self._use_a_fake_clock()

        def times_out(_query):
            clock[0] += 600
            raise requests.exceptions.ReadTimeout("Read timed out.")
        self._route("POST", _command_route("action"), times_out)
        self._route("GET", _command_route("status"), (200, {"id": COMMAND, "status": "Running"}))
        code, output, errors = self._run(*APPROVE, "--use-my-permissions", group="approval")
        self.assertEqual((code, output), (1, ""), errors)
        self.assertIn(f"Sent the decision on agent command '{COMMAND}' in thread '{THREAD}', but the agent command was "
                      "still Running after 600 seconds.", errors)
        self.assertEqual(clock[0], 600)

    def test_interrupting_approve_says_the_decision_was_sent(self):
        self._waiting(_execution(COMMAND, "Pending", "az group update -n rg --set tags.a=1"))
        for interrupted, said in ((("POST", _command_route("action")), "The decision on agent command"),
                                  (("GET", _command_route("status")), "Approved agent command")):
            with self.subTest(interrupted=interrupted[0]):
                self._route("POST", _command_route("action"), (200, {"status": "Running"}))
                self._route(*interrupted, KeyboardInterrupt())
                code, _, errors = self._run(*APPROVE, "--yes", group="approval")
                self.assertNotEqual(code, 0)
                self.assertIn(said, errors)
                self.assertIn(_see_status(), errors)

    def test_a_failed_check_on_the_command_keeps_azure_clis_advice_for_the_error(self):
        # The error that says the agent command was approved keeps its type, so Azure CLI still explains it: here, a
        # proxy that intercepts TLS.
        self._waiting(_execution(COMMAND, "Pending", "az group update -n rg --set tags.a=1"))
        self._route("POST", _command_route("action"), (200, {"status": "Running"}))
        self._route("GET", _command_route("status"), requests.exceptions.SSLError("certificate verify failed"))
        code, _, errors = self._run(*APPROVE, "--yes", group="approval")
        self.assertEqual(code, 1)
        self.assertIn(f"Approved agent command '{COMMAND}' in thread '{THREAD}', but checking on the agent command "
                      "failed: certificate verify failed", errors)
        self.assertIn("Certificate verification failed. This typically happens when using Azure CLI behind a proxy",
                      self.stderr)

    def test_list_includes_the_tool_calls_waiting_for_approval(self):
        authorizing = _tool_record("PendingAuthorization", id=SECOND_COMMAND, command=None, display={
            "toolName": "RestartContainerApp", "parameters": [{"name": "name", "value": "web"}]})
        decided = _tool_record("Approved", id="55555555-6666-7777-8888-999999999999")
        self._route("GET", MESSAGES, _tool_call_messages(decided, _tool_record("Pending"), authorizing))
        listed = {"threadId": THREAD, "kind": "toolCall", "description": "Permission rule requires approval for this "
                  "tool.", "createdTimestamp": "2026-12-09T23:06:09.5649013Z", "executionType": None}
        self.assertEqual(self._invoke("list", "-t", THREAD, group="approval"), [
            {**listed, "id": TOOL_APPROVAL, "status": "Pending", "command": TAG_WRITE, "requiredScopes": None,
             "toolName": "RunAzCliWriteCommands"},
            # Without a command field, its tool and parameters; waiting for authorization, the scope it would run with.
            {**listed, "id": SECOND_COMMAND, "status": "PendingAuthorization", "command": "RestartContainerApp(name=web)",
             "requiredScopes": ARM, "toolName": "RestartContainerApp"}])

    def test_show_finds_an_agent_command_or_a_tool_approval(self):
        # As in a live run, a tool approval's toolName at its top is null: the tool is under display.
        approval = _tool_record("Approved", toolName=None)
        restart = _tool_record("Pending", id=SECOND_COMMAND, command=None, toolName=None, display={
            "toolName": "RestartContainerApp", "parameters": [{"name": "name", "value": "web"}]})
        self._route("GET", MESSAGES, (200, {"value": [
            _message("SREAgent", "", kubectlExecution=_execution(COMMAND, "Running", "kubectl get pods")),
            _message("SREAgent", "", approval=approval), _message("SREAgent", "", approval=restart)]}))
        self._route("GET", _command_route("status", "kubectlExecution"),
                    (200, {"id": COMMAND, "status": "Completed", "output": "web-1 Running"}))
        # An agent command's status comes from its own route, which has its output.
        self.assertEqual(self._invoke("show", "-t", THREAD, "--approval-id", COMMAND, group="approval"),
                         {"id": COMMAND, "status": "Completed", "output": "web-1 Running"})
        # A tool approval is the record, as the service returned it, with the fields kind, toolName and call, the call as
        # 'approval list' gives it in its command field. The record's own command field says whether the agent then
        # runs the call as an agent command, which approve follows: a container app restart has none.
        self.assertEqual(self._invoke("show", "-t", THREAD, "--approval-id", TOOL_APPROVAL, group="approval"),
                         {**approval, "kind": "toolCall", "toolName": "RunAzCliWriteCommands", "call": TAG_WRITE})
        self.assertEqual(self._invoke("show", "-t", THREAD, "--approval-id", SECOND_COMMAND, group="approval"),
                         {**restart, "kind": "toolCall", "toolName": "RestartContainerApp",
                          "call": "RestartContainerApp(name=web)"})
        self.assertEqual([call[1] for call in self._calls()],
                         [MESSAGES, _command_route("status", "kubectlExecution"), MESSAGES, MESSAGES])
        code, _, errors = self._run("show", "-t", THREAD, "--approval-id", OTHER_THREAD, group="approval")
        self.assertEqual(code, 3)
        self.assertIn(f"Thread '{THREAD}' has no agent command or tool approval '{OTHER_THREAD}'.", errors)

    def test_show_reads_the_agent_commands_status_by_its_id_as_its_message_has_it(self):
        # As for a decision, the CLI finds the agent command whatever the case of --approval-id, and the API's routes
        # may not match it that way.
        self._waiting(_execution(COMMAND, "Running", "kubectl get pods"), kind="kubectlExecution")
        self._route("GET", _command_route("status", "kubectlExecution"), (200, {"id": COMMAND, "status": "Running"}))
        self._invoke("show", "-t", THREAD, "--approval-id", COMMAND.upper(), group="approval")
        self.assertEqual([call[:2] for call in self._calls()], [
            ("GET", MESSAGES), ("GET", _command_route("status", "kubectlExecution"))])

    def test_tool_decisions_send_the_approvals_id_as_its_message_has_it(self):
        # As for an agent command, the CLI finds the tool approval whatever the case of --approval-id, and the API's
        # routes may not match it that way.
        self._route("GET", MESSAGES, _tool_call_messages(_tool_record("Pending")))
        self._route("POST", DECISION, (200, {"status": "Cancelled"}))
        self._invoke("reject", "-t", THREAD, "--approval-id", TOOL_APPROVAL.upper(), group="approval")
        self.assertEqual([call[:2] for call in self._calls()], [("GET", MESSAGES), ("POST", DECISION)])

    def test_approve_asks_first_and_decides_a_tool_call(self):
        approve = ("approve", "-t", THREAD, "--approval-id", TOOL_APPROVAL)
        for allow in (False, True):
            with self.subTest(allow_in_thread=allow):
                self.requests.clear()
                self.timeouts.clear()
                self._route("GET", MESSAGES, _tool_call_messages(_tool_record("Pending")),
                            _tool_call_messages(_tool_record("Approved"), state="Processing", then=[_started()]))
                self._route("POST", DECISION, (200, {"status": "Approved", "decisionMakerName": "someone"}))
                self._route("GET", STARTED_STATUS, (200, {"id": STARTED, "status": "Running"}),
                            (200, {"id": STARTED, "status": "Completed", "output": "{}"}))
                with patch("knack.prompting.prompt_y_n", return_value=True) as prompt:
                    result = self._invoke(*approve, *(("--allow-in-thread",) if allow else ()), group="approval")
                question = prompt.call_args.args[0]
                self.assertIn(f"The agent is waiting for approval to make this tool call in thread '{THREAD}': "
                              f"{TAG_WRITE}. Approving lets it make the call with its own identity.", question)
                self.assertEqual("calls like it in this thread without asking: RunAzCliWriteCommands(*az tag *)."
                                 in question, allow)
                # The status of the agent command the agent started for the call, once it completed.
                self.assertEqual(result, {"id": STARTED, "status": "Completed", "output": "{}"})
                post = self._post()
                self.assertEqual(json.loads(post.body), {"status": "Approved", "user": CALLER, "scope": ARM,
                                                         "approveScope": "thread" if allow else "none"})
                self.assertNotIn("x-sreagent-obo-scope", post.headers)
                # The agent answers such a decision at once, so it keeps azure-core's read timeout.
                post_timeout, before = self._read_timeouts()
                self.assertEqual(post_timeout, before)
        # A tool call that needs an approval each time can't be allowed for the thread.
        self.requests.clear()
        self._route("GET", MESSAGES, _tool_call_messages(_tool_record("Pending", perInvocationApproval=True)))
        code, _, errors = self._run(*approve, "--yes", "--allow-in-thread", group="approval")
        self.assertNotEqual(code, 0)
        self.assertIn("needs an approval for each call, so --allow-in-thread can't allow calls like it", errors)
        self.assertNotIn("POST", [call[0] for call in self._calls()])
        # Nor can one without a pattern for calls like it: in a live check the service then saved nothing for the
        # thread. The question doesn't offer it either.
        self.requests.clear()
        self._route("GET", MESSAGES, _tool_call_messages(_tool_record("Pending", promotionPattern=None)))
        with patch("knack.prompting.prompt_y_n", return_value=False) as prompt:
            code, _, errors = self._run(*approve, "--allow-in-thread", group="approval")
        self.assertNotEqual(code, 0)
        self.assertIn(f"Tool approval '{TOOL_APPROVAL}' has no pattern for calls like it (its promotionPattern is "
                      "empty), so --allow-in-thread can't allow them in this thread. Approve it without "
                      "--allow-in-thread.", errors)
        prompt.assert_not_called()
        self.assertNotIn("POST", [call[0] for call in self._calls()])

    def test_approve_allow_in_thread_with_yes_warns_with_the_pattern_it_allows(self):
        # --yes skips the question, which names the pattern, so a warning names it instead: a broad pattern allows a
        # lot.
        approve = ("approve", "-t", THREAD, "--approval-id", TOOL_APPROVAL, "--yes")
        allows = (f"Approving tool approval '{TOOL_APPROVAL}' also lets the agent make calls like it in thread "
                  f"'{THREAD}' without asking: RunAzCliWriteCommands(*az tag *).")
        self._route("POST", DECISION, (200, {"status": "Approved"}))
        self._route("GET", STARTED_STATUS, (200, {"id": STARTED, "status": "Completed"}))
        for allow in (True, False):
            with self.subTest(allow_in_thread=allow):
                self._route("GET", MESSAGES, _tool_call_messages(_tool_record("Pending")),
                            _tool_call_messages(_tool_record("Approved"), then=[_started("Completed")]))
                code, _, errors = self._run(*approve, *(("--allow-in-thread",) if allow else ()), group="approval")
                self.assertEqual(code, 0, errors)
                self.assertEqual(allows in errors, allow)

    def test_approve_authorizes_a_tool_call_with_your_permissions(self):
        approve = ("approve", "-t", THREAD, "--approval-id", TOOL_APPROVAL)
        self._route("GET", OBO_SCOPE, (200, {"scope": None}))
        self._route("POST", DECISION, (200, {"status": "Authorized"}))
        self._route("GET", MESSAGES, _tool_call_messages(_tool_record("PendingAuthorization")))
        code, _, errors = self._run(*approve, "--yes", group="approval")
        self.assertNotEqual(code, 0)
        self.assertIn(f"would make the call with your own Azure permissions, for {ARM}", errors)
        self.assertIn("--yes alone doesn't approve that: add --use-my-permissions", errors)
        self.assertNotIn("POST", [call[0] for call in self._calls()])

        self._route("GET", MESSAGES, _tool_call_messages(_tool_record("PendingAuthorization")),
                    _tool_call_messages(_tool_record("Authorized"), then=[_started("Completed")]))
        self._route("GET", STARTED_STATUS, (200, {"id": STARTED, "status": "Completed"}))
        self.assertEqual(self._invoke(*approve, "--use-my-permissions", group="approval")["status"], "Completed")
        post = self._post()
        # As the portal does: the decision names the approval's scope, and the header the one to run it with.
        self.assertEqual(json.loads(post.body), {"status": "Authorized", "user": CALLER, "scope": ARM,
                                                 "approveScope": "none"})
        self.assertEqual(post.headers["x-sreagent-obo-scope"], ARM)
        # As for an agent command, a run with your permissions may take all of approve's wait.
        self.assertEqual(self._read_timeouts()[0], 600)

    def test_approving_a_tool_call_with_your_permissions_says_when_the_agent_cant_get_them(self):
        # As for an agent command: with the scope header, a 401, or a 400 with Entra ID's AADSTS error, means that the
        # agent couldn't get your permissions, not that your sign-in failed. No live check has seen a tool approval
        # that waits for authorization, so the answers are those an agent command's run got.
        approve = ("approve", "-t", THREAD, "--approval-id", TOOL_APPROVAL, "--use-my-permissions")
        self._use_a_fake_clock()
        self._route("GET", OBO_SCOPE, (200, {"scope": None}))
        self._route("GET", MESSAGES, _tool_call_messages(_tool_record("PendingAuthorization")))
        unauthorized = {"title": "Unauthorized", "status": 401}
        entra = {"error": {"code": "invalid_request",
                           "message": "AADSTS65002: Consent must be configured via preauthorization. Trace ID: 0a1b2c3d"}}
        prefix = (f"The agent couldn't make the call of tool approval '{TOOL_APPROVAL}' in thread '{THREAD}' with your "
                  "permissions")
        rest = (f"it needs permissions for {ARM} that the agent couldn't get with your sign-in, so approving it again "
                "won't help. Reject it with 'az sre approval reject --thread-id {thread} --approval-id {approval}' with "
                "the same agent options, or give the agent's own identity the permission {needs} needs.")
        for answer, said in (
                ((401, unauthorized, "application/problem+json"), "(401: Unauthorized)"),
                ((400, entra), "(400: invalid_request: AADSTS65002: Consent must be configured via preauthorization.)"),
                # The tool approval still waits for authorization after the decision, as the answer says.
                ((200, {"status": "PendingAuthorization"}), "(PendingAuthorization)")):
            with self.subTest(said=said):
                self.requests.clear()
                self.sleep.reset_mock()
                self._route("POST", DECISION, answer)
                code, output, errors = self._run(*approve, group="approval")
                self.assertEqual((code, output), (1, ""), errors)
                self.assertIn(f"{prefix} {said}: " + rest.format(thread=THREAD, approval=TOOL_APPROVAL, needs="the call"),
                              errors)
                self.assertNotIn("az login", errors)
                self.assertEqual([call[0] for call in self._calls()].count("POST"), 1)
                # The answer itself says so, so approve doesn't wait for the tool approval's status to move.
                self.sleep.assert_not_called()

        # The agent command the agent starts for the call that waits for authorization ran with your permissions too.
        self._route("POST", DECISION, (200, {"status": "Authorized"}))
        self._route("GET", MESSAGES, _tool_call_messages(_tool_record("PendingAuthorization")), _tool_call_messages(
            _tool_record("Authorized"), then=[_started("PendingAuthorization", requiredScopes=ARM)]))
        self._route("GET", STARTED_STATUS, (200, {"id": STARTED, "status": "PendingAuthorization", "requiredScopes": ARM}))
        code, output, errors = self._run(*approve, group="approval")
        self.assertEqual((code, output), (1, ""), errors)
        self.assertIn(f"The agent couldn't run agent command '{STARTED}', which it started for tool approval "
                      f"'{TOOL_APPROVAL}', in thread '{THREAD}' with your permissions (PendingAuthorization): "
                      + rest.format(thread=THREAD, approval=STARTED, needs="the agent command"), errors)
        self.assertNotIn("--use-my-permissions' with the same agent options", errors)

    def test_approve_of_a_tool_call_exits_0_only_when_its_command_completes(self):
        # Approving the call doesn't run its command field: the agent then runs it as an agent command, which can
        # fail, or wait for authorization when the agent's identity lacks the permission, as in a live check.
        approve = ("approve", "-t", THREAD, "--approval-id", TOOL_APPROVAL, "--yes")
        self._route("POST", DECISION, (200, {"status": "Approved"}))
        self._use_a_fake_clock()
        done = f"Approved tool approval '{TOOL_APPROVAL}' in thread '{THREAD}', and the agent started agent command " \
               f"'{STARTED}' for it, but"
        for status, fields, said in (
                ("PendingAuthorization", {"requiredScopes": ARM},
                 f"{done} the agent's own identity couldn't run it, so it waits for authorization "
                 "(PendingAuthorization). Approving it with --use-my-permissions runs it once with your own Azure "
                 f"permissions, for {ARM}: 'az sre approval approve --thread-id {THREAD} --approval-id {STARTED} "
                 "--use-my-permissions' with the same agent options."),
                ("Failed", {"error": "ResourceNotFound"},
                 f"{done} the agent command ended with status Failed: ResourceNotFound. {_see_status(STARTED)}"),
                ("Pending", {}, f"{done} the agent command was still Pending after {data_plane.NOT_STARTED_SECONDS} "
                                f"seconds, so it hasn't started. {_see_status(STARTED)}")):
            with self.subTest(status=status):
                self._route("GET", MESSAGES, _tool_call_messages(_tool_record("Pending")),
                            _tool_call_messages(_tool_record("Approved"), then=[_started(status)]))
                self._route("GET", STARTED_STATUS, (200, {"id": STARTED, "status": status, **fields}))
                code, output, errors = self._run(*approve, group="approval")
                self.assertEqual(code, 1, errors)
                self.assertEqual(output, "")
                self.assertIn(said, errors)

        # An agent command before the approval, or with another command field or agent context, isn't the call's, so
        # after NOT_STARTED_SECONDS approve can't tell whether the agent ran it.
        earlier = _started("Completed")
        others = [_started("Completed", command="az group show -n rg"),
                  _started("Completed", agentContextId="00000000-1111-4222-8333-444444444444")]
        self._route("GET", MESSAGES, _tool_call_messages(_tool_record("Pending")), (200, {"value": [
            _message("SREAgent", "", azCliExecution=earlier), _message("SREAgent", "", approval=_tool_record("Approved")),
            *(_message("SREAgent", "", azCliExecution=execution) for execution in others)]}))
        self.requests.clear()
        code, _, errors = self._run(*approve, group="approval")
        self.assertEqual(code, 1, errors)
        self.assertIn(f"Approved tool approval '{TOOL_APPROVAL}' in thread '{THREAD}', but no agent command for it "
                      f"appeared in the thread within {data_plane.NOT_STARTED_SECONDS} seconds, so the CLI can't tell "
                      f"whether the agent ran it. 'az sre thread wait --thread-id {THREAD}' with the same agent "
                      "options waits for the agent's reply.", errors)
        self.assertNotIn(STARTED_STATUS, [call[1] for call in self._calls()])

    def test_approving_a_tool_call_waits_10_minutes_in_all_from_the_decision(self):
        # As for an agent command, a run with your permissions can take nearly all of approve's 10 minutes, or time
        # out. The waits for the tool approval to show the decision, and for the agent command the agent starts for
        # the call, get only what's left of them.
        approve = ("approve", "-t", THREAD, "--approval-id", TOOL_APPROVAL, "--use-my-permissions")
        self._route("GET", OBO_SCOPE, (200, {"scope": None}))
        clock = self._use_a_fake_clock()

        def answered_after(seconds, answer):
            def answer_it(_query):
                clock[0] += seconds
                if isinstance(answer, BaseException):
                    raise answer
                return answer
            return answer_it
        for answer, status, said in (
                (answered_after(600, requests.exceptions.ReadTimeout("Read timed out.")), "PendingAuthorization",
                 "and the tool approval's status, PendingAuthorization, hasn't changed since, so the agent may not "
                 "have received it."),
                (answered_after(590, (200, {"status": "Authorized"})), "Authorized",
                 f"Approved tool approval '{TOOL_APPROVAL}' in thread '{THREAD}', but no agent command for it "
                 "appeared in the thread within 600 seconds, so the CLI can't tell whether the agent ran it.")):
            with self.subTest(status=status):
                clock[0] = 0.0
                self._route("GET", MESSAGES, _tool_call_messages(_tool_record("PendingAuthorization")),
                            _tool_call_messages(_tool_record(status)))
                self._route("POST", DECISION, answer)
                code, output, errors = self._run(*approve, group="approval")
                self.assertEqual((code, output), (1, ""), errors)
                self.assertIn(said, errors)
                self.assertEqual(clock[0], 600)

    def test_the_agent_command_for_an_approved_tool_call_must_start_within_60_seconds_of_the_decision(self):
        # As for an agent command that's approved, the 60 seconds count from the decision, so the time the agent took
        # to start the agent command for the call counts too.
        clock = self._use_a_fake_clock()
        approved = _tool_call_messages(_tool_record("Approved"))
        # The agent command appears 40 seconds after the decision, and doesn't start.
        self._route("GET", MESSAGES, _tool_call_messages(_tool_record("Pending")), *[approved] * 41,
                    _tool_call_messages(_tool_record("Approved"), then=[_started("Pending")]))
        self._route("POST", DECISION, (200, {"status": "Approved"}))
        self._route("GET", STARTED_STATUS, (200, {"id": STARTED, "status": "Pending"}))
        code, _, errors = self._run("approve", "-t", THREAD, "--approval-id", TOOL_APPROVAL, "--yes", group="approval")
        self.assertEqual(code, 1, errors)
        self.assertIn(f"the agent command was still Pending after {data_plane.NOT_STARTED_SECONDS} seconds, so it "
                      "hasn't started.", errors)
        self.assertEqual(clock[0], data_plane.NOT_STARTED_SECONDS)

    def test_approve_of_a_tool_call_without_a_command_exits_0_once_its_approval_is_recorded(self):
        # Such a tool call isn't run as an agent command, so there's nothing more to follow.
        restart = {"command": None, "display": {"toolName": "RestartContainerApp",
                                                "parameters": [{"name": "name", "value": "web"}]}}
        self._route("GET", MESSAGES, _tool_call_messages(_tool_record("Pending", **restart)),
                    _tool_call_messages(_tool_record("Approved", **restart)))
        self._route("POST", DECISION, (200, {"status": "Approved"}))
        result = self._invoke("approve", "-t", THREAD, "--approval-id", TOOL_APPROVAL, "--yes", group="approval")
        self.assertEqual(result, _tool_record("Approved", **restart))
        self.assertEqual([call[1] for call in self._calls()], [MESSAGES, DECISION, MESSAGES])

    def test_reject_cancels_a_tool_call(self):
        reject = ("reject", "-t", THREAD, "--approval-id", TOOL_APPROVAL)
        self._use_a_fake_clock()
        # An answer shaped like the one a live run's rejection of a tool call got.
        answer = {"decisionMaker": CALLER, "decisionMakerName": "Someone", "decisionMakerId": CALLER,
                  "decisionTimestamp": "2026-12-09T22:22:32Z", "status": "Cancelled"}
        self._route("POST", DECISION, (200, answer))
        # A read of the tool approval that lags behind the rejection would still give the status before it.
        self._route("GET", MESSAGES, _tool_call_messages(_tool_record("Pending")))
        self.assertEqual(self._invoke(*reject, group="approval"), answer)
        self.assertEqual(json.loads(self._post().body)["status"], "Cancelled")
        # The agent answers a rejection at once, so it keeps azure-core's read timeout.
        post_timeout, before = self._read_timeouts()
        self.assertEqual(post_timeout, before)
        # The messages are read once, to find the tool approval, and not again after the answer.
        self.assertEqual([call[:2] for call in self._calls()], [("GET", MESSAGES), ("POST", DECISION)])

        # The answer's status decides, without a read of the tool approval.
        self.requests.clear()
        self._route("POST", DECISION, (200, {**answer, "status": "Approved"}))
        code, output, errors = self._run(*reject, group="approval")
        self.assertEqual((code, output), (1, ""), errors)
        self.assertIn(f"Rejected tool approval '{TOOL_APPROVAL}' in thread '{THREAD}', but the tool approval's status "
                      f"is Approved, not Cancelled, so the rejection hasn't taken effect. {_see_status(TOOL_APPROVAL)}",
                      errors)
        self.assertEqual([call[:2] for call in self._calls()], [("GET", MESSAGES), ("POST", DECISION)])

        # Without a status in the answer, the tool approval decides, and reject prints it.
        self._route("POST", DECISION, (200, {}))
        self._route("GET", MESSAGES, _tool_call_messages(_tool_record("Pending")),
                    _tool_call_messages(_tool_record("Cancelled")))
        self.assertEqual(self._invoke(*reject, group="approval"), _tool_record("Cancelled"))
        # A tool approval that doesn't show the decision in time fails, with how to check on it.
        self._route("GET", MESSAGES, _tool_call_messages(_tool_record("Pending")))
        self.sleep.reset_mock()
        code, _, errors = self._run(*reject, group="approval")
        self.assertEqual(code, 1)
        self.assertIn(f"Rejected tool approval '{TOOL_APPROVAL}' in thread '{THREAD}', but the tool approval's status "
                      f"is Pending, not Cancelled, so the rejection hasn't taken effect. {_see_status(TOOL_APPROVAL)}",
                      errors)
        self.assertEqual(self.sleep.call_count, data_plane.DECISION_SECONDS)

    def test_a_tool_decision_names_the_approval_when_the_agent_doesnt_find_it(self):
        self._route("GET", MESSAGES, _tool_call_messages(_tool_record("Pending")))
        self._route("POST", DECISION, (404, {"error": "Approval not found"}))
        code, _, errors = self._run("reject", "-t", THREAD, "--approval-id", TOOL_APPROVAL, group="approval")
        self.assertEqual(code, 3)
        self.assertIn(f"Tool approval '{TOOL_APPROVAL}' wasn't found in thread '{THREAD}'.", errors)

    def test_a_tool_decision_without_an_answer_reports_the_approvals_status(self):
        # As for an agent command, the agent may have got the decision, so the tool approval's record tells.
        reject = ("reject", "-t", THREAD, "--approval-id", TOOL_APPROVAL)
        self._use_a_fake_clock()
        timeout = requests.exceptions.ReadTimeout("Read timed out.")
        for answer, answered, statuses, code in (
                ((504, b"stream timeout", "text/plain"), "504: stream timeout", ("Pending", "Pending", "Cancelled"), 0),
                (timeout, "Read timed out.", ("Pending", "Cancelled"), 0),
                ((502, None), "502: no details", ("Pending",), 1)):
            with self.subTest(answered=answered, statuses=statuses):
                self.requests.clear()
                self._route("GET", MESSAGES, *(_tool_call_messages(_tool_record(status)) for status in statuses))
                self._route("POST", DECISION, answer)
                exit_code, output, errors = self._run(*reject, group="approval")
                self.assertEqual(exit_code, code, errors)
                self.assertIn(f"The agent didn't answer the decision on tool approval '{TOOL_APPROVAL}' ({answered}), "
                              "so the CLI checks the tool approval's status instead.", errors)
                if code:
                    self.assertIn("and the tool approval's status, Pending, hasn't changed since, so the agent may not "
                                  f"have received it. {_see_status(TOOL_APPROVAL)}", errors)
                else:
                    self.assertEqual(json.loads(output)["status"], "Cancelled")
                # The decision isn't sent again.
                self.assertEqual([call[0] for call in self._calls()].count("POST"), 1)

    def test_approving_a_tool_call_without_an_answer_checks_the_approval_then_its_command(self):
        # As for a rejection, the tool approval's record tells whether the agent got the decision. Once it did, the
        # agent command that the agent started for the call tells how the call ended. Without an answer, the errors
        # say only that the decision was sent.
        approve = ("approve", "-t", THREAD, "--approval-id", TOOL_APPROVAL, "--yes")
        self._use_a_fake_clock()
        authorize = (f"Sent the decision on tool approval '{TOOL_APPROVAL}' in thread '{THREAD}', and the agent "
                     f"started agent command '{STARTED}' for it, but the agent's own identity couldn't run it, so it "
                     "waits for authorization (PendingAuthorization). Approving it with --use-my-permissions runs it "
                     f"once with your own Azure permissions, for {ARM}: 'az sre approval approve --thread-id {THREAD} "
                     f"--approval-id {STARTED} --use-my-permissions' with the same agent options.")
        for answer, answered, statuses, command, code, said in (
                ((504, b"stream timeout", "text/plain"), "504: stream timeout", ("Pending", "Pending", "Approved"),
                 {"status": "Completed", "output": "{}"}, 0, None),
                ((504, None), "504: no details", ("Pending",), None, 1,
                 "and the tool approval's status, Pending, hasn't changed since, so the agent may not have received "
                 f"it. {_see_status(TOOL_APPROVAL)}"),
                ((504, None), "504: no details", ("Pending", "Approved"),
                 {"status": "PendingAuthorization", "requiredScopes": ARM}, 1, authorize)):
            with self.subTest(answered=answered, statuses=statuses):
                self.requests.clear()
                self.sleep.reset_mock()
                # The agent command appears in the thread once the tool approval shows the decision.
                self._route("GET", MESSAGES, *(_tool_call_messages(_tool_record(status), then=[
                    _started(command["status"])] if status == "Approved" else []) for status in statuses))
                self._route("POST", DECISION, answer)
                self._route("GET", STARTED_STATUS, (200, {"id": STARTED, **(command or {})}))
                exit_code, output, errors = self._run(*approve, group="approval")
                self.assertEqual(exit_code, code, errors)
                self.assertIn(f"The agent didn't answer the decision on tool approval '{TOOL_APPROVAL}' ({answered}), "
                              "so the CLI checks the tool approval's status instead.", errors)
                if said:
                    self.assertIn(said, errors)
                    self.assertEqual(output, "")
                else:
                    self.assertEqual(json.loads(output), {"id": STARTED, **command})
                if command is None:
                    # It waited for the tool approval to show the decision, and not also for an agent command.
                    self.assertEqual(self.sleep.call_count, data_plane.DECISION_SECONDS)
                # The decision isn't sent again.
                self.assertEqual([call[0] for call in self._calls()].count("POST"), 1)


if __name__ == "__main__":
    unittest.main()
