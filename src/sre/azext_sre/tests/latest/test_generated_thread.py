"""Data-plane `sre thread` CLI commands, run through the real Azure CLI with a fake network.

AgentApiTestCase, the harness, is shared with the tests of the other data-plane CLI command groups.
"""

import base64
import io
import json
import logging
import os
import re
import tempfile
import time
import types
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlparse

from azure.cli.core import get_default_cli
from azure.cli.core.aaz import AAZHttpOperation
from azure.cli.core.extension import DevExtension
from azure.core.credentials import AccessToken
from knack.prompting import NoTTYException
from requests import Response
from requests.exceptions import ReadTimeout, SSLError

from azext_sre import COMMAND_LOADER_CLS, agent_api, data_plane

from .cli_output import notices


SUBSCRIPTION = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
ARM_SCOPE = "https://management.core.windows.net//.default"
DATA_PLANE_SCOPE = "https://azuresre.dev/.default"
# The signed-in account's object ID, the oid claim of its data-plane token.
CALLER = "99999999-8888-7777-6666-555555555555"
DATA_PLANE_TOKEN = "e30.{}.sig".format(
    base64.urlsafe_b64encode(json.dumps({"oid": CALLER}).encode()).decode().rstrip("="))
ENDPOINT = "https://myagent.hash.eastus2.azuresre.ai"
THREAD = "11111111-2222-3333-4444-555555555555"
# The message ID the service returns for a sent message.
EMPTY_ID = "00000000-0000-0000-0000-000000000000"
THREADS = "/api/v1/threads"
MESSAGES = f"/api/v1/threads/{THREAD}/messages"
TARGET = ("-g", "myrg", "--agent-name", "myagent")
AGENT_ID = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/myrg/providers/Microsoft.App/agents/myagent"
NOT_FOUND = {"type": "https://tools.ietf.org/html/rfc9110#section-15.5.5", "title": "Not Found", "status": 404}
# More waits and agent API requests than any test needs: the most a test needs is under 300 waits and 600 requests.
# Every route repeats its last answer and the CLI commands' waits take no time, so a loop in a CLI command that
# doesn't stop would spin until something killed the run. Past these, the test fails instead.
MAX_WAITS = 1000
MAX_REQUESTS = 1000


class _RunawayLoop(BaseException):
    """What the fakes raise when a CLI command waits or sends more than MAX_WAITS or MAX_REQUESTS allow, as a loop that
    doesn't stop does. It isn't an Exception, so neither the code under test nor Azure CLI catches it, and the test
    fails with it."""


def _message(role, text, **fields):
    return {"id": "m", "author": {"role": role}, "text": text, **fields}


def _tool_approval(tool, status="Pending", command=None):
    """A message holding an approval for a tool call, as a live run's did."""
    return _message("SREAgent", "", approval={
        "id": "44444444-5555-4666-8777-888888888888", "status": status, "command": command,
        "description": f"Tool '{tool}' requires approval before execution.",
        "display": {"toolName": tool, "parameters": [{"name": "revisionName", "value": "ca-api--0000001",
                                                       "redacted": False, "truncated": False, "unavailable": False}]},
        "approveScope": "none", "oboTokenScope": "https://management.core.windows.net/.default"})


def _numbered_id(number):
    return f"00000000-0000-0000-0000-{number:012d}"


def _conversation(count):
    """count complete messages, a user's and the agent's in turn."""
    return [_message("User" if number % 2 == 0 else "SREAgent", f"Message {number}", id=_numbered_id(number))
            for number in range(count)]


def _pages(items, writing=None, writing_counts=True, state=None):
    """An answer to a list request that serves items a page at a time by top and skip, as the agent's API does.

    With writing, every page starts with that reply still being written, as the service puts it while the agent
    writes. Whether the service counts it toward top isn't known, so writing_counts says whether it does."""
    def answer(query):
        skip, top = int(query.get("skip", ["0"])[0]), int(query["top"][0])
        page = items[skip:skip + top]
        if writing is not None:
            page = [writing, *items[skip:skip + max(top - 1, 0)]] if writing_counts else [writing, *page]
        return 200, {"value": page, **({"state": state} if state else {})}
    return answer


def _thread_states(*states):
    """An answer to a thread's message requests that moves to the next of states at each check of the state (top=0),
    each a state and the thread's messages from then on, and keeps the last one. A list request pages through the
    messages of the current state."""
    states = list(states)
    current = []

    def answer(query):
        top, skip = int(query["top"][0]), int(query.get("skip", ["0"])[0])
        if not top:
            current[:] = [states.pop(0) if len(states) > 1 else states[0]]
        state, messages = current[0]
        return 200, {"value": messages[skip:skip + top], "state": state}
    return answer


# A message's content fields, as the agent's API returned them in a live run: each is null unless the message
# carries that content.
_LIVE_CONTENT_FIELDS = (
    "approval", "armQuery", "attachments", "azCliExecution", "browserConnectionRequest", "dGrepExecution", "delivery",
    "fileWriteResult", "genevaActionExecution", "grepSearchResult", "hookExecution", "incidentDiscussionId",
    "kubectlExecution", "liveReportCard", "mcpToolExecution", "memorySearchResult", "messageType", "psqlExecution",
    "pythonExecutionResult", "readFileResult", "similarIncidentSearchExecution", "submittedAt",
    "taskToolExecutionGroup", "terminalResult", "todoInfo", "toolSearchToolResult", "userQuestion",
    "webSearchToolResult")


def _live_message(number, role, text, **fields):
    """A complete message with every field a live run's messages had."""
    user_id = "agent-default" if role == "SREAgent" else "0000000000000000"
    return {**dict.fromkeys(_LIVE_CONTENT_FIELDS), "author": {"displayName": role, "role": role, "userId": user_id},
            "id": f"00000000-0000-0000-0000-00000000000{number}", "isComplete": True, "isDailyReport": False,
            "isImageContent": False, "posted": {"teams": False}, "text": text,
            "timeStamp": f"2026-12-02T20:46:0{number}.0000000Z", **fields}


def _sends_to_agent_api(command_cls):
    """Whether one of a command's operations is sent with the agent API's client, as generated or as wrapped."""
    return any(isinstance(value, type) and issubclass(value, AAZHttpOperation)
               and value.CLIENT_TYPE in (data_plane.DATA_PLANE_CLIENT, data_plane.AGENT_API_CLIENT)
               for value in (getattr(command_cls, name) for name in dir(command_cls)))


class _Credential:
    def get_token(self, *scopes, **kwargs):
        del kwargs
        token = {ARM_SCOPE: "arm-token", DATA_PLANE_SCOPE: DATA_PLANE_TOKEN}[scopes[0]]
        return AccessToken(token, int(time.time()) + 3600)


class EndOfInput(io.StringIO):
    """Stdin from NUL on Windows: Python reports it as a terminal, so knack asks its question, and reading the answer
    gives the end of input."""

    def isatty(self):
        return True


def no_answer():
    """Ways a question gets no answer: no terminal, and stdin at its end."""
    return (patch("knack.prompting.prompt_y_n", side_effect=NoTTYException), patch("sys.stdin", EndOfInput()))


class AgentApiTestCase(unittest.TestCase):
    """Runs 'az sre ...' CLI commands through the real Azure CLI against a fake ARM and a fake agent API."""

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        config_dir = stack.enter_context(tempfile.TemporaryDirectory())
        stack.enter_context(patch.dict(os.environ, {
            "AZURE_CONFIG_DIR": config_dir,
            "AZURE_CORE_COLLECT_TELEMETRY": "no",
            "AZURE_CORE_USE_COMMAND_INDEX": "no",
            "AZURE_CORE_ONLY_SHOW_ERRORS": "no",
            "AZURE_EXTENSION_USE_DYNAMIC_INSTALL": "no",
        }))
        stack.enter_context(patch("azure.cli.core._config.GLOBAL_CONFIG_DIR", config_dir))
        extension = DevExtension("sre", str(Path(__file__).resolve().parents[3]))
        stack.enter_context(patch.object(extension, "get_metadata", return_value={"version": "1.0.0b1"}))
        stack.enter_context(patch("azure.cli.core.extension.get_extensions", return_value=[extension]))
        stack.enter_context(patch("azure.cli.core.MainCommandsLoader._load_modules", return_value=[]))
        stack.enter_context(patch("azure.cli.core.util.handle_version_update"))
        stack.enter_context(patch("azure.cli.core.util.show_updates_available"))
        stack.enter_context(patch(
            "azure.cli.core.commands.client_factory.get_subscription_id", return_value=SUBSCRIPTION))
        stack.enter_context(patch(
            "azure.cli.core._profile.Profile.get_login_credentials",
            return_value=(_Credential(), SUBSCRIPTION, "tenant"),
        ))
        stack.enter_context(patch("requests.adapters.HTTPAdapter.send", side_effect=self._send))
        # Replace only the time modules the commands use, so their waits are counted and azure-core's clock is left
        # alone, and skip azure-core's retry waits, which go through the transport. agent_api's waits before sending
        # a request again are counted apart from the commands' own.
        self.sleep = Mock(side_effect=self._wait)
        # The fake clock that _use_a_fake_clock starts, and how far each wait moves it; None while the CLI commands
        # read the real clock.
        self._clock = None
        self._step = None
        stack.enter_context(patch.object(
            data_plane, "time", types.SimpleNamespace(sleep=self.sleep, monotonic=time.monotonic)))
        self.retry_waits = Mock()
        stack.enter_context(patch.object(agent_api, "time", types.SimpleNamespace(sleep=self.retry_waits)))
        stack.enter_context(patch("azure.core.pipeline.transport.HttpTransport.sleep"))
        self.requests = []
        # The (connect, read) timeout of each request, in the same order.
        self.timeouts = []
        self.endpoint = ENDPOINT
        # What the ARM lookup of the agent answers: (status, body).
        self.arm = None
        # What ARM answers for its other paths, such as the agent's connectors: path -> (status, body).
        self.arm_routes = {}
        # (method, path) -> responses, each (status, body[, content type[, headers]]), an exception to raise, or a
        # function that returns one from the request's query; the last one repeats.
        self.routes = {}

    def _route(self, method, path, *responses):
        self.routes[(method, path)] = list(responses)

    def _use_a_fake_clock(self, step=None):
        """Make the commands' waits move a clock that their time.monotonic reads, instead of waiting: by the seconds
        each wait asks for, or by step. Returns the clock, a list holding the time, so that a test can move it too, as
        a request that takes a while would."""
        clock = [0.0]
        self._clock, self._step = clock, step
        data_plane.time.monotonic = lambda: clock[0]
        return clock

    def _wait(self, seconds):
        """The CLI commands' time.sleep. It takes no time and moves the fake clock, if there is one. It fails for a
        negative wait, as time.sleep does, and fails the test once a CLI command has waited more than MAX_WAITS
        times."""
        if seconds < 0:
            raise ValueError("sleep length must be non-negative")
        if self.sleep.call_count > MAX_WAITS:
            raise _RunawayLoop(f"A CLI command waited more than {MAX_WAITS} times, so a loop in it doesn't stop.")
        if self._clock is not None:
            self._clock[0] += self._step or seconds

    def _send(self, request, **kwargs):
        if len(self.requests) >= MAX_REQUESTS:
            raise _RunawayLoop(f"A CLI command sent more than {MAX_REQUESTS} requests, so a loop in it doesn't stop.")
        self.requests.append(request)
        self.timeouts.append(kwargs.get("timeout"))
        url = urlparse(request.url)
        content_type, headers = "application/json", {}
        if url.hostname == "management.azure.com":
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.headers["Authorization"], "Bearer arm-token")
            if url.path in self.arm_routes:
                status, body = self.arm_routes[url.path]
            else:
                self.assertEqual(url.path, AGENT_ID)
                status, body = self.arm or (
                    200, {"location": "eastus2", "properties": {"agentEndpoint": self.endpoint}})
        else:
            self.assertEqual(f"https://{url.hostname}", ENDPOINT)
            self.assertEqual(request.headers["Authorization"], f"Bearer {DATA_PLANE_TOKEN}")
            self.assertNotIn("api-version", url.query)
            responses = self.routes[(request.method, url.path)]
            response = responses.pop(0) if len(responses) > 1 else responses[0]
            if isinstance(response, BaseException):
                raise response
            if callable(response):
                response = response(parse_qs(url.query))
            status, body, *rest = response
            content_type = rest[0] if rest and rest[0] else content_type
            headers = rest[1] if len(rest) > 1 else headers
        response = Response()
        response.status_code = status
        response.headers.update(headers)
        if body is None:
            response._content = b""  # pylint: disable=protected-access
        else:
            response._content = (  # pylint: disable=protected-access
                body if isinstance(body, bytes) else json.dumps(body).encode())
            response.headers["Content-Type"] = content_type
        response.raw = io.BytesIO(response.content)
        response.request = request
        response.url = request.url
        return response

    def _run(self, *arguments, target=TARGET, group="thread"):
        output, errors, printed = io.StringIO(), io.StringIO(), io.StringIO()
        capture = logging.StreamHandler(errors)
        capture.setLevel(logging.WARNING)
        with redirect_stdout(output), redirect_stderr(printed), \
                patch.object(logging.getLogger("cli"), "handlers", [capture]):
            try:
                code = get_default_cli().invoke(["sre", *group.split(), *arguments, *target], out_file=output)
            except SystemExit as ex:
                # Azure CLI exits this way when it rejects the arguments.
                code = ex.code
        # What the command printed to stderr apart from its log, such as the advice Azure CLI gives with an error.
        self.stderr = printed.getvalue()
        return code, output.getvalue(), errors.getvalue()

    def _invoke(self, *arguments, **kwargs):
        code, output, errors = self._run(*arguments, **kwargs)
        self.assertEqual(code, 0, errors)
        return json.loads(output) if output.strip() else None

    def _table(self, *arguments, **kwargs):
        """The header's column names, in order, and the rows a CLI command prints with -o table, each by its
        column's name. The dashes under the header mark the columns."""
        code, output, errors = self._run(*arguments, "-o", "table", **kwargs)
        self.assertEqual(code, 0, errors)
        header, dashes, *rows = output.splitlines()
        starts = [match.start() for match in re.finditer(r"-+", dashes)]

        def cells(line):
            return [line[start:end].strip() for start, end in zip(starts, [*starts[1:], None])]
        columns = cells(header)
        return columns, [dict(zip(columns, cells(row))) for row in rows]

    def _calls(self):
        """(method, path, query) of each agent API request."""
        return [(r.method, urlparse(r.url).path, parse_qs(urlparse(r.url).query))
                for r in self.requests if urlparse(r.url).hostname != "management.azure.com"]

    def _arm_lookups(self):
        return sum(urlparse(r.url).hostname == "management.azure.com" for r in self.requests)

    def _assert_same_items(self, actual, expected):
        """assertEqual for lists of thousands of items, without unittest's diff of them, which takes minutes: says
        how many there are and where they first differ."""
        if actual != expected:
            first = next((index for index, (item, wanted) in enumerate(zip(actual, expected)) if item != wanted),
                         min(len(actual), len(expected)))
            self.fail(f"{len(actual)} items, expected {len(expected)}; they first differ at index {first}: "
                      f"{actual[first:first + 1]} instead of {expected[first:first + 1]}")


