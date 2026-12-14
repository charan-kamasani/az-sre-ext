"""A matrix of `sre thread send` runs, through the real Azure CLI, against a model of a thread on the agent's API.

The model plays the thread over the fake clock that the CLI command's waits move: what it reads before the message
arrives, how the service answers the message, and what it reads from then on. The first matrix crosses each starting
state with --yes, a terminal and --no-wait, and with each answer to the message; the second adds what the agent then
does. The checks are what send promises, not how its code does it: the reply printed is what the agent wrote after the
new message, never an earlier turn's; send exits 0 only when the agent answered the message, or with a warning that its
help documents; it sends the message at most once, and not at all when the user declines or it refuses; when the
service's answer leaves it unclear whether the message arrived, it says how to check before sending it again; no wait
goes past its limit; and --no-wait returns as soon as the service answers the message.

What the thread reads right after a message sent while an approved agent command runs is to confirm live. The model
has the run end, then the agent take the message up, with or without reading Idle between. It doesn't model an agent
that writes the end of the earlier turn after the new message, which the CLI couldn't tell from an answer.
"""

import json
from collections import namedtuple
from unittest.mock import patch

import requests
from knack.prompting import NoTTYException

from .test_generated_thread import EMPTY_ID, MESSAGES, THREAD, AgentApiTestCase, _message, _tool_approval

NEW = "Tag the group env=test."
SENT = _message("User", NEW)
# What the service answered a message it took, live: the message, with an empty ID.
CREATED = {"id": EMPTY_ID, "text": NEW, "author": {"role": "User"}}
# The limit of the wait after the message: 'thread wait's default --timeout, which send keeps.
WAIT_LIMIT = 3600
# How long send checks a thread that reads PendingApproval with nothing waiting before it asks.
CHECK_LIMIT = 60
COMMAND = "az group update -n rg --set tags.env=test"
OTHER = "az group update -n rg --set tags.owner=me"


def _agent(text, **fields):
    return _message("SREAgent", text, **fields)


def _command(status, command=COMMAND, text=""):
    return _agent(text, azCliExecution={"status": status, "command": command})


def _question(text, status="Pending"):
    return _agent(text, userQuestion={"question": text, "status": status, "options": [{"label": "a"}, {"label": "b"}]})


# The earlier turn, which the reply must never hold.
EARLIER = _message("User", "Is the group tagged?")
EARLIER_REPLY = _agent("It isn't tagged yet.")
EARLIER_QUESTION = "Which group do you mean?"
EARLIER_FAILURE = _agent("I couldn't finish the check: out of tokens.")
# What the agent writes for the new message.
ANSWER = _agent("Done: the group is tagged env=test.")
QUESTION = _question("Which environment, test or prod?")
FAILURE = _agent("I couldn't tag it: the write failed.")
NEEDS_APPROVAL = _command("Pending", OTHER, "I need to set the owner too.")

# A starting state: what the thread reads before the message, as (seconds, state, messages) from the first request; the
# messages once the message has arrived, before the agent writes anything; the state the thread still reads then; and,
# for a state that send asks about without --yes, what its question names.
Start = namedtuple("Start", "before after settled asks")
STARTS = {
    "Idle": Start([(0, "Idle", [EARLIER, EARLIER_REPLY])], [EARLIER, EARLIER_REPLY, SENT], "Idle", None),
    # The service answers 422 while the agent works on the earlier message, so a message it took arrived just as the
    # agent finished.
    "Processing": Start([(0, "Processing", [EARLIER])], [EARLIER, EARLIER_REPLY, SENT], "Idle", None),
    # A message answers the agent's question, whose status becomes Cancelled, as live.
    "Waiting for an answer": Start(
        [(0, "Waiting", [EARLIER, _question(EARLIER_QUESTION)])],
        [EARLIER, _question(EARLIER_QUESTION, "Cancelled"), SENT], "Waiting", None),
    # A message cancels what waits for a decision, as live for an agent command waiting for approval.
    "an agent command waiting for approval": Start(
        [(0, "PendingApproval", [EARLIER, _command("Pending")])], [EARLIER, _command("Cancelled"), SENT],
        "PendingApproval", f"before it runs: {COMMAND}"),
    "an agent command waiting for authorization": Start(
        [(0, "PendingApproval", [EARLIER, _command("PendingAuthorization")])], [EARLIER, _command("Cancelled"), SENT],
        "PendingApproval", f"for authorization to run: {COMMAND}"),
    "a tool waiting for approval": Start(
        [(0, "PendingApproval", [EARLIER, _tool_approval("RestartContainerApp")])],
        [EARLIER, _tool_approval("RestartContainerApp", status="Cancelled"), SENT], "PendingApproval",
        "before it uses: RestartContainerApp"),
    # The run goes on after the message arrives, as live.
    "an approved agent command running": Start(
        [(0, "PendingApproval", [EARLIER, _command("Running")])], [EARLIER, _command("Running"), SENT],
        "PendingApproval", None),
    "nothing waiting or running, for over a minute": Start(
        [(0, "PendingApproval", [EARLIER, _command("Completed")])], [EARLIER, _command("Completed"), SENT],
        "PendingApproval", f"The agent is waiting for an approval on thread '{THREAD}'."),
    # As for about a second after a run, live.
    "nothing waiting or running, then Processing": Start(
        [(0, "PendingApproval", [EARLIER, _command("Completed")]), (2, "Processing", [EARLIER, _command("Completed")])],
        [EARLIER, _command("Completed"), EARLIER_REPLY, SENT], "Idle", None),
    "nothing waiting or running, then Idle": Start(
        [(0, "PendingApproval", [EARLIER, _command("Completed")]),
         (2, "Idle", [EARLIER, _command("Completed"), EARLIER_REPLY])],
        [EARLIER, _command("Completed"), EARLIER_REPLY, SENT], "Idle", None),
    "Failed": Start([(0, "Failed", [EARLIER, EARLIER_FAILURE])], [EARLIER, EARLIER_FAILURE, SENT], "Failed", None),
}
RUNNING = "an approved agent command running"

