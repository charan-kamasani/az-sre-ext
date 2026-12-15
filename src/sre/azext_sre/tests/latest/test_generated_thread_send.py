"""A matrix of `sre thread send` runs, through the real Azure CLI, against a model of a thread on the agent's API.

The model plays the thread over the fake clock that the CLI command's waits move: what it reads before the message
arrives, how the service answers the message, and what it reads from then on. Each starting state has two tests: one
crosses it with --yes, a terminal and --no-wait, and with each answer to the message, and the other with what the agent
then does. The checks are what send promises, not how its code does it: the reply printed is what the agent wrote after the
new message, never an earlier turn's; send exits 0 only when the agent answered the message, or with a warning that its
help documents; it sends the message at most once, and not at all when the user declines or it refuses; when the
service's answer leaves it unclear whether the message arrived, it says how to check before sending it again; it logs
only the warning or the error that the cell calls for, so it warns that the reply may be the end of an earlier turn only
where the sequence calls for it; no wait goes past its limit; and --no-wait returns as soon as the service answers the
message.

A message sent while an approved agent command runs follows what the first live run of Dec 14 recorded (see the plan's
`thread send` section): the thread reads Processing as soon as the service takes the message, the agent answers it
while the agent command goes on, and the thread then reads Idle, also after the run ends, with nothing added; when the
answer is long, the run can end while the agent writes it. The earlier turn's ending never came. The matrix keeps
sequences no run recorded as guards, named so: a thread that reads PendingApproval after the message, with nothing after
it, until the run ends, in which the CLI can't tell whether the reply is the answer and so warns.

RecordedSequenceTests plays the recorded sequences themselves, through send and through 'thread wait' after it,
started at several points: a message listed while the thread still reads Idle, a run with nothing sent during it, a
message sent during a run, a second message while the agent works on the first, a second message once the agent has
answered the first, and, from the second live run of Dec 14, the earlier turn's agent command ending while one that the
message asked for runs or waits for approval. EarlierTurnTests
plays sequences no run recorded, in which the earlier turn's run ends before, or after, the first sign of the agent
starting on the message, to check when the CLI warns.
"""

import json
import re
from collections import namedtuple
from unittest.mock import patch

import requests
from knack.prompting import NoTTYException

from .cli_output import notices
from .test_generated_thread import EMPTY_ID, MESSAGES, THREAD, AgentApiTestCase, _message, _tool_approval

NEW = "Tag the group env=test."
SENT = _message("User", NEW)
# What the service answered a message it took, live: the message, with an empty ID.
CREATED = {"id": EMPTY_ID, "text": NEW, "author": {"role": "User"}}
# What 'thread send --no-wait' prints for it: the message with its thread's ID, and without the empty ID.
PRINTED = {"threadId": THREAD, "text": NEW, "author": {"role": "User"}}
# The limit of the wait after the message: 'thread wait's default --timeout, which send keeps.
WAIT_LIMIT = 3600
# How long send checks a thread that reads PendingApproval with nothing waiting before it asks.
CHECK_LIMIT = 60
# What the warning says when the reply may be the end of the turn before the last message.
EARLIER_TURN = "may be the end of the agent's turn before the last message"
COMMAND = "az group update -n rg --set tags.env=test"
OTHER = "az group update -n rg --set tags.owner=me"


def _agent(text, **fields):
    return _message("SREAgent", text, **fields)


def _command(status, command=COMMAND, text=""):
    return _agent(text, azCliExecution={"status": status, "command": command})


def _question(text, status="Pending"):
    return _agent(text, userQuestion={"question": text, "status": status, "options": [{"label": "a"}, {"label": "b"}]})


def _messages(lines):
    """The messages in lines, as notices gives them: each is a line, except one that names what waits for a decision,
    which is a line that ends with a colon, a line for each agent command or tool call, indented, and the line after
    them."""
    messages = []
    start = 0
    while start < len(lines):
        end = start + 1
        if lines[start].endswith(":") and end < len(lines) and lines[end].startswith("  "):
            while end < len(lines) and lines[end].startswith("  "):
                end += 1
            end = min(end + 1, len(lines))
        messages.append("\n".join(lines[start:end]))
        start = end
    return messages