class ThreadCommandTests(AgentApiTestCase):

    def test_list_sends_the_newest_first_order_unless_told_otherwise(self):
        # Without orderby the service lists the oldest threads first.
        self._route("GET", THREADS, (200, {"value": [{"id": THREAD, "futureField": {"kept": True}}]}))
        self.assertEqual(self._invoke("list"), [{"id": THREAD, "futureField": {"kept": True}}])
        self._invoke("list", "--orderby", "createdTimestamp")
        self.assertEqual([call[2] for call in self._calls()], [
            {"orderby": ["modifiedTimestamp desc"], "top": ["26"]}, {"orderby": ["createdTimestamp"], "top": ["26"]}])

    def test_list_joins_title_contains_to_the_filter(self):
        self._route("GET", THREADS, (200, {"value": []}))
        self._invoke("list", "--top", "5", "--skip", "10", "--filter", "source eq 'Incident'",
                     "--title-contains", "O'Brien")
        self.assertEqual(self._calls()[0][2], {
            "orderby": ["modifiedTimestamp desc"], "top": ["6"], "skip": ["10"],
            "filter": ["(source eq 'Incident') and contains(tolower(title),'o''brien')"]})

    def test_list_warns_when_there_are_more_threads_than_top(self):
        # The API gives no nextLink or total, so the CLI asks for one thread more than --top.
        threads = [{"id": _numbered_id(number)} for number in range(3)]
        self._route("GET", THREADS, _pages(threads))
        code, output, errors = self._run("list", "--top", "2")
        self.assertEqual((code, json.loads(output)), (0, threads[:2]), errors)
        self.assertIn("There are more threads than the 2 listed. Run the same CLI command with --skip 2 to list the "
                      "next ones, or with a larger --top.", errors)
        # No warning when the threads end at exactly --top, when the request is capped at the largest top, or for
        # --top 0, which still asks for none.
        for top, listed in (("3", threads), ("2147483647", threads), ("0", [])):
            with self.subTest(top=top):
                code, output, errors = self._run("list", "--top", top)
                self.assertEqual((code, json.loads(output)), (0, listed), errors)
                self.assertNotIn("more threads", errors)
        self.assertEqual([call[2]["top"] for call in self._calls()], [["3"], ["4"], ["2147483647"], ["0"]])

    def test_list_pages_through_thousands_of_threads(self):
        # Following each warning's --skip value lists every thread once, in the service's order.
        threads = [{"id": _numbered_id(number), "title": f"Thread {number}"} for number in range(2500)]
        self._route("GET", THREADS, _pages(threads))
        listed, skips = [], ["0"]
        for _ in range(5):
            code, output, errors = self._run("list", "--top", "1000", "--skip", skips[-1])
            self.assertEqual(code, 0, errors)
            listed.extend(json.loads(output))
            more = re.search(r"--skip (\d+)", errors)
            if not more:
                break
            skips.append(more.group(1))
        self._assert_same_items(listed, threads)
        # The last page doesn't warn: a warning there would send one more, empty, request and still list the same.
        self.assertEqual(skips, ["0", "1000", "2000"])

    def test_list_needs_attention_lists_every_item_waiting(self):
        # The items aren't paged, so every one is listed.
        items = [{"threadId": THREAD, "pendingOn": "Approval, CliExecution", "executionId": str(number)}
                 for number in range(30)]
        self._route("GET", f"{THREADS}/needsAttention", (200, {"value": items}))
        self.assertEqual(self._invoke("list-needs-attention"), items)
        self.assertEqual(self._calls(), [("GET", f"{THREADS}/needsAttention", {})])

    def test_list_tables_show_the_ids_the_other_commands_take(self):
        # Azure CLI's default table leaves out a field named id, and these timestamps read 0001-01-01 on every thread
        # seen.
        thread = {"id": THREAD, "title": "Checkout latency", "source": "Conversation", "type": "Prod",
                  "createdTimestamp": "2026-12-07T22:41:31.1151441Z",
                  "modifiedTimestamp": "2026-12-07T22:47:50.0081525Z", "evaluatedTimestamp": "0001-01-01T00:00:00",
                  "trajectoryGeneratedTimestamp": "0001-01-01T00:00:00", "startHookExecuted": True,
                  "threadOrigin": "UserInitiated"}
        self._route("GET", THREADS, (200, {"value": [thread]}))
        self.assertEqual(self._table("list"), (["ThreadId", "Source", "Modified", "Title"], [{
            "ThreadId": THREAD, "Source": "Conversation", "Modified": "2026-12-07T22:47:50Z",
            "Title": "Checkout latency"}]))

        approval = "00000000-0000-4000-8000-0000000000e1"
        # A question has no agent command, so no approval ID. Azure CLI's table leaves out an empty cell, and would
        # take the column from the next row, at the end. A tool approval's item, as a live check returned it, doesn't
        # name the approval either, so its row points to 'approval list', which does.
        self._route("GET", f"{THREADS}/needsAttention", (200, {"value": [
            {"threadId": _numbered_id(2), "title": "Pick a color", "source": "Conversation", "pendingOn": "Question",
             "pendingSince": "2026-12-07T22:49:02.1849154Z"},
            {"threadId": THREAD, "title": "Tag update", "source": "Conversation", "pendingOn": "Approval, CliExecution",
             "pendingSince": "2026-12-07T22:48:30.2817066Z", "executionId": approval,
             "executionType": "azCliExecution"},
            {"threadId": _numbered_id(3), "title": "Azure CLI Tag Update Request", "source": "Conversation",
             "pendingOn": "Approval", "pendingSince": "2026-12-09T23:06:09.5649013Z",
             "reason": "Permission rule requires approval for this tool.", "executionId": None,
             "executionType": None}]}))
        self.assertEqual(self._table("list-needs-attention"), (["ThreadId", "ApprovalId", "PendingOn", "Title"], [
            {"ThreadId": _numbered_id(2), "ApprovalId": "", "PendingOn": "Question", "Title": "Pick a color"},
            {"ThreadId": THREAD, "ApprovalId": approval, "PendingOn": "Approval, CliExecution",
             "Title": "Tag update"},
            {"ThreadId": _numbered_id(3), "ApprovalId": "(see az sre approval list)", "PendingOn": "Approval",
             "Title": "Azure CLI Tag Update Request"}]))

    def test_bad_paging_values_are_rejected_before_sending(self):
        # The service answers these with 500 and a web page.
        for option, value in (("--top", "-1"), ("--top", "abc"), ("--skip", "-5"), ("--top", "2147483648")):
            with self.subTest(option=option, value=value):
                self.requests.clear()
                code, _, errors = self._run("list", option, value)
                self.assertNotEqual(code, 0)
                self.assertIn(option, errors)
                self.assertEqual(self.requests, [])

    def test_show_rejects_a_thread_id_that_isnt_a_guid(self):
        code, _, errors = self._run("show", "--thread-id", "id/with space")
        self.assertNotEqual(code, 0)
        self.assertIn("is not a valid GUID", errors)
        self.assertEqual(self.requests, [])

    def test_agent_url_skips_the_arm_lookup(self):
        # -g is ignored with --agent-url, so a configured default group doesn't get in the way.
        self._route("GET", f"{THREADS}/{THREAD}", (200, {"id": THREAD}))
        self._route("GET", MESSAGES, (200, {"value": [], "state": "Idle"}))
        self.assertEqual(self._invoke("show", "-t", THREAD, target=("--agent-url", f"{ENDPOINT}/ignored", "-g", "rg")),
                         {"id": THREAD, "state": "Idle"})
        self.assertEqual(self._arm_lookups(), 0)

    def test_show_adds_the_threads_run_state(self):
        # The thread has no run state; the list of its messages has it, and top=0 reads it without the messages.
        self._route("GET", f"{THREADS}/{THREAD}", (200, {"id": THREAD, "status": {"actionsStatus": None}}))
        self._route("GET", MESSAGES, (200, {"value": [], "state": "PendingApproval"}))
        self.assertEqual(self._invoke("show", "-t", THREAD),
                         {"id": THREAD, "status": {"actionsStatus": None}, "state": "PendingApproval"})
        self.assertEqual(self._calls()[1], ("GET", MESSAGES, {"top": ["0"], "skip": ["0"]}))
        # A state the service gives the thread itself is kept.
        self._route("GET", f"{THREADS}/{THREAD}", (200, {"id": THREAD, "state": "Archived"}))
        self.assertEqual(self._invoke("show", "-t", THREAD), {"id": THREAD, "state": "Archived"})

    def test_hook_enable_and_disable_print_the_hook_and_name_an_unknown_one(self):
        hooks = f"{THREADS}/{THREAD}/hooks"
        listed = [{"name": "system__readonly_guard", "activationMode": "required", "isActive": True},
                  {"name": "compliance-check", "activationMode": "ondemand", "isActive": True}]
        self._route("GET", hooks, (200, {"hooks": listed}))
        self.assertEqual(self._invoke("hook", "list", "-t", THREAD), listed)
        # The service ignores the case of the hook's name, and answers with a message, not the hook.
        self._route("POST", f"{hooks}/Compliance-Check/activate",
                    (200, {"message": "Hook 'Compliance-Check' activated for thread"}))
        self.assertEqual(self._invoke("hook", "enable", "-t", THREAD, "-n", "Compliance-Check"), listed[1])
        # An unknown hook and a missing thread both get 404, with different bodies.
        self._route("POST", f"{hooks}/nope/deactivate", (404, {"error": "Hook 'nope' not found."}))
        code, _, errors = self._run("hook", "disable", "-t", THREAD, "-n", "nope")
        self.assertEqual(code, 3)
        self.assertIn(f"Hook 'nope' wasn't found on the agent. 'az sre thread hook list --thread-id {THREAD}'", errors)
        self._route("POST", f"{hooks}/nope/deactivate", (404, NOT_FOUND, "application/problem+json"))
        code, _, errors = self._run("hook", "disable", "-t", THREAD, "-n", "nope")
        self.assertEqual(code, 3)
        self.assertIn(f"Thread '{THREAD}' wasn't found on the agent.", errors)

    def test_hook_enable_and_disable_refuse_a_name_that_changes_the_route(self):
        # requests drops '.' and '..' path segments, so 'enable -n ..' would send POST .../threads/<id>/activate.
        for verb in ("enable", "disable"):
            for name in ("", ".", ".."):
                with self.subTest(verb=verb, name=name):
                    code, _, errors = self._run("hook", verb, "-t", THREAD, "-n", name)
                    self.assertNotEqual(code, 0)
                    self.assertIn("isn't a valid hook name", errors)
        self.assertEqual(self.requests, [])

    def test_every_route_refuses_a_path_value_that_changes_it(self):
        # Not only the CLI commands that check a name themselves: a value that goes in any route's path, such as
        # --subagent in the route that 'thread create' and 'send' check it with, is refused before the request is sent
        # if it's empty or only dots, which requests drops, or holds '/', '\' or control characters. (--thread-id
        # takes only a GUID.)
        for command in (("create", "--message", "Hi"), ("send", "-t", THREAD, "--message", "Hi")):
            for subagent in (".", "..", "a/b", "a\\b"):
                with self.subTest(command=command[0], subagent=subagent):
                    self.requests.clear()
                    code, _, errors = self._run(*command, "--subagent", subagent)
                    self.assertNotEqual(code, 0)
                    self.assertIn(f"{subagent!r} isn't a valid value for --subagent: it can't be empty or only "
                                  "dots, or contain '/', '\\' or control characters.", errors)
                    self.assertEqual(self._calls(), [])

    def test_download_file_saves_the_file_the_agents_reply_links(self):
        # The reply links /api/files/<path>, which gets 400 as written; the path works after the thread's ID, with its
        # slashes. The pipeline would fail to decode a type such as image/png, and a web page is a file here.
        content = b"\x89PNG\r\n\x1a\n<!doctype html>"
        path = f"/api/files/{THREAD}/tmp/ThreadFiles/{THREAD}/my%20chart.png"
        self._route("GET", path, (200, content, "image/png"))
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        folder = directory.name
        target = os.path.join(folder, "chart.png")
        link = f"/api/files/tmp/ThreadFiles/{THREAD}/my%20chart.png"
        self.assertEqual(self._invoke("download-file", "-t", THREAD, "--name", link, "--file", target),
                         {"file": target, "size": len(content), "contentType": "image/png"})
        with open(target, "rb") as file:
            self.assertEqual(file.read(), content)
        self.assertEqual(self.requests[-1].headers["Accept"], "*/*")
        # The same file by a URL whose path starts with the thread's ID, or by its path in the thread, which isn't
        # a link, so it isn't unquoted.
        for name in (f"{ENDPOINT}/api/files/{THREAD}/tmp/ThreadFiles/{THREAD}/my%20chart.png?exactPath=true",
                     f"tmp/ThreadFiles/{THREAD}/my chart.png"):
            self._invoke("download-file", "-t", THREAD, "--name", name, "--file", target, "--overwrite")
        self.assertEqual([call[1] for call in self._calls()], [path] * 3)
        # Nothing is sent for a file that's there, a memory, another thread's file or a path out of the thread.
        self.requests.clear()
        other = os.path.join(folder, "other.png")
        for name, file, expected in (
                ("chart.png", target, "already exists. Use --overwrite to replace it."),
                ("/api/files/memories/synthesizedKnowledge/x.md", other, "is one of the agent's memories"),
                (f"/api/files/{EMPTY_ID}/x.png", other, f"is a file in thread '{EMPTY_ID}', not in thread"),
                # The reply's link to another thread's file names that thread after tmp/ThreadFiles/.
                (f"/api/files/tmp/ThreadFiles/{EMPTY_ID}/x.png", other,
                 f"is a file in thread '{EMPTY_ID}', not in thread '{THREAD}'. Use --thread-id {EMPTY_ID}."),
                (f"/api/files/{THREAD}/tmp/threadfiles/{EMPTY_ID}/x.png", other,
                 f"is a file in thread '{EMPTY_ID}', not in thread '{THREAD}'. Use --thread-id {EMPTY_ID}."),
                ("tmp/../../x.png", other, "isn't a file's name, its path in the thread or the link to it")):
            with self.subTest(name=name):
                code, _, errors = self._run("download-file", "-t", THREAD, "--name", name, "--file", file)
                self.assertNotEqual(code, 0)
                self.assertIn(expected, errors)
        self.assertEqual(self.requests, [])
        # A missing file and a missing thread get the same 404.
        self._route("GET", f"/api/files/{THREAD}/nope.png", (404, NOT_FOUND, "application/problem+json"))
        code, _, errors = self._run("download-file", "-t", THREAD, "--name", "nope.png", "--file", other)
        self.assertEqual(code, 3)
        self.assertIn(f"The agent has no file 'nope.png' in thread '{THREAD}', or the thread doesn't exist.", errors)
        self.assertFalse(os.path.exists(other))

    def test_download_file_needs_a_folder_that_exists_and_says_why_saving_failed(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        # A folder that doesn't exist is refused before anything is sent, rather than after the download.
        missing = os.path.join(directory.name, "missing", "chart.png")
        code, _, errors = self._run("download-file", "-t", THREAD, "--name", "chart.png", "--file", missing)
        self.assertEqual(code, 1)
        self.assertIn(f"The folder of --file '{missing}' doesn't exist.", errors)
        self.assertEqual(self.requests, [])
        # A file that can't be written after the download, as in a folder the caller can't write to, gets the reason
        # rather than Azure CLI's unexpected error.
        self._route("GET", f"/api/files/{THREAD}/chart.png", (200, b"\x89PNG", "image/png"))
        target = os.path.join(directory.name, "chart.png")
        with patch("azext_sre.data_plane.open", side_effect=PermissionError(13, "Permission denied"), create=True):
            code, _, errors = self._run("download-file", "-t", THREAD, "--name", "chart.png", "--file", target)
        self.assertEqual(code, 1)
        self.assertIn(f"Couldn't save the file to '{target}': Permission denied.", errors)
        self.assertFalse(os.path.exists(target))

    def test_download_file_leaves_no_partial_file_when_saving_fails(self):
        # The file is written beside --file and then moved into place, so a write that fails partway, as on a full
        # disk, leaves no partial file at --file, and keeps the file --overwrite would replace.
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        content = b"\x89PNG" + b"x" * 64
        self._route("GET", f"/api/files/{THREAD}/chart.png", (200, content, "image/png"))
        target = os.path.join(directory.name, "chart.png")
        real_open = open

        class FullDisk:
            """A file being written that takes half of what it's given, then fails."""

            def __init__(self, handle):
                self.handle = handle

            def write(self, data):
                self.handle.write(data[:len(data) // 2])
                self.handle.flush()
                raise OSError(28, "No space left on device")

            def __enter__(self):
                return self

            def __exit__(self, *details):
                self.handle.close()

        def full_disk(file, mode="r", *args, **kwargs):
            handle = real_open(file, mode, *args, **kwargs)
            return FullDisk(handle) if "w" in mode or "x" in mode else handle
        for there in (None, b"mine"):
            with self.subTest(overwrite=there is not None):
                if there:
                    with open(target, "wb") as file:
                        file.write(there)
                with patch("azext_sre.data_plane.open", full_disk, create=True):
                    code, _, errors = self._run("download-file", "-t", THREAD, "--name", "chart.png", "--file", target,
                                                *(("--overwrite",) if there else ()))
                self.assertEqual(code, 1)
                self.assertIn(f"Couldn't save the file to '{target}': No space left on device.", errors)
                if there:
                    with open(target, "rb") as file:
                        self.assertEqual(file.read(), there)
                self.assertEqual(os.listdir(directory.name), ["chart.png"] if there else [])

        # Without --overwrite, a file that appears at --file after every check, here while the download is written
        # beside it, stays as it is.
        os.remove(target)

        def appears(file, mode="r", *args, **kwargs):
            if file != target and "x" in mode:
                with real_open(target, "wb") as theirs:
                    theirs.write(b"theirs")
            return real_open(file, mode, *args, **kwargs)
        with patch("azext_sre.data_plane.open", appears, create=True):
            code, _, errors = self._run("download-file", "-t", THREAD, "--name", "chart.png", "--file", target)
        self.assertEqual(code, 1)
        self.assertIn(f"File '{target}' already exists. Use --overwrite to replace it.", errors)
        with open(target, "rb") as file:
            self.assertEqual(file.read(), b"theirs")
        self.assertEqual(os.listdir(directory.name), ["chart.png"])

    def test_target_options_are_checked_before_sending(self):
        for target, expected in (
                (("--agent-url", ENDPOINT, "--agent-name", "myagent"),
                 "can't be combined with --agent-name. Provide --resource-group and --agent-name, or --agent-url"),
                (("--agent-url", "http://myagent.hash.eastus2.azuresre.ai"), "must be an https agent endpoint"),
                (("--agent-name", "myagent"), "Provide --resource-group and --agent-name, or --agent-url")):
            with self.subTest(target=target):
                self.requests.clear()
                code, _, errors = self._run("show", "-t", THREAD, target=target)
                self.assertNotEqual(code, 0)
                self.assertIn(expected, errors)
                self.assertEqual(self.requests, [])

    def test_agent_without_an_endpoint_yet_is_explained(self):
        # The endpoint is missing while the agent is provisioning; a null or empty one is read the same way.
        for properties in ({"provisioningState": "Creating"}, {"agentEndpoint": None}, {"agentEndpoint": ""}):
            with self.subTest(properties=properties):
                self.requests.clear()
                self.arm = (200, {"location": "eastus2", "properties": properties})
                code, _, errors = self._run("show", "-t", THREAD)
                self.assertEqual(code, 1)
                self.assertIn("Agent 'myagent' has no 'agentEndpoint' yet", errors)
                self.assertEqual(self._calls(), [])

    def test_arm_lookup_errors_keep_azure_clis_message(self):
        self.arm = (404, {"error": {"code": "ResourceNotFound", "message": "Agent myagent was not found."}})
        code, _, errors = self._run("show", "-t", THREAD)
        self.assertEqual(code, 3)
        self.assertIn("Agent myagent was not found.", errors)
        self.assertNotIn("wasn't found on the agent", errors)
        self.assertEqual(self._calls(), [])

    def test_untrusted_agent_endpoint_gets_no_token(self):
        # An endpoint with braces would also break the client, whose base URL is a format template.
        for endpoint in ("https://attacker.example", "http://myagent.hash.eastus2.azuresre.ai",
                         "https://attacker.example\\@myagent.hash.eastus2.azuresre.ai",
                         "https://{agent}.hash.eastus2.azuresre.ai"):
            with self.subTest(endpoint=endpoint):
                self.requests.clear()
                self.endpoint = endpoint
                code, _, errors = self._run("show", "--thread-id", THREAD)
                self.assertNotEqual(code, 0)
                self.assertIn("not an https endpoint on *.azuresre.ai", errors)
                self.assertEqual(len(self.requests), 1, "only the ARM lookup may be sent")

    def test_every_exposed_command_on_the_agents_api_gets_the_agent_checks(self):
        # The endpoint check above, the refused redirects and agent_api's rules come from _AgentDataPlaneCommand.
        # commands.py exposes a generated command that has no subclass in data_plane.py too, so a new route would
        # reach users without them. This reads the command table az builds.
        with_checks = data_plane._AgentDataPlaneCommand  # pylint: disable=protected-access
        table = COMMAND_LOADER_CLS(cli_ctx=get_default_cli()).load_command_table(None)
        on_agent_api = sorted(name for name, command in table.items() if _sends_to_agent_api(type(command)))
        self.assertIn("sre thread list-needs-attention", on_agent_api)  # The scan finds the agent's commands.
        self.assertEqual([name for name in on_agent_api if not isinstance(table[name], with_checks)], [])

    def test_redirects_are_not_followed(self):
        # azure-core keeps the token from a redirect to another host, but some versions send it again on a retry.
        self._route("GET", f"{THREADS}/{THREAD}", (302, None, None, {"Location": "https://attacker.example/x"}))
        code, _, errors = self._run("show", "-t", THREAD)
        self.assertNotEqual(code, 0)
        self.assertIn("answered 302", errors)
        self.assertEqual([urlparse(r.url).hostname for r in self.requests if "Authorization" in r.headers],
                         ["management.azure.com", "myagent.hash.eastus2.azuresre.ai"])

    def test_only_safe_requests_are_retried(self):
        # The service answers bad OData with a 500, and a resent create could start the agent twice.
        self._route("GET", THREADS, (500, b"<!doctype html>", "text/html"))
        self._run("list", "--filter", "bogus eq 1")
        self._route("POST", THREADS, (503, {"error": "Service unavailable"}))
        self._run("create", "--message", "Why?")
        self.retry_waits.assert_not_called()
        # A GET is sent again after throttling or a gateway error, waiting longer each time.
        self._route("GET", f"{THREADS}/{THREAD}", (429, None), (503, None), (200, {"id": THREAD}))
        self._route("GET", MESSAGES, (200, {"value": [], "state": "Idle"}))
        code, output, errors = self._run("show", "-t", THREAD)
        self.assertEqual(code, 0, errors)
        self.assertEqual(json.loads(output), {"id": THREAD, "state": "Idle"})
        self.assertIn("The agent's API answered 503; trying again in 10 seconds.", errors)
        self.assertEqual([call.args for call in self.retry_waits.call_args_list], [(5,), (10,)])
        self.assertEqual([call[:2] for call in self._calls()], [
            ("GET", THREADS), ("POST", THREADS), *[("GET", f"{THREADS}/{THREAD}")] * 3, ("GET", MESSAGES)])

    def test_a_post_is_retried_when_the_service_asks(self):
        self._route("POST", THREADS, (503, {"error": "Busy"}, None, {"Retry-After": "1"}),
                    (429, {"error": "Busy"}, None, {"Retry-After": "3600"}), (201, {"id": THREAD}))
        self.assertEqual(self._invoke("create", "--message", "Why?", "--no-wait"), {"threadId": THREAD, "id": THREAD})
        self.assertEqual([call[:2] for call in self._calls()], [("POST", THREADS)] * 3)
        # It waits as long as the service asks, up to a minute.
        self.assertEqual([call.args for call in self.retry_waits.call_args_list], [(1,), (60,)])

    def test_a_post_is_not_sent_again_after_a_502_or_504(self):
        # A 502 or 504 can come back after the agent got the request, so even with Retry-After, sending a create again
        # could start a second thread. A 429 or 503 with Retry-After is sent again (see the test above).
        for status in (502, 504):
            with self.subTest(status=status):
                self.requests.clear()
                self._route("POST", THREADS, (status, {"error": "Gateway"}, None, {"Retry-After": "1"}),
                            (201, {"id": THREAD}))
                code, _, errors = self._run("create", "--message", "Why?", "--no-wait")
                self.assertNotEqual(code, 0)
                self.assertIn(f"The request that starts the thread got {status} (Gateway) from the agent's API",
                              errors)
                self.assertEqual([call[:2] for call in self._calls()], [("POST", THREADS)])
        self.retry_waits.assert_not_called()

    def test_create_and_send_say_what_may_have_arrived_when_its_request_gets_no_clear_answer(self):
        # A gateway's 502 or 504 can come back after the agent got the request, and so can a request that gets no
        # answer at all. Then create and send can't tell whether the thread or the message arrived, and running them
        # again could send it twice, so they say how to check first. A 503 says the service didn't take the request.
        timeout = ReadTimeout("Read timed out.")
        send = ("send", "-t", THREAD, "--message", "And?", "--yes")
        create = ("create", "--message", "Why?")
        message_may = ("from the agent's API, so the message may or may not have reached the agent. Before you run "
                       f"the CLI command again, check with 'az sre thread list-messages --thread-id {THREAD}' with "
                       "the same agent options.")
        thread_may = ("from the agent's API, so the thread may or may not have been created. Before you run the CLI "
                      "command again, check with 'az sre thread list --top 5' with the same agent options.")
        for command, route, answer, said in (
                (send, MESSAGES, (504, None), f"The request that sends the message got 504 (no details) {message_may}"),
                (send, MESSAGES, (502, b"Bad gateway", "text/plain"),
                 f"The request that sends the message got 502 (Bad gateway) {message_may}"),
                (send, MESSAGES, timeout,
                 f"The request that sends the message got no answer (Read timed out.) {message_may}"),
                (create, THREADS, timeout,
                 f"The request that starts the thread got no answer (Read timed out.) {thread_may}"),
                (send, MESSAGES, (503, None), "The agent's API isn't answering (503: no details).")):
            with self.subTest(command=command[0], answer=answer):
                self.requests.clear()
                self._route("POST", route, answer)
                code, output, errors = self._run(*command)
                self.assertEqual((code, output), (1, ""), errors)
                self.assertIn(said, errors)
                self.assertEqual([call[0] for call in self._calls()], ["POST"])

        # Without --yes, send reads the thread before it sends the message. When that read gets no answer, nothing
        # was sent, so the error doesn't say the message may have arrived.
        self.requests.clear()
        self._route("GET", MESSAGES, timeout)
        code, _, errors = self._run("send", "-t", THREAD, "--message", "And?")
        self.assertEqual(code, 1, errors)
        self.assertIn("Read timed out.", errors)
        self.assertNotIn("may or may not", errors)
        self.assertNotIn("POST", [call[0] for call in self._calls()])

    def test_a_web_page_instead_of_data_is_explained(self):
        # The agent's API answers a GET on a route it doesn't have with its web app's page and a 200.
        self._route("GET", f"{THREADS}/{THREAD}", (200, b"<!doctype html>", "text/html"))
        code, _, errors = self._run("show", "-t", THREAD)
        self.assertEqual(code, 1)
        self.assertIn(f"The agent doesn't support 'GET {THREADS}/{THREAD}' (it returned a web page", errors)

    def test_shorthand_values_pass_as_written_the_documented_way(self):
        # AAZ reads a value that starts with a single quote, or is exactly null or ??, as shorthand syntax.
        # docs/text-values.md says to wrap such a value in single quotes and write each single quote in it as '/.
        texts = {"''/kubectl get pods'/ returns nothing'": "'kubectl get pods' returns nothing",
                 "''/yes'/'": "'yes'", "'null'": "null", "'??'": "??", "Why don't pods start?": "Why don't pods start?"}
        self._route("POST", THREADS, (201, {"id": THREAD}))
        self._route("POST", MESSAGES, (201, {"id": THREAD}))
        self._route("GET", MESSAGES, (200, {"value": [], "state": "Idle"}))
        self._route("GET", THREADS, (200, {"value": []}))
        for typed in texts:
            self._invoke("create", "--message", typed, "--no-wait")
            self._invoke("send", "-t", THREAD, "--message", typed, "--no-wait")
        self._invoke("list", "--filter", "''/Incident'/ eq source'", "--title-contains", "''/quoted'/'")
        self.assertEqual([json.loads(r.body) for r in self.requests if r.method == "POST"],
                         [body for text in texts.values() for body in ({"startMessage": {"text": text}}, {"text": text})])
        self.assertEqual(self._calls()[-1][2]["filter"],
                         ["('Incident' eq source) and contains(tolower(title),'''quoted''')"])

        self.requests.clear()
        code, _, errors = self._run("create", "--message", "")
        self.assertNotEqual(code, 0)
        self.assertIn("--message", errors)
        self.assertEqual(self.requests, [])

    def test_create_waits_for_the_reply_and_uses_the_body_id(self):
        self._route("POST", THREADS, (201, {"id": THREAD, "title": "Why"}))
        self._route("GET", MESSAGES,
                    (200, {"value": [], "state": "Processing"}),
                    (200, {"value": [], "state": "Idle"}),
                    (200, {"value": [_message("User", "Why?"), _message("SREAgent", "Because."),
                                     _message("SREAgent", "Done.")], "state": "Idle"}))
        self.assertEqual(self._invoke("create", "--message", "Why?"),
                         {"threadId": THREAD, "state": "Idle", "reply": "Because.\n\nDone."})
        self.assertEqual(self._calls(), [
            ("POST", THREADS, {}),
            ("GET", MESSAGES, {"top": ["0"], "skip": ["0"]}),
            ("GET", MESSAGES, {"top": ["0"], "skip": ["0"]}),
            ("GET", MESSAGES, {"top": ["100"], "skip": ["0"]}),
        ])
        self.assertEqual(json.loads(self.requests[1].body), {"startMessage": {"text": "Why?"}})
        self.assertEqual(self._arm_lookups(), 1)
        self.sleep.assert_called_once_with(1)

    def test_create_waits_for_the_run_to_start(self):
        # The new thread reads Idle until the agent starts on its first message.
        self._route("POST", THREADS, (201, {"id": THREAD}))
        self._route("GET", MESSAGES,
                    (200, {"value": [], "state": "Idle"}),
                    (200, {"value": [_message("User", "Why?")], "state": "Idle"}),
                    (200, {"value": [], "state": "Processing"}),
                    (200, {"value": [], "state": "Idle"}),
                    (200, {"value": [_message("User", "Why?"), _message("SREAgent", "Because.")], "state": "Idle"}))
        self.assertEqual(self._invoke("create", "--message", "Why?"),
                         {"threadId": THREAD, "state": "Idle", "reply": "Because."})
        self.assertEqual([call[2]["top"] for call in self._calls()[1:]], [["0"], ["100"], ["0"], ["0"], ["100"]])

    def test_send_ignores_the_state_left_from_before_the_message(self):
        # The thread still reads Waiting, from the agent's question, until the agent starts on the answer.
        question = _message("SREAgent", "Red or blue?", userQuestion={"question": "Red or blue?", "status": "Pending"})
        self._route("POST", MESSAGES, (201, {"id": "00000000-0000-0000-0000-000000000000", "text": "Blue"}))
        self._route("GET", MESSAGES,
                    (200, {"value": [], "state": "Waiting"}),
                    (200, {"value": [], "state": "Waiting"}),
                    (200, {"value": [_message("User", "Ask me"), question, _message("User", "Blue")],
                           "state": "Waiting"}),
                    (200, {"value": [], "state": "Processing"}),
                    (200, {"value": [], "state": "Idle"}),
                    (200, {"value": [_message("User", "Blue"), _message("SREAgent", "Blue it is.")], "state": "Idle"}))
        with patch("knack.prompting.prompt_y_n") as prompt:
            self.assertEqual(self._invoke("send", "-t", THREAD, "--message", "Blue"),
                             {"threadId": THREAD, "state": "Idle", "reply": "Blue it is."})
        prompt.assert_not_called()  # A message answers the question, so there's nothing to confirm.
        # Once it has found the last user message, it reads the thread from there on.
        self.assertEqual(self._calls()[-1][2], {"top": ["100"], "skip": ["2"]})

    def test_wait_after_send_no_wait_waits_for_the_reply(self):
        # The last message is the user's and the agent hasn't started on it, so the reply before it isn't the answer.
        self._route("GET", MESSAGES,
                    (200, {"value": [], "state": "Idle"}),
                    (200, {"value": [_message("User", "Why?"), _message("SREAgent", "Old."), _message("User", "And?")],
                           "state": "Idle"}),
                    (200, {"value": [], "state": "Idle"}),
                    (200, {"value": [_message("User", "And?"), _message("SREAgent", "New.")], "state": "Idle"}))
        self.assertEqual(self._invoke("wait", "-t", THREAD)["reply"], "New.")

    def test_wait_on_a_long_thread_reads_it_once_then_from_the_last_user_message(self):
        # The API gives no total, so the first check reads the thread from the start to find the last user message;
        # later checks, and the reply, read only from that message on.
        thread = []

        def serve(polls):
            """Answers the state checks (top=0) with polls, each a state and the reply the agent adds by then."""
            polls = iter(polls)

            def answer(query):
                top, skip = int(query["top"][0]), int(query["skip"][0])
                if top:
                    return 200, {"value": thread[skip:skip + top], "state": "Idle"}
                state, reply = next(polls)
                if reply:
                    thread.append(_message("SREAgent", reply))
                return 200, {"value": [], "state": state}
            return answer

        def reads():
            return [int(query["skip"][0]) for _, _, query in self._calls() if query["top"] != ["0"]]

        thread[:] = [*_conversation(2498), _message("User", "And the last one?")]
        self._route("GET", MESSAGES, serve([("Idle", None), ("Idle", None), ("Processing", None),
                                            ("Idle", "That's all.")]))
        self.assertEqual(self._invoke("wait", "-t", THREAD)["reply"], "That's all.")
        self.assertEqual(reads(), [*range(0, 2500, 100), 2498, 2498])

        # When the agent is already working on the last message, the thread is read once, after it has finished.
        thread[:] = [*_conversation(2498), _message("User", "And the last one?")]
        self.requests.clear()
        self._route("GET", MESSAGES, serve([("Processing", None), ("Idle", "That's all.")]))
        self.assertEqual(self._invoke("wait", "-t", THREAD)["reply"], "That's all.")
        self.assertEqual(reads(), [*range(0, 2600, 100)])

    def test_wait_on_a_long_thread_during_an_approved_run_reads_it_once_then_from_the_run(self):
        # While the thread reads PendingApproval, the CLI looks for an agent command that waits or runs anywhere in the
        # thread. Only the first such check reads the whole thread; a later one reads again from the first message whose
        # status can still change, here the agent command that runs, and keeps the messages before it. The reply is read
        # from the last user message on. Each check starts with a request for the state alone.
        def reads_by_check():
            checks = []
            for _, _, query in self._calls():
                if query["top"] == ["0"]:
                    checks.append([])
                else:
                    checks[-1].append(int(query["skip"][0]))
            return checks

        def run(status):
            return _message("SREAgent", "", azCliExecution={"status": status, "command": "az group wait -n rg"})

        ask, answer = _message("User", "Run the wait, then say so."), _message("SREAgent", "Done.")
        # Nothing was sent during the run, so the agent command follows the last user message.
        self._route("GET", MESSAGES, _thread_states(
            ("PendingApproval", [*_conversation(2498), ask, run("Running")]),
            ("PendingApproval", [*_conversation(2498), ask, run("Running")]),
            ("PendingApproval", [*_conversation(2498), ask, run("Running")]),
            ("Processing", [*_conversation(2498), ask, run("Completed")]),
            ("Idle", [*_conversation(2498), ask, run("Completed"), answer])))
        self.assertEqual(self._invoke("wait", "-t", THREAD)["reply"], "Done.")
        self.assertEqual(reads_by_check(), [[*range(0, 2600, 100)], [2499], [2499], [], [2498]])

        # A message was sent during the run, so the agent command comes before the last user message, and the check at
        # the first sign of a start reads from it too, to see whether it still runs.
        sent = _message("User", "And then?")
        self.requests.clear()
        self._route("GET", MESSAGES, _thread_states(
            ("PendingApproval", [*_conversation(2497), ask, run("Running"), sent]),
            ("PendingApproval", [*_conversation(2497), ask, run("Running"), sent]),
            ("Processing", [*_conversation(2497), ask, run("Running"), sent]),
            ("Idle", [*_conversation(2497), ask, run("Running"), sent, answer])))
        self.assertEqual(self._invoke("wait", "-t", THREAD)["reply"], "Done.")
        self.assertEqual(reads_by_check(), [[*range(0, 2600, 100)], [2498], [2498], [2499]])

    def test_wait_reads_again_an_approval_that_still_waited(self):
        # A message sent while the agent waits for an approval cancels it. If a check after the message reads the
        # approval while it still waits, a later check reads it again, since its status can still change: when the agent
        # then waits for another approval, the warning names only that one.
        ask, sent = _message("User", "Tag the group."), _message("User", "Set the owner instead.")
        owner = "az group update -n rg --set tags.owner=me"
        new = _message("SREAgent", "", azCliExecution={"status": "Pending", "command": owner})
        tag = "az group update -n rg --set tags.env=test"
        approvals = {
            "an agent command": (_message("SREAgent", "", azCliExecution={"status": "Pending", "command": tag}),
                                 _message("SREAgent", "", azCliExecution={"status": "Cancelled", "command": tag}), tag),
            "a tool call": (_tool_approval("RestartContainerApp"),
                            _tool_approval("RestartContainerApp", status="Cancelled"), "RestartContainerApp"),
        }
        for name, (waiting, cancelled, named) in approvals.items():
            with self.subTest(approval=name):
                self._route("GET", MESSAGES, _thread_states(
                    ("PendingApproval", [ask, waiting, sent]), ("Processing", [ask, cancelled, sent]),
                    ("PendingApproval", [ask, cancelled, sent, new])))
                code, _, errors = self._run("wait", "-t", THREAD)
                self.assertEqual(code, 0, errors)
                self.assertIn(f"before it runs:\n  {owner}", errors)
                self.assertNotIn(named, errors)

    def test_wait_checks_again_when_the_agent_stops_before_its_reply_is_listed(self):
        # No live run recorded a thread that read Idle or Waiting, after Processing, before the agent's reply was
        # listed, but a window shorter than the gaps between the reads couldn't be ruled out. So after such a read the
        # CLI checks again for up to REPLY_GRACE_SECONDS, and prints the reply once it's listed: an answer, also after a
        # reasoning summary that came first, or a question, which counts also when only its userQuestion holds it.
        ask = _message("User", "Which group should I tag?")
        reasoning = _message("SREAgent", "**Choosing** I need the group's name.", messageType="Reasoning")
        answer = _message("SREAgent", "Tag rg-web.")
        question = _message("SREAgent", "Which environment?",
                            userQuestion={"question": "Which environment?", "status": "Pending"})
        field_only = {**question, "text": ""}
        asked = f"waiting for your answer on thread '{THREAD}': Which environment?"
        sequences = {
            "Idle, then the answer": ("Idle", [[ask], [ask], [ask, answer]], "Tag rg-web.", []),
            "Idle, with a reasoning summary, then the answer": (
                "Idle", [[ask, reasoning], [ask, reasoning, answer]], "Tag rg-web.", []),
            "Waiting, then the question": ("Waiting", [[ask], [ask, question]], "Which environment?", [asked]),
            "Waiting, with the question in its field only": ("Waiting", [[ask, field_only]], "", [asked]),
        }
        for name, (state, listings, reply, warnings) in sequences.items():
            with self.subTest(sequence=name):
                self.requests.clear()
                self._use_a_fake_clock()
                self._route("GET", MESSAGES, _thread_states(
                    ("Processing", [ask]), *((state, listing) for listing in listings)))
                code, output, errors = self._run("wait", "-t", THREAD)
                self.assertEqual((code, json.loads(output)), (0, {"threadId": THREAD, "state": state, "reply": reply}),
                                 errors)
                logged = notices(errors)
                self.assertEqual(len(logged), len(warnings), logged)
                for line, warning in zip(logged, warnings):
                    self.assertIn(warning, line)

    def test_wait_warns_when_no_reply_is_listed_after_the_agent_stops(self):
        # When no reply is listed by then, the CLI prints the reply as it is, empty, with a warning that names
        # list-messages, rather than wait for one until --timeout. The checks stop at --timeout too.
        ask = _message("User", "Which group should I tag?")
        for timeout, stops_at in ((3600, 1 + data_plane.REPLY_GRACE_SECONDS), (3, 3)):
            with self.subTest(timeout=timeout):
                clock = self._use_a_fake_clock()
                self._route("GET", MESSAGES, _thread_states(("Processing", [ask]), ("Idle", [ask])))
                code, output, errors = self._run("wait", "-t", THREAD, "--timeout", str(timeout))
                self.assertEqual((code, json.loads(output)), (0, {"threadId": THREAD, "state": "Idle", "reply": ""}),
                                 errors)
                self.assertEqual(clock[0], stops_at)
                logged = notices(errors)
                self.assertEqual(len(logged), 1, logged)
                self.assertIn(f"Thread '{THREAD}' reads Idle, but no reply to the last message is listed. Read the "
                              f"thread with 'az sre thread list-messages --thread-id {THREAD}'", logged[0])

    def test_wait_gives_up_when_the_agent_doesnt_start(self):
        self._route("GET", MESSAGES, (200, {"value": [_message("User", "Why?")], "state": "Idle"}))
        self._use_a_fake_clock()
        code, _, errors = self._run("wait", "-t", THREAD, "--interval", "25")
        self.assertNotEqual(code, 0)
        self.assertIn(f"didn't start on the last message in thread '{THREAD}' within 60 seconds", errors)
        self.assertEqual([call.args for call in self.sleep.call_args_list], [(25,), (25,), (10,)])

    def test_create_and_send_say_how_to_keep_waiting_when_the_wait_fails(self):
        # The message is already sent, so running the CLI command again would send it twice. When a request of the wait
        # gets no answer, the error still says so, not that the message may not have arrived.
        self._route("POST", THREADS, (201, {"id": THREAD}))
        self._route("POST", MESSAGES, (201, {"id": EMPTY_ID}))
        for answer, said in (((503, {"error": "Service unavailable"}), "The agent's API isn't answering (503"),
                             (ReadTimeout("Read timed out."), "Read timed out.")):
            self._route("GET", MESSAGES, answer)
            for arguments, done in ((("create", "--message", "Why?"), f"Started thread '{THREAD}'"),
                                    (("send", "-t", THREAD, "--message", "And?", "--yes"),
                                     f"Sent the message to thread '{THREAD}'")):
                with self.subTest(command=arguments[0], answer=answer):
                    self.requests.clear()
                    code, _, errors = self._run(*arguments)
                    self.assertEqual(code, 1)
                    self.assertIn(f"{done}, but waiting for the agent's reply failed: {said}", errors)
                    self.assertNotIn("may or may not", errors)
                    self.assertIn(f"Run 'az sre thread wait --thread-id {THREAD}' with the same agent options",
                                  errors)
                    self.assertEqual([call[0] for call in self._calls()].count("POST"), 1)

        self._route("GET", MESSAGES, KeyboardInterrupt())
        code, _, errors = self._run("create", "--message", "Why?")
        self.assertEqual(code, 1)
        self.assertIn(f"Started thread '{THREAD}'. Run 'az sre thread wait --thread-id {THREAD}'", errors)

    def test_a_failed_wait_keeps_azure_clis_advice_for_the_error(self):
        # The error that says the thread was started keeps its type, so Azure CLI still explains it: here, a proxy
        # that intercepts TLS.
        self._route("POST", THREADS, (201, {"id": THREAD}))
        self._route("GET", MESSAGES, SSLError("certificate verify failed"))
        code, _, errors = self._run("create", "--message", "Why?")
        self.assertEqual(code, 1)
        self.assertIn(f"Started thread '{THREAD}', but waiting for the agent's reply failed: certificate verify failed",
                      errors)
        self.assertIn("Certificate verification failed. This typically happens when using Azure CLI behind a proxy",
                      self.stderr)

    def test_create_waits_as_long_as_thread_wait_does_by_default(self):
        # 'thread create' runs 'thread wait' with its defaults: a check every second, for up to an hour.
        self._route("POST", THREADS, (201, {"id": THREAD}))
        self._route("GET", MESSAGES, (200, {"value": [], "state": "Processing"}))
        self._use_a_fake_clock(step=1200)
        code, _, errors = self._run("create", "--message", "Why?")
        self.assertEqual(code, 1)
        self.assertIn(f"The agent was still working on thread '{THREAD}' after 3600 seconds.", errors)
        self.assertEqual([call.args for call in self.sleep.call_args_list], [(1,)] * 3)

    def test_create_no_wait_returns_the_new_thread(self):
        # With threadId, the name 'thread send --no-wait' gives the thread's ID, as well as the thread's own id.
        self._route("POST", THREADS, (201, {"id": THREAD, "title": "Why"}))
        self.assertEqual(self._invoke("create", "--message", "Why?", "--no-wait"),
                         {"threadId": THREAD, "id": THREAD, "title": "Why"})
        self.assertEqual([call[:2] for call in self._calls()], [("POST", THREADS)])

    def test_create_table_shows_the_new_threads_id(self):
        # With --no-wait the CLI command prints the new thread, which Azure CLI's default table shows without its ID.
        self._route("POST", THREADS, (201, {
            "id": THREAD, "title": "Why", "source": "Conversation", "type": "Prod", "threadOrigin": "UserInitiated",
            "createdTimestamp": "2026-12-02T23:39:26.3043063Z", "modifiedTimestamp": "2026-12-02T23:39:26.3043064Z",
            "evaluatedTimestamp": "0001-01-01T00:00:00", "trajectoryGeneratedTimestamp": "0001-01-01T00:00:00"}))
        self.assertEqual(self._table("create", "--message", "Why?", "--no-wait"), (
            ["ThreadId", "Source", "Modified", "Title"],
            [{"ThreadId": THREAD, "Source": "Conversation", "Modified": "2026-12-02T23:39:26Z", "Title": "Why"}]))
        # Otherwise it prints the agent's reply with the thread's ID, in the columns 'thread wait' shows it in.
        self._route("GET", MESSAGES,
                    (200, {"value": [], "state": "Processing"}),
                    (200, {"value": [], "state": "Idle"}),
                    (200, {"value": [_message("User", "Why?"), _message("SREAgent", "Because.")], "state": "Idle"}))
        self.assertEqual(self._table("create", "--message", "Why?"), (
            ["Reply", "State", "ThreadId"], [{"Reply": "Because.", "State": "Idle", "ThreadId": THREAD}]))

    def test_create_fails_without_the_new_threads_id(self):
        self._route("POST", THREADS, (201, {"title": "Why"}))
        code, _, errors = self._run("create", "--message", "Why?")
        self.assertEqual(code, 1)
        self.assertIn("The agent didn't return the new thread's ID.", errors)
        self.assertEqual([call[:2] for call in self._calls()], [("POST", THREADS)])

    def test_create_checks_the_subagent_before_starting_the_thread(self):
        self._route("GET", "/api/v2/extendedAgent/agents/triage", (404, NOT_FOUND))
        code, _, errors = self._run("create", "--message", "Why?", "--subagent", "triage")
        self.assertNotEqual(code, 0)
        self.assertIn("Subagent 'triage' doesn't exist", errors)
        self.assertEqual([call[:2] for call in self._calls()], [("GET", "/api/v2/extendedAgent/agents/triage")])

        self.requests.clear()
        code, _, errors = self._run("create", "--message", "Why?", "--subagent", "", "--no-wait")
        self.assertNotEqual(code, 0)
        self.assertIn("--subagent", errors)
        self.assertEqual(self.requests, [])

        self._route("GET", "/api/v2/extendedAgent/agents/triage", (200, {"name": "triage"}))
        self._route("POST", THREADS, (201, {"id": THREAD}))
        self._invoke("create", "--message", "Why?", "--subagent", "triage", "--no-wait")
        self.assertEqual(json.loads(self.requests[-1].body), {"startMessage": {"text": "Why?", "agent": "triage"}})
        self.assertEqual(self._arm_lookups(), 1)

    def test_hints_suit_how_the_agent_was_named(self):
        # With --agent-url, the agent's ARM resource may be out of reach, so the hints point to its owner instead.
        self._route("GET", f"{THREADS}/{THREAD}", (404, None))
        self._route("GET", "/api/v2/extendedAgent/agents/triage", (404, NOT_FOUND))
        for target, stopped, no_subagent in (
                (TARGET, "start it with 'az sre agent start'", "List its subagents with 'az sre subagent list'"),
                (("--agent-url", ENDPOINT), "ask the agent's owner to start it", "Check the name with the agent's owner")):
            with self.subTest(target=target[0]):
                _, _, errors = self._run("show", "-t", THREAD, target=target)
                self.assertIn(stopped, errors)
                # The subagent check runs as a second command, with the endpoint the first one found.
                _, _, errors = self._run("create", "--message", "Why?", "--subagent", "triage", target=target)
                self.assertIn(no_subagent, errors)

    def test_send_to_a_busy_thread_says_to_wait(self):
        self._route("GET", MESSAGES, (200, {"value": [], "state": "Processing"}))
        self._route("POST", MESSAGES, (422, {"message": "The agent is currently busy processing your request."}))
        code, _, errors = self._run("send", "-t", THREAD, "--message", "And?")
        self.assertNotEqual(code, 0)
        self.assertIn(f"az sre thread wait --thread-id {THREAD}", errors)
        self.assertEqual([call[:2] for call in self._calls()], [("GET", MESSAGES), ("POST", MESSAGES)])

    def test_send_asks_before_cancelling_a_pending_approval(self):
        pending = _message("SREAgent", "", azCliExecution={"status": "Pending", "command": "az group update -n rg"})
        tool_call = _message("SREAgent", "", approval={"status": "Pending", "command": "az tag update --tags a=1"})
        self._route("GET", MESSAGES, (200, {"value": [], "state": "PendingApproval"}),
                    (200, {"value": [_message("User", "Tag it"), pending, tool_call], "state": "PendingApproval"}))
        self._route("POST", MESSAGES, (201, {"id": "00000000-0000-0000-0000-000000000000", "text": "Stop"}))
        send = ("send", "-t", THREAD, "--message", "Stop", "--no-wait")
        with patch("knack.prompting.prompt_y_n", return_value=False) as prompt:
            code, _, errors = self._run(*send)
        self.assertNotEqual(code, 0)
        self.assertIn("Operation cancelled", errors)
        self.assertIn(f"approvals on thread '{THREAD}' before it runs:\n  az group update -n rg\n  az tag update --tags "
                      "a=1\nSending a message cancels", prompt.call_args.args[0])
        self.assertNotIn("POST", [call[0] for call in self._calls()])

        # Without a terminal, the error names what the message would cancel, and that --yes cancels it.
        for unanswered in no_answer():
            with self.subTest(unanswered=unanswered.attribute):
                with unanswered:
                    code, _, errors = self._run(*send)
                self.assertNotEqual(code, 0)
                self.assertIn(f"Unable to prompt for confirmation as no tty available. The agent is waiting for "
                              f"approvals on thread '{THREAD}' before it runs:\n  az group update -n rg\n  az tag "
                              "update --tags a=1\nSending a message cancels the pending approvals and the agent "
                              "commands waiting on them, and the agent works on your message instead. To send it "
                              "anyway, which cancels them, use --yes.", errors)
                self.assertNotIn("POST", [call[0] for call in self._calls()])

        with patch("knack.prompting.prompt_y_n", return_value=True):
            self._invoke(*send)
        self.assertEqual(self._calls()[-1][:2], ("POST", MESSAGES))

        self.requests.clear()
        with patch("knack.prompting.prompt_y_n") as prompt:
            self._invoke(*send, "--yes")
        prompt.assert_not_called()
        self.assertEqual([call[:2] for call in self._calls()], [("POST", MESSAGES)])

    def test_send_and_wait_name_every_command_waiting_in_the_thread(self):
        # Like 'approval list', they name an agent command or tool call waiting before the last user message too, and
        # what each waits for: an approval, as a tool call does, or authorization.
        authorizing = _message("SREAgent", "", azCliExecution={"status": "PendingAuthorization",
                                                                "command": "az group update -n rg"})
        self._route("GET", MESSAGES, _pages([
            _message("User", "Tag it"), authorizing, _tool_approval("RestartContainerApp"),
            _message("User", "Any news?"), _message("SREAgent", "Both still wait for a decision.")],
            state="PendingApproval"))
        tool = (f"The agent is waiting for an approval on thread '{THREAD}' before it runs:\n"
                "  RestartContainerApp(revisionName=ca-api--0000001) (approval ID 44444444-5555-4666-8777-888888888888)")
        authorization = f"The agent is waiting on thread '{THREAD}' for authorization to run:\n  az group update -n rg"
        with patch("knack.prompting.prompt_y_n", return_value=False) as prompt:
            self._run("send", "-t", THREAD, "--message", "Stop", "--no-wait")
        self.assertIn(f"{tool}\n{authorization}\nSending a message cancels", prompt.call_args.args[0])

        code, _, errors = self._run("wait", "-t", THREAD)
        self.assertEqual(code, 0, errors)
        self.assertIn(tool, errors)
        self.assertIn(authorization, errors)
        self.assertNotIn("SRE Agent portal", errors)

    def test_send_returns_the_reply_to_the_message(self):
        self._route("POST", MESSAGES, (201, {"id": "00000000-0000-0000-0000-000000000000", "text": "And?"}))
        self._route("GET", MESSAGES, (200, {"value": [
            _message("User", "Why?"), _message("SREAgent", "Because."),
            _message("User", "And?"), _message("SREAgent", "That's all.")], "state": "Idle"}))
        self.assertEqual(self._invoke("send", "-t", THREAD, "--message", "And?"),
                         {"threadId": THREAD, "state": "Idle", "reply": "That's all."})
        self.assertEqual(json.loads(next(r for r in self.requests if r.method == "POST").body), {"text": "And?"})

    def test_send_no_wait_returns_the_message_with_its_thread(self):
        # As in the labs, the service answers with the message it was sent, with an ID of zeros and no thread ID.
        sent = {**_live_message(1, "User", "And?"), "id": EMPTY_ID}
        without_id = {key: value for key, value in sent.items() if key != "id"}
        stored_id = _numbered_id(7)
        self._route("GET", MESSAGES, (200, {"value": [], "state": "Idle"}))
        for answer, printed in ((sent, {"threadId": THREAD, **without_id}),
                                # An ID the service gave the message would be kept.
                                ({**sent, "id": stored_id}, {"threadId": THREAD, **without_id, "id": stored_id})):
            with self.subTest(id=answer["id"]):
                self._route("POST", MESSAGES, (201, answer))
                self.assertEqual(self._invoke("send", "-t", THREAD, "--message", "And?", "--no-wait"), printed)

    def test_reply_leaves_out_the_agents_reasoning(self):
        # A live run's thread after the message 'yes': the agent's reasoning summary, then its answer.
        messages = [
            _live_message(1, "User", "'yes'"),
            _live_message(2, "SREAgent", "**Clarifying user response**\n\nThe user simply responded with \"yes,\" "
                          "which is a bit ambiguous.", messageType="Reasoning"),
            _live_message(3, "SREAgent", "What would you like me to do?"),
        ]
        self._route("POST", MESSAGES, (201, {"id": EMPTY_ID, "text": "'yes'"}))
        self._route("GET", MESSAGES, (200, {"value": messages, "state": "Idle"}))
        self.assertEqual(self._invoke("send", "-t", THREAD, "--message", "'yes'"),
                         {"threadId": THREAD, "state": "Idle", "reply": "What would you like me to do?"})
        self.assertEqual(self._invoke("list-messages", "-t", THREAD), messages)

    def test_reply_keeps_only_the_agents_answer(self):
        # The kinds of message the labs' threads had, apart from the prompts that start a thread, which other tests
        # cover: the agent's prose, which stays, and the rest, which is marked.
        def step(number, text, field):
            return _live_message(number, "SREAgent", text, **{field: {"status": "Completed"}})
        messages = [
            _live_message(1, "User", "Why is checkout slow?"),
            _live_message(2, "SREAgent", "**Planning**\n\nI should check the metrics.", messageType="Reasoning"),
            _live_message(3, "SREAgent", "I'll check the metrics first."),
            _live_message(4, "SREAgent", "Skill: performance-incidents (SKILL.md)", messageType="SkillRead",
                          skillReadResult={"name": "performance-incidents"}),
            step(5, "MCP Tool: Monitor Workspace Log Query (Completed)", "mcpToolExecution"),
            step(6, "Terminal: python3 - <<'PY'\nprint(1)\nPY (exit 0)", "terminalResult"),
            step(7, "Read file: memory: checkout.md", "readFileResult"),
            step(8, "Created file: tmp/report.html (52 lines)", "fileWriteResult"),
            step(9, "Hook: compliance-check (Completed)", "hookExecution"),
            step(10, 'Tool Search: "cost" (2 tools)', "toolSearchToolResult"),
            step(11, "Parallel subagent execution: 1 completed, 0 failed (Check claims)", "taskToolExecutionGroup"),
            step(12, "Memory Search: Found 0 relevant results", "memorySearchResult"),
            step(13, 'Web Search: "checkout latency" (18 results)', "webSearchToolResult"),
            step(14, "Grep Search: Found 3 matches in 1 files for query 'latency'", "grepSearchResult"),
            step(15, "Live report created: Checkout health", "liveReportCard"),
            _live_message(16, "SREAgent", "Find VM performance specialist agent (Completed)",
                          messageType="RemoteAgentTool", remoteAgentToolExecution={"status": "Completed"}),
            _live_message(17, "SREAgent", "Analyzing the metric: Percentage CPU", messageType="IntermediateUpdate"),
            _live_message(18, "SREAgent", "## Summary\nCPU was low.", messageType="IntermediateUpdate"),
            _live_message(19, "SREAgent", '```chart-data\n{"type":"line","title":"CPU"}\n```\n'),
            _live_message(20, "SREAgent", '```chart-data\n{"type":"areaCorrelation"}\n```\n\nRequests rose with '
                                          "latency."),
            _live_message(21, "SREAgent", '[SCHEDULED_TASK_CREATED]{"taskId":"1","taskName":"Weekly review"}'
                                          "[/SCHEDULED_TASK_CREATED]"),
            _live_message(22, "SREAgent", "Question: Which environment?",
                          userQuestion={"question": "Which environment?", "status": "Answered"}),
            _live_message(23, "SREAgent", "The database is the bottleneck."),
            _live_message(24, "SREAgent", "# Session Insights\n\n## TIMELINE", messageType="TrajectoryInsight"),
            # A tool approval's card, as the lab runs on Dec 10-11 saw it, once per tool approval.
            _live_message(25, "SREAgent", "Approval Request for Processing Azure SRE Agent Request",
                          approval={"status": "Approved", "command": "az tag update --tags a=1"}),
        ]
        self._route("POST", MESSAGES, (201, {"id": EMPTY_ID, "text": "Why is checkout slow?"}))
        self._route("GET", MESSAGES, (200, {"value": messages, "state": "Idle"}))
        self.assertEqual(self._invoke("send", "-t", THREAD, "--message", "Why is checkout slow?")["reply"],
                         "I'll check the metrics first.\n\nRequests rose with latency.\n\nQuestion: Which environment?"
                         "\n\nThe database is the bottleneck.")
        self.assertEqual(self._invoke("list-messages", "-t", THREAD), messages)

    def test_list_messages_pages_until_a_short_page(self):
        page = [_message("SREAgent", str(i)) for i in range(100)]
        self._route("GET", MESSAGES, (200, {"value": page, "state": "Idle"}),
                    (200, {"value": page[:3], "state": "Idle"}))
        self.assertEqual(len(self._invoke("list-messages", "-t", THREAD)), 103)
        self.assertEqual([call[2] for call in self._calls()], [
            {"top": ["100"], "skip": ["0"]},
            {"top": ["100"], "skip": ["100"]},
        ])

    def test_list_messages_top_stops_at_that_many(self):
        page = [_message("SREAgent", str(i)) for i in range(100)]
        self._route("GET", MESSAGES, (200, {"value": page, "state": "Idle"}),
                    (200, {"value": page[:50], "state": "Idle"}))
        self.assertEqual(len(self._invoke("list-messages", "-t", THREAD, "--top", "150", "--skip", "2")), 150)
        self.assertEqual([call[2] for call in self._calls()], [
            {"top": ["100"], "skip": ["2"]},
            {"top": ["51"], "skip": ["102"]},
        ])

    def test_list_messages_leaves_out_the_reply_being_written(self):
        # While the agent writes a reply, the service puts it first on every page.
        writing = _message("SREAgent", "Becau", isComplete=False)
        self._route("GET", MESSAGES, (200, {"value": [writing, _message("User", "Why?"), _message("SREAgent", "Hi")],
                                            "state": "Processing"}))
        self.assertEqual([m["text"] for m in self._invoke("list-messages", "-t", THREAD)], ["Why?", "Hi"])
        self.assertEqual([m["text"] for m in self._invoke("list-messages", "-t", THREAD, "--top", "1")], ["Why?"])

    def test_list_messages_pages_past_the_reply_being_written(self):
        # If the service counts the reply being written toward top, a full page holds one stored message fewer.
        writing = _message("SREAgent", "Becau", isComplete=False)
        stored = [_message("SREAgent", str(i)) for i in range(102)]
        self._route("GET", MESSAGES, (200, {"value": [writing, *stored[:99]], "state": "Processing"}),
                    (200, {"value": [writing, *stored[99:]], "state": "Processing"}))
        self.assertEqual(self._invoke("list-messages", "-t", THREAD), stored)
        self.assertEqual([call[2]["skip"] for call in self._calls()], [["0"], ["99"]])

    def test_list_messages_top_lists_that_many_while_the_agent_writes(self):
        # The reply being written, first on every page, doesn't make --top list fewer messages, whether or not the
        # service counts it toward top.
        stored = _conversation(10)
        writing = _message("SREAgent", "Becau", isComplete=False)
        for counts in (True, False):
            with self.subTest(writing_counts_toward_top=counts):
                self._route("GET", MESSAGES, _pages(stored, writing, counts, state="Processing"))
                for top in (1, 4, 10):
                    self.assertEqual(self._invoke("list-messages", "-t", THREAD, "--top", str(top)), stored[:top])
                # Fewer than --top are left after --skip.
                self.assertEqual(self._invoke("list-messages", "-t", THREAD, "--top", "3", "--skip", "8"), stored[8:])
                # --top 0 still asks for none.
                self.requests.clear()
                self.assertEqual(self._invoke("list-messages", "-t", THREAD, "--top", "0"), [])
                self.assertEqual([call[2]["top"] for call in self._calls()], [["0"]])

    def test_list_messages_reads_thousands_of_messages_once_each(self):
        # While the agent writes a reply, every page starts with it, whether or not the service counts it toward top.
        stored = _conversation(2500)
        writing = _message("SREAgent", "Becau", isComplete=False)
        for counts in (True, False):
            with self.subTest(writing_counts_toward_top=counts):
                self._route("GET", MESSAGES, _pages(stored, writing, counts, state="Processing"))
                self._assert_same_items(self._invoke("list-messages", "-t", THREAD), stored)
                self._assert_same_items(self._invoke("list-messages", "-t", THREAD, "--skip", "250"), stored[250:])
                self._assert_same_items(self._invoke("list-messages", "-t", THREAD, "--skip", "100", "--top", "250"),
                                        stored[100:350])

    def test_wait_points_to_pending_approvals(self):
        # Agent commands and tool approvals both wait for a decision; a decided tool approval doesn't. Each is on a
        # line of its own, with the approval ID that 'approval approve' and 'reject' take.
        pending = _message("SREAgent", "", azCliExecution={"id": "a-1", "status": "Pending",
                                                           "command": "az group update -n rg"})
        authorizing = _message("SREAgent", "", kubectlExecution={
            "id": "a-2", "status": "PendingAuthorization", "command": "kubectl rollout restart deployment/web"})
        tool_call = _message("SREAgent", "", approval={"id": "a-3", "status": "Pending", "command": None, "display": {
            "toolName": "RestartContainerApp", "parameters": [{"name": "name", "value": "web"}]}})
        decided = _message("SREAgent", "", approval={"status": "Approved", "command": "az tag update --tags a=1"})
        self._route("GET", MESSAGES, (200, {"value": [_message("User", "Tag it"), decided, pending, authorizing,
                                                      tool_call], "state": "PendingApproval"}))
        code, output, errors = self._run("wait", "-t", THREAD)
        self.assertEqual(code, 0, errors)
        self.assertEqual(json.loads(output)["state"], "PendingApproval")
        self.assertIn(f"The agent is waiting for approvals on thread '{THREAD}' before it runs:\n"
                      "  RestartContainerApp(name=web) (approval ID a-3)\n"
                      "  az group update -n rg (approval ID a-1)\n"
                      "'az sre approval approve' or 'reject' with --thread-id and one's --approval-id decides that "
                      "one.", errors)
        # An agent command the agent's own identity couldn't run waits for authorization, not for an approval before
        # it runs.
        self.assertIn(f"The agent is waiting on thread '{THREAD}' for authorization to run:\n"
                      "  kubectl rollout restart deployment/web (approval ID a-2)\n"
                      "The agent's own identity couldn't run it, so 'az sre approval approve --use-my-permissions' "
                      "with its --approval-id runs it once with your own Azure permissions; 'az sre approval reject' "
                      "rejects it.", errors)
        self.assertNotIn("az tag update", errors)
        self.assertNotIn("SRE Agent portal", errors)

        # A single agent command waiting for approval gets the singular.
        self._route("GET", MESSAGES, (200, {"value": [_message("User", "Tag it"), pending],
                                            "state": "PendingApproval"}))
        _, _, errors = self._run("wait", "-t", THREAD)
        self.assertIn(f"The agent is waiting for an approval on thread '{THREAD}' before it runs:\n"
                      "  az group update -n rg (approval ID a-1)\n"
                      "'az sre approval approve' or 'reject' with --thread-id and its --approval-id decides it.",
                      errors)

    def test_wait_keeps_checking_a_pending_approval_with_nothing_waiting(self):
        # After an approved agent command has run, the thread can still read PendingApproval with nothing waiting for
        # about a second, until the agent goes on. So wait keeps checking, and gives the reply that follows.
        ran = _message("SREAgent", "", azCliExecution={"status": "Completed", "command": "az group update -n rg"})
        asked = [_message("User", "Tag it"), ran]
        self._use_a_fake_clock()
        self._route("GET", MESSAGES, _thread_states(
            ("PendingApproval", asked), ("Idle", [*asked, _message("SREAgent", "Tagged.")])))
        code, output, errors = self._run("wait", "-t", THREAD)
        self.assertEqual(code, 0, errors)
        self.assertEqual(json.loads(output), {"threadId": THREAD, "state": "Idle", "reply": "Tagged."})
        self.assertNotIn("approval", errors)

        # A thread that still reads that way after 60 seconds gets the warning that points to the portal.
        self._route("GET", MESSAGES, _thread_states(("PendingApproval", asked)))
        self.sleep.reset_mock()
        code, output, errors = self._run("wait", "-t", THREAD, "--interval", "25")
        self.assertEqual(code, 0, errors)
        self.assertEqual(json.loads(output)["state"], "PendingApproval")
        self.assertIn(f"The agent is waiting for an approval on thread '{THREAD}', but no agent command or tool call "
                      "in its messages waits for one. Approve or reject that approval in the SRE Agent portal.", errors)
        self.assertEqual([call.args for call in self.sleep.call_args_list], [(25,), (25,), (10,)])

        # When --timeout comes first, the wait fails, as every wait that --timeout ends does.
        self.sleep.reset_mock()
        code, _, errors = self._run("wait", "-t", THREAD, "--timeout", "10", "--interval", "4")
        self.assertNotEqual(code, 0)
        self.assertIn(f"The agent was still working on thread '{THREAD}' after 10 seconds.", errors)
        self.assertEqual([call.args for call in self.sleep.call_args_list], [(4,), (4,), (2,)])

        # The 60 seconds start again when the thread reads that way again after the agent went on.
        self._route("GET", MESSAGES, _thread_states(
            ("PendingApproval", asked), *[("Processing", asked)] * 59, *[("PendingApproval", asked)] * 10,
            ("Idle", [*asked, _message("SREAgent", "Tagged.")])))
        self.assertEqual(self._invoke("wait", "-t", THREAD)["reply"], "Tagged.")

    def test_wait_keeps_checking_after_a_tool_call_is_approved(self):
        # A lab run saw this right after 'approval approve' decided a tool call: the thread read PendingApproval while
        # the agent command that the agent started for the call was Running, and the next 'thread wait' took about 5
        # minutes. Neither that agent command nor the decided tool approval waits for a decision, and the running agent
        # command is the agent working, so wait keeps waiting, as for an approved agent command.
        approved = _tool_approval("RunAzCliWriteCommands", status="Approved", command="az tag update --tags a=1")
        running = _message("SREAgent", "", azCliExecution={"status": "Running", "command": "az tag update --tags a=1"})
        ran = _message("SREAgent", "", azCliExecution={"status": "Completed", "command": "az tag update --tags a=1"})
        user = _message("User", "Tag it")
        self._use_a_fake_clock()
        self._route("GET", MESSAGES, _thread_states(
            *[("PendingApproval", [user, approved, running])] * 90,
            ("Idle", [user, approved, ran, _message("SREAgent", "Tagged.")])))
        code, output, errors = self._run("wait", "-t", THREAD)
        self.assertEqual(code, 0, errors)
        self.assertEqual(json.loads(output), {"threadId": THREAD, "state": "Idle", "reply": "Tagged."})
        self.assertNotIn("approval", errors)

    def test_send_asks_about_a_pending_approval_with_nothing_waiting_only_after_a_minute(self):
        # As for wait, a thread that reads PendingApproval with nothing waiting may only not have gone on yet.
        ran = _message("SREAgent", "", azCliExecution={"status": "Completed", "command": "az group update -n rg"})
        asked = [_message("User", "Tag it"), ran]
        send = ("send", "-t", THREAD, "--message", "And?", "--no-wait")
        self._use_a_fake_clock()
        self._route("POST", MESSAGES, (201, {"id": EMPTY_ID, "text": "And?"}))
        self._route("GET", MESSAGES, _thread_states(("PendingApproval", asked), ("Processing", asked)))
        with patch("knack.prompting.prompt_y_n") as prompt:
            self._invoke(*send)
        prompt.assert_not_called()
        self.assertEqual(self._calls()[-1][:2], ("POST", MESSAGES))

        # After 60 seconds of it, send asks before it cancels whatever the agent waits for.
        self.requests.clear()
        self.sleep.reset_mock()
        self._route("GET", MESSAGES, _thread_states(("PendingApproval", asked)))
        with patch("knack.prompting.prompt_y_n", return_value=False) as prompt:
            code, _, errors = self._run(*send)
        self.assertNotEqual(code, 0)
        self.assertIn("Operation cancelled", errors)
        self.assertEqual(prompt.call_args.args[0], f"The agent is waiting for an approval on thread '{THREAD}'. "
                         "Sending a message cancels the pending approvals and the agent commands waiting on them, and "
                         "the agent works on your message instead. Send it anyway?")
        self.assertNotIn("POST", [call[0] for call in self._calls()])
        self.assertEqual(sum(call.args[0] for call in self.sleep.call_args_list), 60)

    def test_wait_keeps_waiting_while_an_approved_agent_command_runs(self):
        # Without a message sent meanwhile, the thread reads PendingApproval for as long as an approved agent command
        # runs, which can take minutes, and the agent command's status is then Running. That's the agent working, as
        # during Processing.
        running = _message("SREAgent", "", azCliExecution={"status": "Running", "command": "az group wait -n rg"})
        ran = _message("SREAgent", "", azCliExecution={"status": "Completed", "command": "az group wait -n rg"})
        user = _message("User", "Wait for the tag")
        self._use_a_fake_clock()
        self._route("GET", MESSAGES, _thread_states(
            *[("PendingApproval", [user, running])] * 90, ("Processing", [user, ran]),
            ("Idle", [user, ran, _message("SREAgent", "The tag is there.")])))
        code, output, errors = self._run("wait", "-t", THREAD)
        self.assertEqual(code, 0, errors)
        self.assertEqual(json.loads(output), {"threadId": THREAD, "state": "Idle", "reply": "The tag is there."})
        self.assertNotIn("approval", errors)

        # The agent command is part of the agent's answer to the last message, so once it has run, that message
        # counts as answered, although the thread then reads Idle without reading Processing first.
        self._route("GET", MESSAGES, _thread_states(
            *[("PendingApproval", [user, running])] * 90, ("Idle", [user, ran, _message("SREAgent", "Tagged.")])))
        self.assertEqual(self._invoke("wait", "-t", THREAD)["reply"], "Tagged.")

        # As during Processing, it fails when --timeout comes first.
        self._route("GET", MESSAGES, _thread_states(("PendingApproval", [user, running])))
        code, _, errors = self._run("wait", "-t", THREAD, "--timeout", "100")
        self.assertNotEqual(code, 0)
        self.assertIn(f"The agent was still working on thread '{THREAD}' after 100 seconds.", errors)

        # An agent command that waits for a decision still ends the wait at once, although another one runs.
        pending = _message("SREAgent", "", azCliExecution={"status": "Pending", "command": "az group update -n rg"})
        self._route("GET", MESSAGES, (200, {"value": [user, running, pending], "state": "PendingApproval"}))
        code, _, errors = self._run("wait", "-t", THREAD)
        self.assertEqual(code, 0, errors)
        self.assertIn(f"The agent is waiting for an approval on thread '{THREAD}' before it runs:\n  az group update -n "
                      "rg\n", errors)

    def test_send_sends_while_an_approved_agent_command_runs(self):
        # Nothing waits for a decision while an approved agent command runs, so send doesn't ask or wait, as while the
        # agent is Processing. The service answers as it did in a live check, where it took a message sent while an
        # agent command approved with the caller's permissions was running.
        earlier = _message("SREAgent", "", azCliExecution={"status": "Completed", "command": "az group show -n rg"})
        running = _message("SREAgent", "", azCliExecution={"status": "Running", "command": "az group wait -n rg"})
        user = _message("User", "Wait for the tag")
        self._use_a_fake_clock()
        self._route("POST", MESSAGES, (201, {"id": EMPTY_ID, "text": "And?"}))
        self._route("GET", MESSAGES, _thread_states(("PendingApproval", [user, earlier, running])))
        with patch("knack.prompting.prompt_y_n") as prompt:
            self.assertEqual(self._invoke("send", "-t", THREAD, "--message", "And?", "--no-wait"),
                             {"threadId": THREAD, "text": "And?"})
        prompt.assert_not_called()
        self.sleep.assert_not_called()
        self.assertEqual([call[:2] for call in self._calls()],
                         [("GET", MESSAGES), ("GET", MESSAGES), ("POST", MESSAGES)])

    def test_send_and_thread_wait_dont_count_a_run_from_before_the_message_as_its_start(self):
        # The approved agent command that runs when send sends started before the message, so neither the wait in send
        # nor a 'thread wait' after 'send --no-wait' takes that run as the agent starting on the message: they follow
        # one rule. No run recorded the sequence here, where the thread reads PendingApproval until the run ends, 90
        # seconds later, longer than the 60 the agent gets to start on a message, and then Idle before the agent
        # starts on the message. In the runs that recorded a message sent during a run, the thread read Processing at
        # once.
        running = _message("SREAgent", "", azCliExecution={"status": "Running", "command": "az group wait -n rg"})
        ran = _message("SREAgent", "", azCliExecution={"status": "Completed", "command": "az group wait -n rg"})
        user = _message("User", "Wait for the tag")
        later = _message("User", "And?")
        replied = {"threadId": THREAD, "state": "Idle", "reply": "Nothing else."}
        for waits in ("send", "thread wait"):
            with self.subTest(waits=waits):
                self._use_a_fake_clock()
                self._route("POST", MESSAGES, (201, {"id": EMPTY_ID, "text": "And?"}))
                self._route("GET", MESSAGES, _thread_states(
                    ("PendingApproval", [user, running]), *[("PendingApproval", [user, running, later])] * 90,
                    ("Idle", [user, ran, later]), ("Processing", [user, ran, later]),
                    ("Idle", [user, ran, later, _message("SREAgent", "Nothing else.")])))
                if waits == "send":
                    self.assertEqual(self._invoke("send", "-t", THREAD, "--message", "And?"), replied)
                else:
                    self._invoke("send", "-t", THREAD, "--message", "And?", "--no-wait")
                    self.assertEqual(self._invoke("wait", "-t", THREAD), replied)

        # A run that doesn't end still ends the wait at its timeout, with the timeout error.
        self.requests.clear()
        self._use_a_fake_clock(step=60)
        self._route("GET", MESSAGES, _thread_states(
            ("PendingApproval", [user, running]), ("PendingApproval", [user, running, later])))
        code, _, errors = self._run("send", "-t", THREAD, "--message", "And?")
        self.assertEqual(code, 1, errors)
        self.assertIn(f"Sent the message to thread '{THREAD}', but waiting for the agent's reply failed: The agent was "
                      f"still working on thread '{THREAD}' after 3600 seconds.", errors)

    def test_wait_says_how_to_answer_a_question(self):
        question = _message("SREAgent", "Question: Red or blue?", userQuestion={
            "question": "Red or blue?", "status": "Pending", "options": [{"label": "Red"}, {"label": "Blue"}]})
        self._route("GET", MESSAGES, (200, {"value": [_message("User", "Ask me"), question], "state": "Waiting"}))
        code, output, errors = self._run("wait", "-t", THREAD)
        self.assertEqual(code, 0, errors)
        self.assertEqual(json.loads(output), {"threadId": THREAD, "state": "Waiting", "reply": "Question: Red or blue?"})
        self.assertIn("waiting for your answer on thread", errors)
        self.assertIn("Red or blue? (Red, Blue). Answer with", errors)
        # The answer goes in quotes, so an answer such as "Restart; accept data loss" stays one value.
        self.assertIn(f"'az sre thread send --thread-id {THREAD} --message \"<answer>\"' with the same agent options.",
                      errors)

        # A question without options already ends its sentence.
        question = _message("SREAgent", "Question: Which environment?", userQuestion={
            "question": "Which environment?", "status": "Pending"})
        self._route("GET", MESSAGES, (200, {"value": [_message("User", "Ask me"), question], "state": "Waiting"}))
        code, _, errors = self._run("wait", "-t", THREAD)
        self.assertEqual(code, 0, errors)
        self.assertIn(f"The agent is waiting for your answer on thread '{THREAD}': Which environment? Answer with",
                      errors)

    def test_wait_fails_when_the_service_reports_failed_or_time_runs_out(self):
        # The API reference lists Failed among the states, though no run has been seen to end in it.
        self._route("GET", MESSAGES, (200, {"value": [_message("SREAgent", "Out of tokens.")], "state": "Failed"}))
        code, _, errors = self._run("wait", "-t", THREAD)
        self.assertNotEqual(code, 0)
        self.assertIn("failed. It said: Out of tokens.", errors)

        self._route("GET", MESSAGES, (200, {"value": [], "state": "Processing"}))
        self._use_a_fake_clock()
        code, _, errors = self._run("wait", "-t", THREAD, "--timeout", "10", "--interval", "4")
        self.assertNotEqual(code, 0)
        self.assertIn("still working on thread", errors)
        self.assertEqual([call.args for call in self.sleep.call_args_list], [(4,), (4,), (2,)])

    def test_agent_api_errors_are_readable(self):
        problem = {"title": "One or more validation errors occurred.", "status": 400,
                   "errors": {"Text": ["The Text field is required."]}}
        for status, body, content_type, expected in (
                (400, problem, "application/problem+json", "Text: The Text field is required."),
                (400, {"error": "Hook 'x' not found."}, "application/json", "Hook 'x' not found."),
                (400, {"error": {"code": "InvalidInput", "message": "Bad."}}, "application/json", "InvalidInput: Bad."),
                (409, {"message": "Busy."}, "application/json", "Busy."),
                (500, "Failed to getIncident", "application/json", "Failed to getIncident"),
                (500, b"<!doctype html>", "text/html", "couldn't run the filter (500)"),
                (503, b"<html>Service Unavailable</html>", "text/html", "isn't answering (503"),
                (401, None, None, "didn't accept your sign-in (401)"),
                (403, None, None, "SRE Agent Reader, SRE Agent Standard User, SRE Agent Author or SRE Agent "
                                  "Administrator"),
                (404, None, None, "while the agent is stopped or still starting")):
            with self.subTest(status=status, body=body):
                self._route("GET", THREADS, (status, body, content_type))
                code, _, errors = self._run("list", "--filter", "source eq 'Incident'")
                self.assertNotEqual(code, 0)
                self.assertIn(expected, errors)

        # --title-contains alone adds a clause the agent can run, so the web page isn't blamed on a filter.
        self._route("GET", THREADS, (500, b"<!doctype html>", "text/html"))
        code, _, errors = self._run("list", "--title-contains", "checkout")
        self.assertNotEqual(code, 0)
        self.assertIn("answered with its web page instead of an error", errors)
        self.assertNotIn("couldn't run the filter", errors)
        # A sort order other than the default can be what the agent couldn't run.
        code, _, errors = self._run("list", "--orderby", "status desc")
        self.assertNotEqual(code, 0)
        self.assertIn("couldn't sort by 'status desc' (500)", errors)

    def test_agent_text_in_questions_and_warnings_shows_hidden_characters(self):
        # A carriage return or an escape sequence in what the agent wrote could make the terminal show something
        # else, so they're shown escaped. A question and a reply keep their line breaks and tabs.
        command = "az group delete -n rg --yes\r az group show -n rg \x1b[2K"
        shown = "az group delete -n rg --yes\\r az group show -n rg \\x1b[2K"
        pending = _message("SREAgent", "", azCliExecution={"status": "Pending", "command": command})
        self._route("GET", MESSAGES, (200, {"value": [], "state": "PendingApproval"}),
                    (200, {"value": [_message("User", "Tag it"), pending], "state": "PendingApproval"}))
        with patch("knack.prompting.prompt_y_n", return_value=False) as prompt:
            self._run("send", "-t", THREAD, "--message", "Stop", "--no-wait")
        self.assertIn(f"before it runs:\n  {shown}\nSending a message", prompt.call_args.args[0])
        _, _, errors = self._run("wait", "-t", THREAD)
        self.assertIn(f"before it runs:\n  {shown}\n'az sre approval approve'", errors)

        question = _message("SREAgent", "", userQuestion={
            "question": "Which one?\n\tred\x1b[8m or blue", "status": "Pending", "options": [{"label": "Red\r"}]})
        self._route("GET", MESSAGES, (200, {"value": [_message("User", "Ask me"), question], "state": "Waiting"}))
        _, _, errors = self._run("wait", "-t", THREAD)
        self.assertIn("Which one?\n\tred\\x1b[8m or blue (Red\\r)", errors)

        self._route("GET", MESSAGES, (200, {"value": [_message("SREAgent", "Out of tokens.\r\nTry\x07 later.")],
                                            "state": "Failed"}))
        _, _, errors = self._run("wait", "-t", THREAD)
        self.assertIn("It said: Out of tokens.\nTry\\x07 later.", errors)

    def test_write_commands_name_the_roles_that_can_write(self):
        self._route("POST", THREADS, (403, None))
        self._route("POST", MESSAGES, (403, None))
        for arguments in (("create", "--message", "Why?"), ("send", "-t", THREAD, "--message", "And?", "--yes")):
            with self.subTest(command=arguments[0]):
                code, _, errors = self._run(*arguments)
                self.assertNotEqual(code, 0)
                self.assertIn("SRE Agent Standard User or SRE Agent Administrator", errors)
                self.assertIn("--role user", errors)
                self.assertNotIn("still working", errors)

    def test_missing_thread_exits_with_not_found(self):
        self._route("GET", f"{THREADS}/{THREAD}", (404, NOT_FOUND, "application/problem+json"))
        code, _, errors = self._run("show", "-t", THREAD)
        self.assertEqual(code, 3)
        self.assertIn(f"Thread '{THREAD}' wasn't found", errors)

    def test_cancel_checks_that_the_agent_stopped(self):
        # The service accepts a cancel before the run stops.
        self._route("POST", f"{THREADS}/{THREAD}/cancel", (202, "Cancellation in progress"))
        self._route("GET", MESSAGES, (200, {"value": [], "state": "Processing"}), (200, {"value": [], "state": "Idle"}))
        self.assertEqual(self._invoke("cancel", "-t", THREAD), {"threadId": THREAD, "state": "Idle"})
        self.assertEqual([call[:2] for call in self._calls()],
                         [("POST", f"{THREADS}/{THREAD}/cancel"), ("GET", MESSAGES), ("GET", MESSAGES)])
        self.assertEqual(self._arm_lookups(), 1)

        # It also accepts one that doesn't stop the run: the CLI command stops checking after --timeout seconds, 60 by
        # default, and points to 'thread wait'.
        self._route("GET", MESSAGES, (200, {"value": [], "state": "Processing"}))
        self._use_a_fake_clock()
        for options, seconds in (((), 60), (("--timeout", "5"), 5)):
            with self.subTest(options=options):
                self.sleep.reset_mock()
                code, _, errors = self._run("cancel", "-t", THREAD, *options)
                self.assertEqual(code, 1)
                self.assertIn(f"The agent was still working on thread '{THREAD}' after {seconds} seconds. Run "
                              f"'az sre thread wait --thread-id {THREAD}' with the same agent options to keep waiting.",
                              errors)
                self.assertEqual(sum(call.args[0] for call in self.sleep.call_args_list), seconds)

    def test_cancel_counts_an_approved_agent_command_that_runs_as_the_agent_working(self):
        # While an approved agent command runs, the thread reads PendingApproval with nothing waiting for a decision.
        running = _message("SREAgent", "", azCliExecution={"status": "Running", "command": "az group update -n rg"})
        self._route("POST", f"{THREADS}/{THREAD}/cancel", (202, "Cancellation in progress"))
        self._route("GET", MESSAGES, _thread_states(("PendingApproval", [running]), ("Idle", [])))
        self.assertEqual(self._invoke("cancel", "-t", THREAD), {"threadId": THREAD, "state": "Idle"})

        self._route("GET", MESSAGES, _thread_states(("PendingApproval", [running])))
        self._use_a_fake_clock()
        code, _, errors = self._run("cancel", "-t", THREAD)
        self.assertEqual(code, 1)
        self.assertIn(f"The agent was still working on thread '{THREAD}' after 60 seconds.", errors)

    def test_cancel_checks_again_a_thread_that_reads_pending_approval_with_nothing_waiting(self):
        # The agent can go on within about a second, as after an approved agent command has run.
        ran = _message("SREAgent", "", azCliExecution={"status": "Completed", "command": "az group update -n rg"})
        self._route("POST", f"{THREADS}/{THREAD}/cancel", (202, "Cancellation in progress"))
        self._route("GET", MESSAGES, _thread_states(("PendingApproval", [ran]), ("Processing", []), ("Idle", [])))
        self.assertEqual(self._invoke("cancel", "-t", THREAD), {"threadId": THREAD, "state": "Idle"})

        # A thread that still reads that way at the last check, after --timeout seconds, counts as stopped.
        self._route("GET", MESSAGES, _thread_states(("PendingApproval", [ran])))
        self._use_a_fake_clock()
        for options, seconds in (((), 60), (("--timeout", "5"), 5)):
            with self.subTest(options=options):
                self.sleep.reset_mock()
                self.assertEqual(self._invoke("cancel", "-t", THREAD, *options),
                                 {"threadId": THREAD, "state": "PendingApproval"})
                self.assertEqual(sum(call.args[0] for call in self.sleep.call_args_list), seconds)

    def test_rename_sends_the_title_and_fails_for_a_missing_thread(self):
        self._route("POST", f"{THREADS}/{THREAD}/title", (200, {"id": THREAD, "title": "Checkout latency"}))
        self.assertEqual(self._invoke("rename", "-t", THREAD, "--title", "Checkout latency"),
                         {"id": THREAD, "title": "Checkout latency"})
        self.assertEqual(json.loads(self.requests[-1].body), {"title": "Checkout latency"})

        # The service answers a rename of a thread that doesn't exist with 204, and changes nothing.
        self._route("POST", f"{THREADS}/{THREAD}/title", (204, None))
        code, _, errors = self._run("rename", "-t", THREAD, "--title", "New")
        self.assertEqual(code, 3)
        self.assertIn(f"Thread '{THREAD}' wasn't found", errors)

    def test_rename_refuses_a_long_title_without_echoing_it(self):
        # AAZ's own error for a value that's too long quotes all of it, as a lab run saw for a 501-character title.
        title = "x" * 501
        code, _, errors = self._run("rename", "-t", THREAD, "--title", title)
        self.assertNotEqual(code, 0)
        self.assertIn("--title: It's 501 characters long, and the agent takes up to 500.", errors)
        self.assertNotIn(title, errors)
        self.assertNotIn("POST", [call[0] for call in self._calls()])

    def test_delete_asks_before_deleting_the_thread(self):
        self._route("DELETE", f"{THREADS}/{THREAD}", (204, None))
        # A live report the agent wrote in the thread keeps its link to the thread, which then no longer exists.
        said = (f"Deleting thread '{THREAD}' also deletes the scheduled tasks that run in it, and the live reports the "
                "agent wrote in it keep pointing to the deleted thread.")
        with patch("knack.prompting.prompt_y_n", return_value=False) as prompt:
            code, _, errors = self._run("delete", "-t", THREAD)
        self.assertNotEqual(code, 0)
        self.assertIn("Operation cancelled", errors)
        self.assertEqual(prompt.call_args.args[0], f"{said} Are you sure you want to delete it?")
        self.assertEqual(self.requests, [])

        # Without an answer, the error says what the question was about, as the other questions' errors do.
        for unanswered in no_answer():
            with self.subTest(unanswered=unanswered.attribute):
                with unanswered:
                    code, _, errors = self._run("delete", "-t", THREAD)
                self.assertNotEqual(code, 0)
                self.assertIn(f"Unable to prompt for confirmation as no tty available. {said} To delete the thread "
                              "anyway, use --yes.", errors)
                self.assertEqual(self.requests, [])

        # A yes deletes the thread, as --yes does without the question.
        with patch("knack.prompting.prompt_y_n", return_value=True):
            self.assertIsNone(self._invoke("delete", "-t", THREAD))
        self.assertIsNone(self._invoke("delete", "-t", THREAD, "--yes"))
        self.assertEqual([call[:2] for call in self._calls()], [("DELETE", f"{THREADS}/{THREAD}")] * 2)

    def test_send_checks_the_subagent_before_anything_else(self):
        self._route("GET", "/api/v2/extendedAgent/agents/triage", (404, NOT_FOUND))
        code, _, errors = self._run("send", "-t", THREAD, "--message", "And?", "--subagent", "triage")
        self.assertNotEqual(code, 0)
        self.assertIn("Subagent 'triage' doesn't exist", errors)
        self.assertEqual([call[:2] for call in self._calls()], [("GET", "/api/v2/extendedAgent/agents/triage")])

        self.requests.clear()
        self._route("GET", "/api/v2/extendedAgent/agents/triage", (200, {"name": "triage"}))
        self._route("GET", MESSAGES, (200, {"value": [], "state": "Idle"}))
        self._route("POST", MESSAGES, (201, {"id": EMPTY_ID}))
        self._invoke("send", "-t", THREAD, "--message", "And?", "--subagent", "triage", "--no-wait")
        self.assertEqual(json.loads(self.requests[-1].body), {"text": "And?", "agent": "triage"})
        self.assertEqual(self._arm_lookups(), 1)

    def test_subagent_is_named_as_the_agent_spells_it(self):
        # The check found the subagent by a name in another case. Whether the service matches the message's name
        # ignoring case isn't known, so the message names the subagent as the agent does.
        self._route("GET", "/api/v2/extendedAgent/agents/Triage", (200, {"name": "triage"}))
        self._route("GET", MESSAGES, (200, {"value": [], "state": "Idle"}))
        self._route("POST", MESSAGES, (201, {"id": EMPTY_ID}))
        self._invoke("send", "-t", THREAD, "--message", "And?", "--subagent", "Triage", "--no-wait")
        self.assertEqual(json.loads(self.requests[-1].body), {"text": "And?", "agent": "triage"})

    def test_cancel_rename_and_delete_name_the_roles_that_can_run_them(self):
        two_roles = "needs one of these roles on the agent: SRE Agent Standard User or SRE Agent Administrator."
        for arguments, refused, needs, grant in (
                (("cancel", "-t", THREAD), ("POST", f"{THREADS}/{THREAD}/cancel"), two_roles, "user"),
                (("rename", "-t", THREAD, "--title", "New"), ("POST", f"{THREADS}/{THREAD}/title"), two_roles, "user"),
                (("delete", "-t", THREAD, "--yes"), ("DELETE", f"{THREADS}/{THREAD}"),
                 "needs the SRE Agent Administrator role on the agent. Someone who can assign roles on the agent can "
                 "grant it", "admin")):
            with self.subTest(command=arguments[0]):
                self._route(*refused, (403, None))
                code, _, errors = self._run(*arguments)
                self.assertNotEqual(code, 0)
                self.assertIn(f"This CLI command {needs}", errors)
                self.assertIn(f"--role {grant}", errors)

    def test_wait_leaves_a_scheduled_tasks_prompt_out_of_the_reply(self):
        # A scheduled task's run starts its thread with the task's prompt, written as the agent's message, as in a
        # live run. Until the agent starts, the thread reads Idle with only that message, here for longer than
        # REPLY_GRACE_SECONDS: if the prompt counted as an answer, the wait would end with no reply by then.
        prompt = _live_message(1, "SREAgent", '[SCHEDULED_TASK_EXECUTION]{"taskName":"daily-digest","agentPrompt":'
                               '"Reply with exactly the word TASKOK."}[/SCHEDULED_TASK_EXECUTION]')
        answer = _live_message(2, "SREAgent", "TASKOK")
        self._use_a_fake_clock()
        self._route("GET", MESSAGES, _thread_states(
            *[("Idle", [prompt])] * (data_plane.REPLY_GRACE_SECONDS + 5), ("Processing", [prompt]),
            ("Idle", [prompt, answer])))
        self.assertEqual(self._invoke("wait", "-t", THREAD), {"threadId": THREAD, "state": "Idle", "reply": "TASKOK"})
        self.assertEqual(self._invoke("list-messages", "-t", THREAD), [prompt, answer])

    def test_wait_leaves_an_alert_or_an_http_triggers_call_out_of_the_reply(self):
        # As in the labs: an incident platform's thread opens with the alert, and an HTTP trigger's with its call,
        # each written as the agent's message.
        alert = _live_message(1, "SREAgent", '```incident-alert\n{"alertId":"a1b2","alertRule":"cpu-high"}\n```\n')
        call = _live_message(1, "SREAgent", '[HTTP_TRIGGER_EXECUTION]{"taskName":"triage","payload":{}}'
                                            "[/HTTP_TRIGGER_EXECUTION]")
        opener = _live_message(2, "SREAgent", "Alert received.\n\nInitiating investigation.")
        answer = _live_message(3, "SREAgent", "CPU is back to normal.")
        for messages, reply in (([alert, opener, answer], "Alert received.\n\nInitiating investigation.\n\nCPU is back "
                                                          "to normal."),
                                ([call, answer], "CPU is back to normal.")):
            with self.subTest(first=messages[0]["text"][:20]):
                self._route("GET", MESSAGES, (200, {"value": messages, "state": "Idle"}))
                self.assertEqual(self._invoke("wait", "-t", THREAD),
                                 {"threadId": THREAD, "state": "Idle", "reply": reply})


if __name__ == "__main__":
    unittest.main()