# A phase of what the agent does after the message: from this many seconds after its arrival, the thread reads state
# (None: the state it still reads from before), and holds these messages after the new one. ended says that the
# approved agent command running from before has ended.
Phase = namedtuple("Phase", "at state added ended")
# What the agent does: its phases; a step for the fake clock, for the ones that end at the wait's limit; and what send
# then does: its exit code, and a warning or an error it gives.
Scenario = namedtuple("Scenario", "phases step code warning error")


def _phase(at, state, *added, ended=False):
    return Phase(at, state, list(added), ended)


def _scenarios(running):
    """What the agent can do after the message: with an approved agent command running from before, or without."""
    if running:
        # The run from before goes on for 90 seconds, longer than the 60 the agent gets to start on a message.
        def after_run(*phases):
            return [_phase(0, "PendingApproval"), *phases]
        return {
            "the run ends, the thread reads Idle, then the agent answers": Scenario(after_run(
                _phase(90, "Idle", ended=True), _phase(92, "Processing", ended=True),
                _phase(95, "Idle", ANSWER, ended=True)), None, 0, None, None),
            "the run ends, then the agent answers": Scenario(after_run(
                _phase(90, "Processing", ended=True), _phase(95, "Idle", ANSWER, ended=True)), None, 0, None, None),
            "the run ends, then the agent asks a question": Scenario(after_run(
                _phase(90, "Processing", ended=True), _phase(95, "Waiting", QUESTION, ended=True)), None, 0,
                "waiting for your answer", None),
            "the run ends, then another agent command waits for approval": Scenario(after_run(
                _phase(90, "Processing", ended=True), _phase(95, "PendingApproval", NEEDS_APPROVAL, ended=True)),
                None, 0, f"before it runs: {OTHER}", None),
            "the run ends, then the agent's run fails": Scenario(after_run(
                _phase(90, "Processing", ended=True), _phase(95, "Failed", FAILURE, ended=True)), None, 1, None,
                "failed. It said: I couldn't tag it"),
            "the run ends, and the agent never starts on the message": Scenario(after_run(
                _phase(90, "Idle", ended=True)), None, 1, None, "didn't start on the last message"),
            "the run never ends": Scenario(after_run(), 60, 1, None, f"after {WAIT_LIMIT} seconds"),
        }
    return {
        "the agent answers": Scenario(
            [_phase(0, None), _phase(1, "Processing"), _phase(4, "Idle", ANSWER)], None, 0, None, None),
        "the agent starts after 3 seconds, then answers": Scenario(
            [_phase(0, None), _phase(3, "Processing"), _phase(6, "Idle", ANSWER)], None, 0, None, None),
        "the agent asks a question": Scenario(
            [_phase(0, None), _phase(1, "Processing"), _phase(4, "Waiting", QUESTION)], None, 0,
            "waiting for your answer", None),
        "an agent command waits for approval": Scenario(
            [_phase(0, None), _phase(1, "Processing"), _phase(4, "PendingApproval", NEEDS_APPROVAL)], None, 0,
            f"before it runs: {OTHER}", None),
        "an agent command waits for authorization": Scenario(
            [_phase(0, None), _phase(1, "Processing"),
             _phase(4, "PendingApproval", _command("PendingAuthorization", OTHER, "I need your permissions."))],
            None, 0, f"for authorization to run: {OTHER}", None),
        "a tool waits for approval": Scenario(
            [_phase(0, None), _phase(1, "Processing"),
             _phase(4, "PendingApproval", _tool_approval("RunAzCliWriteCommands"))], None, 0,
            "Approve or reject it in the SRE Agent portal.", None),
        "the agent runs an approved agent command, then answers": Scenario(
            [_phase(0, None), _phase(1, "Processing"), _phase(2, "PendingApproval", _command("Running", OTHER)),
             _phase(32, "Processing", _command("Completed", OTHER)),
             _phase(35, "Idle", _command("Completed", OTHER), ANSWER)], None, 0, None, None),
        "the thread reads PendingApproval with nothing waiting after the answer": Scenario(
            [_phase(0, None), _phase(1, "Processing"), _phase(4, "PendingApproval", ANSWER)], None, 0,
            "no agent command or tool call in its messages waits for one", None),
        "the agent's run fails": Scenario(
            [_phase(0, None), _phase(1, "Processing"), _phase(4, "Failed", FAILURE)], None, 1, None,
            "failed. It said: I couldn't tag it"),
        "the agent never starts on the message": Scenario([_phase(0, None)], None, 1, None,
                                                          "didn't start on the last message"),
        "the agent never finishes": Scenario([_phase(0, None), _phase(1, "Processing")], 60, 1, None,
                                             f"after {WAIT_LIMIT} seconds"),
        "an agent command runs past the wait's limit": Scenario(
            [_phase(0, None), _phase(1, "Processing"), _phase(2, "PendingApproval", _command("Running", OTHER))], 60,
            1, None, f"after {WAIT_LIMIT} seconds"),
    }