# The earlier turn, which the reply must never hold.
EARLIER = _message("User", "Is the group tagged?")
EARLIER_REPLY = _agent("It isn't tagged yet.")
# What the agent wrote before an agent command it ran, in some of the recorded threads.
EARLIER_INTRO = _agent("Running the command you asked for, and nothing else.")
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
        "PendingApproval", f"before it runs:\n  {COMMAND}"),
    "an agent command waiting for authorization": Start(
        [(0, "PendingApproval", [EARLIER, _command("PendingAuthorization")])], [EARLIER, _command("Cancelled"), SENT],
        "PendingApproval", f"for authorization to run:\n  {COMMAND}"),
    "a tool waiting for approval": Start(
        [(0, "PendingApproval", [EARLIER, _tool_approval("RestartContainerApp")])],
        [EARLIER, _tool_approval("RestartContainerApp", status="Cancelled"), SENT], "PendingApproval",
        "before it runs:\n  RestartContainerApp(revisionName=ca-api--0000001)"),
    # As recorded: the thread reads Processing as soon as the service takes the message, and the agent command's
    # message stays before the new one, where only its status changes.
    "an approved agent command running": Start(
        [(0, "PendingApproval", [EARLIER, EARLIER_INTRO, _command("Running")])],
        [EARLIER, EARLIER_INTRO, _command("Running"), SENT], "Processing", None),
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
        # The run from before goes on for another minute; in the guards no run recorded, for 90 seconds, longer than
        # the 60 the agent gets to start on a message once the run has ended.
        def guard(*phases):
            return [_phase(0, "PendingApproval"), *phases]
        return {
            "as recorded: the agent answers during the run, then reads Idle while the run goes on": Scenario(
                [_phase(0, "Processing"), _phase(1.5, "Processing", ANSWER), _phase(2, "Idle", ANSWER),
                 _phase(60, "Idle", ANSWER, ended=True)], None, 0, None, None),
            "as recorded for a long answer: the run ends while the agent writes it": Scenario(
                [_phase(0, "Processing"), _phase(6, "Processing", ended=True), _phase(28, "Idle", ANSWER, ended=True)],
                None, 0, None, None),
            "the agent asks a question during the run": Scenario(
                [_phase(0, "Processing"), _phase(2, "Waiting", QUESTION), _phase(60, "Waiting", QUESTION, ended=True)],
                None, 0, "waiting for your answer", None),
            "another agent command waits for approval during the run": Scenario(
                [_phase(0, "Processing"), _phase(2, "PendingApproval", NEEDS_APPROVAL)], None, 0,
                f"before it runs:\n  {OTHER}", None),
            "the agent's run on the message fails during the run": Scenario(
                [_phase(0, "Processing"), _phase(2, "Failed", FAILURE)], None, 1, None,
                "failed. It said: I couldn't tag it"),
            "the agent never finishes the message": Scenario(
                [_phase(0, "Processing"), _phase(60, "Processing", ended=True)], 60, 1, None,
                f"after {WAIT_LIMIT} seconds"),
            "not recorded: PendingApproval until the run ends, then Idle, then the agent answers": Scenario(guard(
                _phase(90, "Idle", ended=True), _phase(92, "Processing", ended=True),
                _phase(95, "Idle", ANSWER, ended=True)), None, 0, EARLIER_TURN, None),
            "not recorded: PendingApproval until the run ends, and the agent never starts on the message": Scenario(
                guard(_phase(90, "Idle", ended=True)), None, 1, None, "didn't start on the last message"),
            "not recorded: PendingApproval while the run never ends": Scenario(
                guard(), 60, 1, None, f"after {WAIT_LIMIT} seconds"),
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
            f"before it runs:\n  {OTHER}", None),
        "an agent command waits for authorization": Scenario(
            [_phase(0, None), _phase(1, "Processing"),
             _phase(4, "PendingApproval", _command("PendingAuthorization", OTHER, "I need your permissions."))],
            None, 0, f"for authorization to run:\n  {OTHER}", None),
        "a tool waits for approval": Scenario(
            [_phase(0, None), _phase(1, "Processing"),
             _phase(4, "PendingApproval", _tool_approval("RunAzCliWriteCommands"))], None, 0,
            "before it runs:\n  RunAzCliWriteCommands(revisionName=ca-api--0000001)", None),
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

    timelines holds what the thread reads, as (seconds, state, messages): the first until the service takes a message,
    counted from the start of the clock, and each next one from when the service took the message before it. The thread
    reads the last entry of the current timeline whose seconds have passed. The service answers a message with answer,
    a status or "no answer". With answer None, it answers as the live run recorded: 422 while the thread reads
    Processing, without taking the message, and 201 otherwise. A message arrives unless the answer is 422 or arrives
    is false, as when a gateway fails before the agent gets it."""

    def __init__(self, test, clock, timelines, answer=None, arrives=True):
        self.test, self.clock, self.timelines = test, clock, timelines
        self.answer, self.arrives = answer, arrives
        # How many messages the service has taken, and when it took the last one.
        self.taken, self.taken_at = 0, 0
        # For each message sent: the clock, and how many requests and waits the CLI command had made by then.
        self.posts = []

    def _now(self):
        timeline = self.timelines[self.taken]
        current = timeline[0]
        for entry in timeline:
            if entry[0] <= self.clock[0] - self.taken_at:
                current = entry
        return current[1], current[2]

    def read(self, query):
        top, skip = int(query["top"][0]), int(query.get("skip", ["0"])[0])
        state, messages = self._now()
        return 200, {"value": messages[skip:skip + top], "state": state}

    def post(self, _query):
        self.posts.append((self.clock[0], len(self.test.requests), self.test.sleep.call_count))
        answer = self.answer
        if answer is None:
            answer = 422 if self._now()[0] == "Processing" else 201
        if self.arrives and answer != 422:
            self.taken, self.taken_at = self.taken + 1, self.clock[0]
        if answer == "no answer":
            raise requests.exceptions.ReadTimeout("Read timed out.")
        if answer == 201:
            return 201, CREATED
        if answer == 422:
            return 422, {"message": "The agent is currently busy processing your request. Please try again later."}
        return answer, None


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

    def _assert_logged(self, logged, *texts):
        """That the CLI command logged one message holding each of texts, a warning or its error, or with no texts,
        nothing."""
        self.assertEqual(len(logged), 1 if texts else 0, logged)
        for text in texts:
            self.assertIn(text, logged[0])

    def _check(self, start, scenario, yes, terminal, no_wait, answer, arrives):
        """Run 'thread send' once against a fresh thread and clock, and check what it promises."""
        self.requests.clear()
        self.timeouts.clear()
        self.sleep.reset_mock()
        self.retry_waits.reset_mock()
        clock = self._use_a_fake_clock(step=scenario.step)
        thread = _Thread(self, clock, [start.before, _timeline(start, scenario)], answer, arrives)
        self._route("GET", MESSAGES, thread.read)
        self._route("POST", MESSAGES, thread.post)
        flags = (*(("--yes",) if yes else ()), *(("--no-wait",) if no_wait else ()))
        prompt = {"yes": {"return_value": True}, "no": {"return_value": False},
                  "none": {"side_effect": NoTTYException}}[terminal]
        with patch("knack.prompting.prompt_y_n", **prompt) as asked:
            code, output, errors = self._run("send", "-t", THREAD, "--message", NEW, *flags)
        logged = _messages(notices(errors))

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
                self._assert_logged(logged, "Operation cancelled." if terminal == "no" else "use --yes")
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
                self._assert_logged(logged, "so it can't take another message yet")
            else:
                # The message may have arrived, so the error says how to check before sending it again.
                self._assert_logged(logged, "so the message may or may not have reached the agent. Before you run the "
                                    f"CLI command again, check with 'az sre thread list-messages --thread-id {THREAD}'")
            return
        if no_wait:
            self.assertEqual((code, json.loads(output) if output else None), (0, PRINTED), errors)
            self._assert_logged(logged)
            return
        self.assertLessEqual(clock[0] - sent_at, WAIT_LIMIT)
        self.assertEqual(code, scenario.code, errors)
        if scenario.error:
            self._assert_logged(logged, f"Sent the message to thread '{THREAD}', but waiting for the agent's reply "
                                "failed:", scenario.error)
            self.assertEqual(output, "")
            return
        self._assert_logged(logged, *([scenario.warning] if scenario.warning else []))
        final = thread.timelines[1][-1][2]
        written = [message["text"] for message in final[final.index(SENT) + 1:] if message["text"]]
        reply = json.loads(output)["reply"]
        self.assertEqual(reply, "\n\n".join(written))
        for message in start.before[-1][2]:
            if message["text"] and message["author"]["role"] == "SREAgent":
                self.assertNotIn(message["text"], reply)

    def _each_flag_and_answer(self, name):
        """From the starting state name, with and without --yes, a terminal and --no-wait, and each answer the service
        can give the message. Where the message is sent and taken, the agent then answers it. Nothing is sent once the
        user declines, or without a terminal to ask in, and --no-wait matters only once the service takes the message:
        any other answer fails before the wait."""
        start = STARTS[name]
        scenario = next(iter(_scenarios(name == RUNNING).values()))
        for yes in (False, True):
            for terminal in ("yes", "no", "none") if start.asks and not yes else ("none",):
                sent = not start.asks or yes or terminal == "yes"
                for answer_name, (answer, arrives) in ANSWERS.items() if sent else [("201", (201, True))]:
                    for no_wait in (False, True) if sent and answer == 201 else (False,):
                        with self.subTest(yes=yes, terminal=terminal, no_wait=no_wait, answer=answer_name):
                            self._check(start, scenario, yes, terminal, no_wait, answer, arrives)

    def _what_the_agent_then_does(self, name):
        """From the starting state name, each thing the agent can do after the message."""
        start = STARTS[name]
        for scenario_name, scenario in _scenarios(name == RUNNING).items():
            with self.subTest(scenario=scenario_name):
                self._check(start, scenario, True, "none", False, 201, True)


# A test of each kind for each starting state, named for it: a failure names its starting state, and its subtests name
# the rest of the cell.
for _name in STARTS:
    _slug = re.sub(r"\W+", "_", _name).strip("_").lower()
    setattr(ThreadSendMatrixTests, f"test_each_flag_and_answer_from_{_slug}",
            lambda self, name=_name: self._each_flag_and_answer(name))
    setattr(ThreadSendMatrixTests, f"test_what_the_agent_then_does_from_{_slug}",
            lambda self, name=_name: self._what_the_agent_then_does(name))


# The recorded runs asked the agent to run a wait with its Azure CLI tool, and to reply DONE once it had finished.
RUN_ASK = _message("User", "Run the wait, and when it finishes, reply with the word DONE and nothing else.")
WAIT = "az group wait -n rg --custom tags.env --interval 10 --timeout 280"
REASONING = _agent("**Following the command** I need to run it exactly as given.", messageType="Reasoning")
DONE = _agent("DONE")
PONG_ASK = _message("User", "Reply with the word PONG only, and run nothing.")
PONG = _agent("PONG")
PING_ASK = _message("User", "Reply with the word PING only, and run nothing.")
PING = _agent("PING")
# A message that asks for an agent command of its own, and that agent command.
B_ASK = _message("User", "Run the wait on tag b, then reply with the word PONG only.")
WAIT_B = "az group wait -n rg --custom tags.b --interval 10 --timeout 280"
# What the agent wrote before it proposed that agent command, in two of the recorded threads.
B_INTRO = _agent("Running the specified Azure CLI wait command.")
FACTS_ASK = _message("User", "Write a numbered list of 150 short facts about resource groups, and run nothing.")
FACTS = _agent("1. A resource group holds resources that share a lifecycle.\n2. It belongs to one subscription.")
# The live run of Dec 15 started each thread with this turn.
READY_ASK = _message("User", "Reply with the word READY only, and run nothing.")
READY = _agent("READY")


def _read(at, state, *added, intro=EARLIER_INTRO, ended=False):
    """An entry of a recorded timeline: from this many seconds on, the thread reads state, and holds the message that
    asked for the run, what the agent wrote before the agent command, the agent command, Running or, once the run has
    ended, Completed, and then the messages added."""
    return at, state, [RUN_ASK, intro, _command("Completed" if ended else "Running", WAIT), *added]


class _SequenceTestCase(AgentApiTestCase):
    """Plays a thread's timelines through the real CLI, each CLI command without --yes and without a terminal, as in the
    live run, so that 'thread send' must send without asking."""

    def _thread(self, *timelines):
        """A fresh thread on the fake agent API that plays the timelines, and the fake clock it reads."""
        self.requests.clear()
        self.sleep.reset_mock()
        clock = self._use_a_fake_clock()
        thread = _Thread(self, clock, list(timelines))
        self._route("GET", MESSAGES, thread.read)
        self._route("POST", MESSAGES, thread.post)
        return clock, thread

    def _send_message(self, message, *flags):
        with patch("knack.prompting.prompt_y_n", side_effect=NoTTYException) as asked:
            code, output, errors = self._run("send", "-t", THREAD, "--message", message["text"], *flags)
        self.assertFalse(asked.called, errors)
        return code, output, errors

    def _waited(self, warns=False):
        """The reply that 'thread wait' printed, which it must exit 0 with, and with the warning that the reply may be
        the end of the turn before the last message only if warns."""
        code, output, errors = self._run("wait", "-t", THREAD)
        self.assertEqual(code, 0, errors)
        self.assertEqual(EARLIER_TURN in errors, warns, errors)
        return json.loads(output)["reply"]


class RecordedSequenceTests(_SequenceTestCase):
    """The sequences that the live runs of Dec 14 and Dec 15 recorded (see the plan's `thread send` and `thread wait`
    sections), through 'thread send' and through 'thread wait' after it. Runs 1 to 6 are the first live run's of Dec 14,
    and a1 to c3 the second's. The reply each one prints must be the agent's answer to the last message the service
    took, never the earlier turn's, and without the warning that it may be."""

    def test_a_message_listed_while_the_thread_still_reads_idle(self):
        # The live run of Dec 15: in two threads, a read right after the service took the message, before the first
        # read of Processing, gave Idle with the message listed and nothing after it. The agent hadn't started on it,
        # so the wait goes on through Processing, which lasted while the agent wrote its long answer, and prints the
        # answer, with nothing else logged.
        before = [(0, "Idle", [READY_ASK, READY])]
        after = [(0, "Idle", [READY_ASK, READY, FACTS_ASK]), (0.5, "Processing", [READY_ASK, READY, FACTS_ASK]),
                 (10, "Idle", [READY_ASK, READY, FACTS_ASK, FACTS])]
        for waits in ("send", "thread wait after send --no-wait"):
            with self.subTest(waits=waits):
                self._thread(before, after)
                if waits == "send":
                    code, output, errors = self._send_message(FACTS_ASK)
                else:
                    self.assertEqual(self._send_message(FACTS_ASK, "--no-wait")[0], 0)
                    code, output, errors = self._run("wait", "-t", THREAD)
                self.assertEqual((code, json.loads(output)["reply"], notices(errors)), (0, FACTS["text"], []), errors)

    def test_a_run_with_nothing_sent_during_it(self):
        # Run 1, the control: the thread read PendingApproval until the agent command ended, then Processing while the
        # agent finished the turn, which it ended with DONE 2 seconds after the run, and then Idle. 'thread wait'
        # waits through that Processing for the turn's ending, wherever it starts.
        control = [_read(0, "PendingApproval", intro=REASONING), _read(60, "Processing", intro=REASONING, ended=True),
                   _read(62, "Idle", DONE, intro=REASONING, ended=True)]
        for starts_at in (0, 60.5, 90):
            with self.subTest(thread_wait_starts_at=starts_at):
                clock, _ = self._thread(control)
                clock[0] = starts_at
                self.assertEqual(self._waited(), "DONE")
        # A message sent while the thread read Processing right after a run got 422, since the agent was still
        # working: send fails without waiting, and the turn still ends with DONE.
        for flags in ((), ("--no-wait",)):
            with self.subTest(send=flags):
                clock, thread = self._thread(control)
                clock[0] = 60.5
                code, output, errors = self._send_message(PONG_ASK, *flags)
                self.assertEqual((code, output), (1, ""), errors)
                self.assertIn("so it can't take another message yet", errors)
                self.assertEqual((len(thread.posts), self.sleep.call_count), (1, 0))
                self.assertEqual(self._waited(), "DONE")

    def test_a_message_sent_during_a_run(self):
        # Runs 2 to 6, and seven earlier threads: the service took the message, the thread read Processing from the
        # first read after that, and the agent answered the message while the agent command went on. The thread then
        # read Idle, also once the run had ended, and nothing more came: the earlier turn never ended with DONE. In two
        # of the earlier threads the message asked for a long answer, and the run ended while the agent wrote it.
        during = [_read(0, "PendingApproval")]
        pong = [_read(0, "Processing", PONG_ASK), _read(1.5, "Processing", PONG_ASK, PONG),
                _read(2, "Idle", PONG_ASK, PONG), _read(60, "Idle", PONG_ASK, PONG, ended=True)]
        facts = [_read(0, "Processing", FACTS_ASK), _read(6, "Processing", FACTS_ASK, ended=True),
                 _read(28, "Idle", FACTS_ASK, FACTS, ended=True)]
        for ask, after, answer in ((PONG_ASK, pong, PONG), (FACTS_ASK, facts, FACTS)):
            with self.subTest(message=ask["text"], waits="send"):
                self._thread(during, after)
                code, output, errors = self._send_message(ask)
                self.assertEqual(code, 0, errors)
                self.assertEqual(json.loads(output)["reply"], answer["text"])
                self.assertNotIn(EARLIER_TURN, errors)
            # 'thread wait' right after 'send --no-wait' returns, as in run 5, while the answer is being listed, while
            # the run goes on after the answer, and after the run.
            for later in (0, 1.7, 30, 90):
                with self.subTest(message=ask["text"], waits=f"thread wait {later} s after send --no-wait"):
                    clock, _ = self._thread(during, after)
                    code, _, errors = self._send_message(ask, "--no-wait")
                    self.assertEqual(code, 0, errors)
                    clock[0] += later
                    self.assertEqual(self._waited(), answer["text"])

    def test_a_second_message_while_the_agent_works_on_the_first(self):
        # Run 6: a second message, 1.1 seconds after the first, while the thread read Processing, got 422 and wasn't
        # queued, and the agent answered the first only. send fails without waiting, and 'thread wait' then prints the
        # answer to the first message.
        during = [_read(0, "PendingApproval")]
        pong = [_read(0, "Processing", PONG_ASK), _read(2, "Idle", PONG_ASK, PONG),
                _read(60, "Idle", PONG_ASK, PONG, ended=True)]
        for flags in ((), ("--no-wait",)):
            with self.subTest(second=flags):
                clock, thread = self._thread(during, pong)
                self.assertEqual(self._send_message(PONG_ASK, "--no-wait")[0], 0)
                clock[0] += 1.1
                code, output, errors = self._send_message(PING_ASK, *flags)
                self.assertEqual((code, output), (1, ""), errors)
                self.assertIn("so it can't take another message yet", errors)
                self.assertEqual((len(thread.posts), self.sleep.call_count), (2, 0))
                self.assertEqual(self._waited(), "PONG")

    def test_a_second_message_once_the_agent_has_answered_the_first(self):
        # Run 3: once the agent had answered the first message, the thread read Idle while the run went on, and a
        # second message, sent 8.8 seconds after the first, got 201 and its own answer.
        during = [_read(0, "PendingApproval")]
        pong = [_read(0, "Processing", PONG_ASK), _read(1.5, "Processing", PONG_ASK, PONG),
                _read(2, "Idle", PONG_ASK, PONG)]
        ping = [_read(0, "Processing", PONG_ASK, PONG, PING_ASK),
                _read(1.5, "Processing", PONG_ASK, PONG, PING_ASK, PING),
                _read(2, "Idle", PONG_ASK, PONG, PING_ASK, PING),
                _read(55, "Idle", PONG_ASK, PONG, PING_ASK, PING, ended=True)]
        for waits in ("send", "thread wait"):
            with self.subTest(waits=waits):
                clock, thread = self._thread(during, pong, ping)
                self.assertEqual(self._send_message(PONG_ASK, "--no-wait")[0], 0)
                clock[0] += 8.8
                if waits == "send":
                    code, output, errors = self._send_message(PING_ASK)
                    self.assertEqual(code, 0, errors)
                    self.assertNotIn(EARLIER_TURN, errors)
                    reply = json.loads(output)["reply"]
                else:
                    self.assertEqual(self._send_message(PING_ASK, "--no-wait")[0], 0)
                    reply = self._waited()
                self.assertEqual((reply, len(thread.posts)), ("PING", 2))

    def test_the_earlier_turns_run_ends_while_one_for_the_message_runs(self):
        # The second live run, variants a and b: the message asked for an agent command of its own, which waited for
        # approval and then ran. 'thread wait', started once it ran, read PendingApproval with both agent commands
        # running, then with the earlier turn's Completed and the new one still running, and Processing once that one
        # had ended; the agent then wrote PONG, and the earlier turn's DONE never came. Each check that saw the earlier
        # turn's agent command run also listed the new one after the message, so the agent had already started on the
        # message, and the reply comes without the warning. In a3 the agent wrote a line before its agent command,
        # which the reply holds too.
        during = [_read(0, "PendingApproval")]
        runs = {
            "b1 to b3, send --no-wait": (("--no-wait",), (), "PONG"),
            "a3, send": ((), (B_INTRO,), f"{B_INTRO['text']}\n\nPONG"),
        }
        for name, (flags, preamble, reply) in runs.items():
            after = [_read(0, "Processing", B_ASK),
                     _read(3.4, "PendingApproval", B_ASK, *preamble, _command("Pending", WAIT_B)),
                     _read(9, "PendingApproval", B_ASK, *preamble, _command("Running", WAIT_B)),
                     _read(24.4, "PendingApproval", B_ASK, *preamble, _command("Running", WAIT_B), ended=True),
                     _read(55.5, "Processing", B_ASK, *preamble, _command("Completed", WAIT_B), ended=True),
                     _read(57.8, "Idle", B_ASK, *preamble, _command("Completed", WAIT_B), PONG, ended=True)]
            with self.subTest(run=name):
                clock, thread = self._thread(during, after)
                self.assertEqual(self._send_message(B_ASK, *flags)[0], 0)
                clock[0] = thread.taken_at + 9.5
                self.assertEqual(self._waited(), reply)

    def test_the_earlier_turns_run_ends_while_one_for_the_message_waits_for_approval(self):
        # The second live run, variant c: the agent command the message asked for waited for approval, and the earlier
        # turn's ended meanwhile. send returned once the new agent command waited, while the earlier one still ran,
        # and 'thread wait', started after that one had ended, returned at its first check. Each printed what the
        # agent had written after the message as the reply, in c1 a line before its agent command, and named the
        # agent command waiting for approval. Neither saw the earlier turn's agent command run and then end, so
        # neither warns that the reply may be the end of that turn.
        during = [_read(0, "PendingApproval")]
        for name, preamble in (("c1", (B_INTRO,)), ("c2", ())):
            after = [_read(0, "Processing", B_ASK), _read(4.9, "Processing", B_ASK, *preamble),
                     _read(5.4, "PendingApproval", B_ASK, *preamble, _command("Pending", WAIT_B)),
                     _read(22.1, "PendingApproval", B_ASK, *preamble, _command("Pending", WAIT_B), ended=True)]
            with self.subTest(run=name):
                clock, thread = self._thread(during, after)
                sent = self._send_message(B_ASK)
                clock[0] = thread.taken_at + 31
                for waits, (code, output, errors) in (("send", sent), ("thread wait", self._run("wait", "-t", THREAD))):
                    self.assertEqual(code, 0, f"{waits}: {errors}")
                    printed = json.loads(output)
                    self.assertEqual((printed["reply"], printed["state"]),
                                     (preamble[0]["text"] if preamble else "", "PendingApproval"), waits)
                    self.assertIn(f"before it runs:\n  {WAIT_B}", errors)
                    self.assertNotIn(EARLIER_TURN, errors)