def _timeline(start, scenario):
    """(seconds, state, messages) that the thread reads from the message's arrival."""
    timeline = []
    for phase in scenario.phases:
        messages = [_command("Completed") if phase.ended and message == _command("Running") else message
                    for message in start.after]
        timeline.append((phase.at, phase.state or start.settled, [*messages, *phase.added]))
    return timeline


class _Thread:
    """The thread on the fake agent API, over the fake clock that the CLI command's waits move.

    It reads the last entry of a timeline whose seconds have passed: before the message arrives, counted from the
    first request, and after, from its arrival. The service answers the message with answer, a status or an exception
    for no answer; the message arrives unless arrives is false, as when a gateway fails before the agent gets it."""

    def __init__(self, test, clock, before, after, answer, arrives):
        self.test, self.clock, self.before, self.after = test, clock, before, after
        self.answer, self.arrives = answer, arrives
        self.arrived = None
        # For each message sent: the clock, and how many requests and waits the CLI command had made by then.
        self.posts = []

    def _now(self):
        timeline, origin = (self.after, self.arrived) if self.arrived is not None else (self.before, 0)
        current = timeline[0]
        for entry in timeline:
            if entry[0] <= self.clock[0] - origin:
                current = entry
        return current[1], current[2]

    def read(self, query):
        top, skip = int(query["top"][0]), int(query.get("skip", ["0"])[0])
        state, messages = self._now()
        return 200, {"value": messages[skip:skip + top], "state": state}

    def post(self, _query):
        self.posts.append((self.clock[0], len(self.test.requests), self.test.sleep.call_count))
        if self.arrives:
            self.arrived = self.clock[0]
        if self.answer == "no answer":
            raise requests.exceptions.ReadTimeout("Read timed out.")
        if self.answer == 201:
            return 201, CREATED
        if self.answer == 422:
            return 422, {"message": "The agent is currently busy processing your request. Please try again later."}
        return self.answer, None


# How the service answers the message: (answer, whether the message arrives). A gateway's error or no answer can come
# after the agent got the message; the CLI reads nothing after them, so whether it arrived doesn't change what it does,
# and the cases keep the one where it did.
ANSWERS = {
    "201": (201, True),
    "422": (422, False),
    "502": (502, True),
    "504": (504, True),
    "no answer": ("no answer", True),
}


class ThreadSendMatrixTests(AgentApiTestCase):

    def _check(self, start, scenario, yes, terminal, no_wait, answer, arrives):
        """Run 'thread send' once against a fresh thread and clock, and check what it promises."""
        self.requests.clear()
        self.timeouts.clear()
        self.sleep.reset_mock()
        self.retry_waits.reset_mock()
        clock = self._use_a_fake_clock(step=scenario.step)
        thread = _Thread(self, clock, start.before, _timeline(start, scenario), answer, arrives)
        self._route("GET", MESSAGES, thread.read)
        self._route("POST", MESSAGES, thread.post)
        flags = (*(("--yes",) if yes else ()), *(("--no-wait",) if no_wait else ()))
        prompt = {"yes": {"return_value": True}, "no": {"return_value": False},
                  "none": {"side_effect": NoTTYException}}[terminal]
        with patch("knack.prompting.prompt_y_n", **prompt) as asked:
            code, output, errors = self._run("send", "-t", THREAD, "--message", NEW, *flags)

        asks = start.asks is not None and not yes
        self.assertEqual(asked.called, asks, errors)
        self.retry_waits.assert_not_called()
        if asks:
            question = asked.call_args.args[0]
            self.assertIn(start.asks, question)
            self.assertTrue(question.endswith("Send it anyway?"), question)
            if terminal != "yes":
                # Declined, or no terminal to ask in: nothing is sent, and the wait before the question had its limit.
                self.assertEqual(thread.posts, [])
                self.assertNotEqual(code, 0)
                self.assertIn("Operation cancelled." if terminal == "no" else "use --yes", errors)
                self.assertLessEqual(clock[0], CHECK_LIMIT)
                return
        self.assertEqual(len(thread.posts), 1, errors)
        sent_at, requests_by_then, waits_by_then = thread.posts[0]
        self.assertLessEqual(sent_at, CHECK_LIMIT)
        if answer != 201 or no_wait:
            # Nothing after the message: no wait, and the message isn't sent again.
            self.assertEqual((len(self.requests), self.sleep.call_count), (requests_by_then, waits_by_then))
        if answer != 201:
            self.assertNotEqual(code, 0)
            self.assertEqual(output, "")
            if answer == 422:
                self.assertIn("so it can't take another message yet", errors)
            else:
                # The message may have arrived, so the error says how to check before sending it again.
                self.assertIn("so it may or may not have reached the agent. Before you send it again, check with "
                              f"'az sre thread list-messages --thread-id {THREAD}'", errors)
            return
        if no_wait:
            self.assertEqual((code, json.loads(output) if output else None), (0, CREATED), errors)
            return
        self.assertLessEqual(clock[0] - sent_at, WAIT_LIMIT)
        self.assertEqual(code, scenario.code, errors)
        if scenario.warning:
            self.assertIn(scenario.warning, errors)
        if scenario.error:
            self.assertIn(f"Sent the message to thread '{THREAD}', but waiting for the agent's reply failed:", errors)
            self.assertIn(scenario.error, errors)
            self.assertEqual(output, "")
            return
        final = thread.after[-1][2]
        written = [message["text"] for message in final[final.index(SENT) + 1:] if message["text"]]
        reply = json.loads(output)["reply"]
        self.assertEqual(reply, "\n\n".join(written))
        for message in start.before[-1][2]:
            if message["text"] and message["author"]["role"] == "SREAgent":
                self.assertNotIn(message["text"], reply)

    def test_each_start_flag_and_answer_to_the_message(self):
        # Each starting state, with and without --yes, a terminal and --no-wait, and each answer the service can give
        # the message. Where the message is sent and taken, the agent then answers it. Nothing is sent once the user
        # declines, or without a terminal to ask in, and --no-wait matters only once the service takes the message:
        # any other answer fails before the wait.
        for name, start in STARTS.items():
            scenario = next(iter(_scenarios(name == RUNNING).values()))
            for yes in (False, True):
                for terminal in ("yes", "no", "none") if start.asks and not yes else ("none",):
                    sent = not start.asks or yes or terminal == "yes"
                    for answer_name, (answer, arrives) in ANSWERS.items() if sent else [("201", (201, True))]:
                        for no_wait in (False, True) if sent and answer == 201 else (False,):
                            with self.subTest(start=name, yes=yes, terminal=terminal, no_wait=no_wait,
                                              answer=answer_name):
                                self._check(start, scenario, yes, terminal, no_wait, answer, arrives)

    def test_each_start_and_what_the_agent_then_does(self):
        for name, start in STARTS.items():
            for scenario_name, scenario in _scenarios(name == RUNNING).items():
                with self.subTest(start=name, scenario=scenario_name):
                    self._check(start, scenario, True, "none", False, 201, True)