class EarlierTurnTests(_SequenceTestCase):
    """Sequences no run recorded, in which a message is sent while an approved agent command from the turn before it
    runs. The CLI warns that the reply may be the end of that earlier turn when it saw the agent command run, at
    'thread send''s check before sending or at a check of the wait, and the agent command had finished by the first
    sign of the agent starting on the message, Processing or a message after it, and only then."""

    def test_the_earlier_turns_run_ends_before_the_agent_starts_on_the_message(self):
        # Once the run has ended, the thread reads Processing while the agent ends the earlier turn, whose DONE comes
        # after the message, or reads Idle once DONE is there. The CLI can't tell that from an answer to the message,
        # so it prints it as the reply, and warns.
        during = [_read(0, "PendingApproval")]
        processing = [_read(0, "PendingApproval", PONG_ASK), _read(60, "Processing", PONG_ASK, ended=True),
                      _read(62, "Idle", PONG_ASK, DONE, ended=True)]
        idle = [_read(0, "PendingApproval", PONG_ASK), _read(60, "Idle", PONG_ASK, DONE, ended=True)]
        for name, after in (("Processing", processing), ("Idle", idle)):
            with self.subTest(after_the_run=name, waits="send"):
                self._thread(during, after)
                code, output, errors = self._send_message(PONG_ASK)
                self.assertEqual((code, json.loads(output)["reply"]), (0, "DONE"), errors)
                self.assertIn(EARLIER_TURN, errors)
                self.assertIn(f"'az sre thread list-messages --thread-id {THREAD}' with the same agent options", errors)
            with self.subTest(after_the_run=name, waits="thread wait after send --no-wait"):
                self._thread(during, after)
                self.assertEqual(self._send_message(PONG_ASK, "--no-wait")[0], 0)
                self.assertEqual(self._waited(warns=True), "DONE")

    def test_the_earlier_turns_run_ends_while_send_sends_the_message(self):
        # send's check before sending saw the earlier turn's agent command run, and it ended before the service took
        # the message, so no check of the wait sees it run: the thread reads Processing from the first check, and the
        # earlier turn's DONE comes after the message. send saw the run, so it warns.
        during = [_read(0, "PendingApproval")]
        after = [_read(0, "Processing", PONG_ASK, ended=True), _read(2, "Idle", PONG_ASK, DONE, ended=True)]
        self._thread(during, after)
        code, output, errors = self._send_message(PONG_ASK)
        self.assertEqual((code, json.loads(output)["reply"]), (0, "DONE"), errors)
        self.assertIn(EARLIER_TURN, errors)

    def test_the_earlier_turns_run_has_ended_when_one_for_the_message_runs(self):
        # The first sign of the agent starting on the message is an agent command for it, one that needed no
        # approval, running while the thread reads PendingApproval, and the earlier turn's agent command has finished
        # by then. Only an agent command before the last user message is the earlier turn's, so the one that runs for
        # the message doesn't hide that the earlier one ended, and the CLI warns.
        during = [_read(0, "PendingApproval")]
        after = [_read(0, "PendingApproval", B_ASK),
                 _read(1, "PendingApproval", B_ASK, _command("Running", WAIT_B), ended=True),
                 _read(31, "Processing", B_ASK, _command("Completed", WAIT_B), ended=True),
                 _read(33, "Idle", B_ASK, _command("Completed", WAIT_B), PONG, ended=True)]
        with self.subTest(waits="send"):
            self._thread(during, after)
            code, output, errors = self._send_message(B_ASK)
            self.assertEqual((code, json.loads(output)["reply"]), (0, "PONG"), errors)
            self.assertIn(EARLIER_TURN, errors)
        with self.subTest(waits="thread wait after send --no-wait"):
            self._thread(during, after)
            self.assertEqual(self._send_message(B_ASK, "--no-wait")[0], 0)
            self.assertEqual(self._waited(warns=True), "PONG")

    def test_the_earlier_turns_run_still_runs_when_the_agent_starts_on_the_message(self):
        # The agent starts on the message while the run goes on, as in the live runs: the thread reads Processing, or
        # lists the answer while it reads PendingApproval or Idle. The whole thread is read once, at that first sign,
        # so the run may end before the answer, as in the second and fourth sequences. In the last two, the wait has
        # found the last user message before that read, and the run's agent command comes before that message, so the
        # read must still start at the beginning of the thread. The reply is the answer, without the warning.
        during = [_read(0, "PendingApproval")]
        sequences = {
            "Processing, then the answer during the run": [
                _read(0, "PendingApproval", PONG_ASK), _read(1, "Processing", PONG_ASK),
                _read(2.5, "Idle", PONG_ASK, PONG), _read(60, "Idle", PONG_ASK, PONG, ended=True)],
            "Processing, then the run ends before the answer": [
                _read(0, "PendingApproval", PONG_ASK), _read(1, "Processing", PONG_ASK),
                _read(1.5, "Processing", PONG_ASK, ended=True), _read(2.5, "Idle", PONG_ASK, PONG, ended=True)],
            "the answer listed during the run": [
                _read(0, "PendingApproval", PONG_ASK), _read(1, "PendingApproval", PONG_ASK, PONG),
                _read(2.5, "Idle", PONG_ASK, PONG), _read(60, "Idle", PONG_ASK, PONG, ended=True)],
            "the answer listed, then the run ends": [
                _read(0, "PendingApproval", PONG_ASK), _read(1, "PendingApproval", PONG_ASK, PONG),
                _read(1.5, "Idle", PONG_ASK, PONG, ended=True)],
            # Once the agent has started, a later check that sees the run with nothing after the message doesn't
            # count, although the run then ends before the answer.
            "Processing, then PendingApproval again until the run ends": [
                _read(0, "PendingApproval", PONG_ASK), _read(1, "Processing", PONG_ASK),
                _read(2, "PendingApproval", PONG_ASK), _read(2.5, "Processing", PONG_ASK, ended=True),
                _read(3.5, "Idle", PONG_ASK, PONG, ended=True)],
            "the answer listed with Idle during the run": [
                _read(0, "PendingApproval", PONG_ASK), _read(1, "Idle", PONG_ASK, PONG),
                _read(60, "Idle", PONG_ASK, PONG, ended=True)],
            "Idle, then PendingApproval during the run, then Processing": [
                _read(0, "Idle", PONG_ASK), _read(1, "PendingApproval", PONG_ASK), _read(2, "Processing", PONG_ASK),
                _read(3.5, "Idle", PONG_ASK, PONG), _read(60, "Idle", PONG_ASK, PONG, ended=True)],
        }
        for name, after in sequences.items():
            with self.subTest(sequence=name, waits="send"):
                self._thread(during, after)
                code, output, errors = self._send_message(PONG_ASK)
                self.assertEqual((code, json.loads(output)["reply"]), (0, "PONG"), errors)
                self.assertNotIn(EARLIER_TURN, errors)
            with self.subTest(sequence=name, waits="thread wait after send --no-wait"):
                self._thread(during, after)
                self.assertEqual(self._send_message(PONG_ASK, "--no-wait")[0], 0)
                self.assertEqual(self._waited(), "PONG")
