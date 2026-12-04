# --------------------------------------------------------------------------------------------
# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License. See License.txt in the project root for license information.
#
# Overrides for the agent data-plane commands, generated from the provisional
# TypeSpec under specification/app/data-plane (via its Swagger). The generated
# commands under aaz/latest/sre/thread build every request; this module adds
# what the Swagger can't express:
#   - --agent-url instead of --resource-group and --agent-name, which skips
#     the ARM lookup of the agent's endpoint, and an https *.azuresre.ai check
#     on any endpoint before a token is sent to it;
#   - per-call options that don't follow redirects, and agent_api.py's rules
#     for when a request is sent again, which custom.py's _data_plane_request
#     follows too;
#   - readable errors for the agent API's five JSON error shapes, its HTML
#     pages and an agent without an endpoint yet, including the roles a 403
#     needs (also from agent_api.py);
#   - 'thread list --title-contains' and '--needs-attention', paging in
#     'thread list-messages', the subagent check in 'thread create', the
#     question 'thread send' asks before it cancels pending approvals, and
#     'thread wait', which 'thread create' and 'send' run unless --no-wait.
# Classes without @register_command keep the generated command's name, help,
# examples and preview flag, which scripts/generate_sre_extension.py sets.
# commands.py registers the commands defined here like those in custom.py.
# --------------------------------------------------------------------------------------------

# pylint: disable=protected-access,too-few-public-methods

import time
from urllib.parse import urlparse

from azure.cli.core.aaz import (
    AAZBoolArg, AAZHttpOperation, AAZIntArg, AAZIntArgFormat, AAZStrArg, has_value, register_client,
    register_command)
from azure.cli.core.aaz.exceptions import AAZUnknownFieldError
from azure.cli.core.azclierror import (
    AzCLIError, AzureInternalError, CLIError, InvalidArgumentValueError, ResourceNotFoundError)
from azure.cli.core.util import user_confirmation
from azure.core.exceptions import HttpResponseError
from knack.log import get_logger

from . import agent_api
from .aaz.latest._clients import AAZMicrosoftAppDataPlaneClient
from .aaz.latest.sre.thread import Create as _GeneratedThreadCreate
from .aaz.latest.sre.thread import List as _GeneratedThreadList
from .aaz.latest.sre.thread import ListMessages as _GeneratedThreadListMessages
from .aaz.latest.sre.thread import ListNeedsAttention as _GeneratedThreadListNeedsAttention
from .aaz.latest.sre.thread import Send as _GeneratedThreadSend
from .aaz.latest.sre.thread import Show as _GeneratedThreadShow
from .aaz.latest.sre.thread import ShowSubagent as _GeneratedThreadShowSubagent
from .custom import _arg_value, _is_azuresre_https_url, _missing_agent_endpoint_error, _validate_agent_url
from .roles import READ_ROLES, WRITE_ROLES, role_names

logger = get_logger(__name__)

# The generated client, and the subclass of it that the data-plane operations use instead (_AgentApiClient).
DATA_PLANE_CLIENT = "AAZMicrosoftAppDataPlaneClient_sre"
AGENT_API_CLIENT = "SreAgentApiClient_sre"

WAIT_TIMEOUT_SECONDS = 3600
WAIT_INTERVAL_SECONDS = 1
# How long 'thread wait' waits for the agent to start on the last message before it gives up.
NOT_STARTED_SECONDS = 60
# There's no largest page, so this only bounds how much each request returns.
MESSAGES_PAGE_SIZE = 100
# The largest --top and --skip, since the API description declares them as 32-bit integers.
MAX_PAGING_VALUE = 2147483647
THREAD_FILTER_FIELDS = (
    "source, title, id, incidentId, incidentStatus, threadOrigin, agentMode, favorite and modelTier")
# 'thread list --orderby': the default, which scripts/generate_sre_extension.py sets, and the fields seen to work.
DEFAULT_THREAD_ORDER = "modifiedTimestamp desc"
THREAD_ORDER_FIELDS = "modifiedTimestamp, createdTimestamp and title"
# AAZ reads a string option's value as shorthand syntax. scripts/generate_sre_extension.py gives the generated options
# that take free text the same note.
SHORTHAND_NOTE = ("A value that starts with a single quote, or is exactly null or ??, is read as shorthand syntax; to "
                  "pass it as written, wrap it in single quotes and write each single quote in it as '/.")
# Message fields that hold an agent command waiting for approval.
_EXECUTION_FIELDS = ("azCliExecution", "kubectlExecution", "psqlExecution")


def _optional_arg(args, name):
    """The value of an argument that only some commands define, or None."""
    try:
        return _arg_value(getattr(args, name))
    except AAZUnknownFieldError:
        return None


@register_client(AGENT_API_CLIENT)
class _AgentApiClient(AAZMicrosoftAppDataPlaneClient):
    """The generated data-plane client, except that --agent-url gives the agent's endpoint, and an agent without one
    yet gets a clear error.

    The generated client always reads the endpoint from the agent's ARM resource, and AAZ has no public way for a
    command to give a client its endpoint, so this subclass is registered under its own name and _AgentApiOperation
    points the generated operations at it. It's the one part that needs a hook from AAZ; the endpoint check and the
    other rules are in _AgentDataPlaneCommand.pre_operations and _AgentApiOperation."""

    @classmethod
    def _build_base_url(cls, ctx, **kwargs):
        agent_url = _optional_arg(ctx.args, "agent_url")
        if agent_url:
            return _validate_agent_url(agent_url)
        # What the generated method does, except that an agent whose ARM resource has no agentEndpoint yet, as while
        # it's provisioning, gets a clear error rather than AAZ's plain 'ResourceNotFoundError'.
        cls._fetch_endpoint(ctx, **kwargs)
        endpoint = ctx.selectors.endpoint.get()
        endpoint = endpoint.to_serialized_data() if has_value(endpoint) else None
        if not endpoint:
            raise _missing_agent_endpoint_error(_arg_value(ctx.args.agent_name))
        return endpoint


def _reject_web_page(response):
    """azure-core's raw_response_hook: fail on a successful answer that holds the agent web app's page instead of
    data, as the agent's API gives for a GET on a route it doesn't have."""
    http_response, http_request = response.http_response, response.http_request
    if 200 <= http_response.status_code < 300:
        agent_api.refuse_web_page(
            http_response.headers.get("Content-Type"), http_request.method, urlparse(http_request.url).path)


class _AgentApiOperation:
    """What every generated operation on the agent's API gets: the client that takes --agent-url, per-call options,
    and agent_api's rules for sending a request again. The generated commands call their operations without options,
    so _AgentDataPlaneCommand puts this class first in the bases of each one."""

    CLIENT_TYPE = AGENT_API_CLIENT

    def __call__(self, *args, **kwargs):
        options = {
            **kwargs,
            # azure-core removes the token from a request redirected to another host, but in older releases, such as
            # the 1.35.1 that Azure CLI 2.81 bundles, a retry of that request gets it back.
            "permit_redirects": False,
            # azure-core would send a 500, which the agent's API answers bad OData with, again, and a POST after a
            # 500, 503 or 504, which could start the agent twice. agent_api.send applies the shared rules instead.
            "retry_status": 0,
            "raw_response_hook": _reject_web_page,
        }
        call = super().__call__
        return agent_api.send(lambda: call(*args, **options), self.method)


_TARGET_OPTIONS = "Provide --resource-group and --agent-name, or --agent-url for an agent outside your subscription."


def _check_target(args):
    """Require --resource-group with --agent-name, or --agent-url, before anything is sent.

    With --agent-url, --resource-group is ignored, since a configured default group fills it. Every problem raises
    the same error type.
    """
    agent_url = _optional_arg(args, "agent_url")
    if agent_url and _arg_value(args.agent_name):
        raise InvalidArgumentValueError(f"--agent-url can't be combined with --agent-name. {_TARGET_OPTIONS}")
    if agent_url:
        _validate_agent_url(agent_url)
    elif not (_arg_value(args.agent_name) and _arg_value(args.resource_group)):
        raise InvalidArgumentValueError(_TARGET_OPTIONS)


def _is_agent_response(response):
    request = getattr(response, "request", None)
    hostname = urlparse(getattr(request, "url", "") or "").hostname or ""
    return hostname.endswith(".azuresre.ai")


class _AgentDataPlaneCommand:
    """What every data-plane command adds to the command it extends: --agent-url, the endpoint check, the shared
    rules for the agent's API in its operations, and readable errors.

    Put it before the generated command in the bases. Only mixins such as _WaitsForReply, whose methods call
    super(), go before it.
    """

    # The roles a 403 names.
    ROLES = READ_ROLES
    # Whether the user gave --agent-url, for a command that _call runs on another one's behalf with the endpoint.
    _given_agent_url = None

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        # Build this class's arguments instead of reusing the generated command's cached ones.
        cls._args_schema = None
        cls._arguments_schema = None
        # Run the generated operations through _AgentApiOperation.
        for name in dir(cls):
            operation = getattr(cls, name)
            if (isinstance(operation, type) and issubclass(operation, AAZHttpOperation)
                    and operation.CLIENT_TYPE == DATA_PLANE_CLIENT):
                setattr(cls, name, type(name, (_AgentApiOperation, operation), {}))

    @classmethod
    def _build_arguments_schema(cls, *args, **kwargs):
        if cls._args_schema is not None:
            return cls._args_schema
        schema = super()._build_arguments_schema(*args, **kwargs)
        schema.agent_name._required = False
        schema.resource_group._required = False
        schema.agent_url = AAZStrArg(
            options=["--agent-url"],
            help="Endpoint of an agent outside your subscription, such as "
                 "`https://<agent>.<hash>.<region>.azuresre.ai`. Use it instead of --resource-group and "
                 "--agent-name. --resource-group is ignored with it, so a default group can stay configured. The "
                 "agent's owner can get it with 'az sre endpoint show'.",
        )
        return schema

    def _handler(self, command_args):
        try:
            return super()._handler(command_args)
        except HttpResponseError as ex:
            response = getattr(ex, "response", None)
            if response is None or not _is_agent_response(response):
                raise  # Errors from the ARM lookup keep Azure CLI's handling.
            raise self._agent_api_error(response) from ex

    def pre_operations(self):
        _check_target(self.ctx.args)
        self._check_endpoint()
        super().pre_operations()

    def _check_endpoint(self):
        """Find the agent's endpoint, from --agent-url or the agent's ARM resource, and refuse one that isn't https
        *.azuresre.ai before any request sends a token to it. The operations reuse the client this builds, and
        follow-up commands reuse the endpoint (see _call)."""
        client = self.ctx.get_http_client(AGENT_API_CLIENT)
        try:
            endpoint = client.format_url("")
        except (KeyError, IndexError, ValueError):
            endpoint = None  # The endpoint has braces in it, so it can't be an agent's.
        if not _is_azuresre_https_url(endpoint):
            raise CLIError(f"Refusing to call agent endpoint {endpoint!r}: it is not an https endpoint on *.azuresre.ai.")
        self.ctx.sre_agent_endpoint = endpoint

    def _agent_url_given(self):
        """Whether the user named the agent with --agent-url, and so may have no access to its ARM resource."""
        if self._given_agent_url is not None:
            return self._given_agent_url
        return bool(_optional_arg(self.ctx.args, "agent_url"))

    def _hint(self, with_resource, without_resource):
        """The hint that suits how the user named the agent: a command on its ARM resource, or its owner."""
        return without_resource if self._agent_url_given() else with_resource

    def _agent_api_error(self, response):
        status, message, page = agent_api.read_error(response)
        return self._explain(status, message) or self._general_error(status, message, page)

    def _general_error(self, status, message, page):
        if status == 404 and message is not None:
            return self._not_found(message)
        if status == 500 and page:
            return AzureInternalError(self._page_message())
        error_type, text = agent_api.general_error(status, message, page, self.ROLES, self._agent_url_given())
        return error_type(text)

    def _explain(self, status, message):  # pylint: disable=unused-argument
        """A command-specific error for this response, or None for the general one."""
        return None

    def _not_found(self, message):
        thread_id = _optional_arg(self.ctx.args, "thread_id")
        if thread_id:
            return ResourceNotFoundError(f"Thread '{thread_id}' wasn't found on the agent.")
        return ResourceNotFoundError(f"The agent's API answered 404: {message}")

    def _page_message(self):
        """The error for a 500 with the agent's web page instead of an error body."""
        return agent_api.page_message(self._agent_url_given())

    def _call(self, command_cls, **command_args):
        """Run another data-plane command against the endpoint this one already resolved, without a second ARM
        lookup."""
        command = command_cls(cli_ctx=self.cli_ctx)
        command._given_agent_url = self._agent_url_given()
        return command(command_args={
            "agent_url": self.ctx.sre_agent_endpoint, "subscription": self.ctx.subscription_id, **command_args})


class _MessagePages:
    """Reads a thread's messages with the generated list-messages operation, a page at a time."""

    def _messages_page(self, top, skip):
        self.ctx.args.top = top
        self.ctx.args.skip = skip
        self.ThreadMessagesList(ctx=self.ctx)()
        page = self.ctx.vars.instance.to_serialized_data() or {}
        state = page.get("state")
        return page.get("value") or [], state if isinstance(state, str) else None

    def _list_messages(self, top=None, skip=0):
        """Every message from skip on, or the first top of them.

        The API returns no nextLink or total, so a short page means the end. While the agent is writing a reply,
        the service also puts that reply, marked isComplete false, first on every page; it's left out, and the next
        page starts after the complete messages read so far. Whether the service counts that reply toward top
        isn't known. So with top, a page asks for one message more than is still needed, if that's no more than a
        full page: whether or not the reply counts, that page then holds every message still needed, and the list is
        trimmed to top. And a page is short only by its full length, which costs at most one more request, and a
        page without a complete message ends the list too."""
        messages = []
        while True:
            if top is None:
                size = MESSAGES_PAGE_SIZE
            else:
                # --top 0 still asks for none.
                size = min(MESSAGES_PAGE_SIZE, top - len(messages) + 1) if top else 0
            page, _ = self._messages_page(size, skip + len(messages))
            complete = [message for message in page if message.get("isComplete") is not False]
            messages.extend(complete)
            if len(page) < size or not complete or (top is not None and len(messages) >= top):
                return messages if top is None else messages[:top]


class _ThreadListNeedsAttention(_AgentDataPlaneCommand, _GeneratedThreadListNeedsAttention):
    """Not registered: returns the items waiting on the user across the agent, such as agent commands that need
    approval, to a command that runs it with _call, as 'thread list --needs-attention' does."""


class ThreadList(_AgentDataPlaneCommand, _GeneratedThreadList):

    # The --filter value as given, before --title-contains joins it.
    _given_filter = None
    # The --top value as given, when the request asks for one more thread to find out whether there are more.
    _given_top = None
    # What --needs-attention lists instead of threads.
    _needs_attention = None

    @classmethod
    def _build_arguments_schema(cls, *args, **kwargs):
        if cls._args_schema is not None:
            return cls._args_schema
        schema = super()._build_arguments_schema(*args, **kwargs)
        schema.title_contains = AAZStrArg(
            options=["--title-contains"],
            help="Only threads whose title contains this text, ignoring case. " + SHORTHAND_NOTE,
        )
        schema.needs_attention = AAZBoolArg(
            options=["--needs-attention"],
            help="List what's waiting on you across the agent instead of threads, such as agent commands that "
                 "need approval. Ignores the other options.",
        )
        return schema

    def pre_operations(self):
        super().pre_operations()
        self._given_filter = _arg_value(self.ctx.args.filter)
        title = _arg_value(self.ctx.args.title_contains)
        if title:
            # OData string literals escape a single quote by doubling it.
            clause = "contains(tolower(title),'{}')".format(title.lower().replace("'", "''"))
            self.ctx.args.filter = f"({self._given_filter}) and {clause}" if self._given_filter else clause
        self._given_top = None
        top = _arg_value(self.ctx.args.top)
        if top:
            # The API returns no nextLink or total, so one thread more than --top says whether there are more.
            self._given_top = top
            self.ctx.args.top = min(top + 1, MAX_PAGING_VALUE)

    def _output(self, *args, **kwargs):
        if _arg_value(self.ctx.args.needs_attention):
            # What's waiting on you isn't paged: it's listed whole, without the warning about more threads.
            return self._needs_attention
        threads = super()._output(*args, **kwargs)
        if self._given_top is None or not isinstance(threads, list) or len(threads) <= self._given_top:
            return threads
        logger.warning(
            "There are more threads than the %s listed. Run the same command with --skip %s to list the next ones, "
            "or with a larger --top.", self._given_top, (_arg_value(self.ctx.args.skip) or 0) + self._given_top)
        return threads[:self._given_top]

    def _execute_operations(self):
        if not _arg_value(self.ctx.args.needs_attention):
            super()._execute_operations()
            return
        self.pre_operations()
        self._needs_attention = self._call(_ThreadListNeedsAttention)
        self.post_operations()

    def _page_message(self):
        # The clause --title-contains adds can't be what the agent couldn't run, and neither can the default order.
        order = _arg_value(self.ctx.args.orderby)
        order = None if order == DEFAULT_THREAD_ORDER else order
        if not (self._given_filter or order):
            return super()._page_message()
        if not order:
            return ("The agent couldn't run the filter (500). It answers this way to a syntax error or a field it "
                    f"can't filter on. Filterable fields include {THREAD_FILTER_FIELDS}.")
        sorts = f"Fields it sorts on include {THREAD_ORDER_FIELDS}."
        if not self._given_filter:
            return (f"The agent couldn't sort by '{order}' (500). It answers this way to a syntax error or a field "
                    f"it can't sort on. {sorts}")
        return ("The agent couldn't run the filter or the sort order (500). It answers this way to a syntax error or a "
                f"field it can't filter or sort on. Filterable fields include {THREAD_FILTER_FIELDS}. {sorts}")


class ThreadShow(_AgentDataPlaneCommand, _GeneratedThreadShow):
    pass


class ThreadListMessages(_AgentDataPlaneCommand, _MessagePages, _GeneratedThreadListMessages):

    _messages = None

    def _execute_operations(self):
        self.pre_operations()
        self._messages = self._list_messages(_arg_value(self.ctx.args.top), _arg_value(self.ctx.args.skip) or 0)
        self.post_operations()

    def _output(self, *args, **kwargs):
        return self._messages


def _is_user(message):
    return str((message.get("author") or {}).get("role") or "").lower() == "user"


def _is_reasoning(message):
    """Whether the message is one of the agent's reasoning summaries, which the service marks with messageType
    Reasoning."""
    return str(message.get("messageType") or "").lower() == "reasoning"


def _reply(messages):
    """The text of the agent's messages since the last user message, and those messages.

    The service answers a sent message with an empty ID, so the reply starts after the last message a user
    wrote. The text leaves out the agent's reasoning summaries, but the messages returned keep them, so the
    checks for pending commands and questions read every message the agent wrote."""
    start = 0
    for index, message in enumerate(messages):
        if _is_user(message):
            start = index + 1
    replies = messages[start:]
    texts = (m.get("text") for m in replies if not _is_reasoning(m))
    text = "\n\n".join(t.strip() for t in texts if isinstance(t, str) and t.strip())
    return text, replies


def _shown(text):
    """Text the agent wrote, for a question or a warning, with each character that isn't printable escaped as repr()
    would, such as \\r or \\x1b, so that the terminal shows all of it and can't be made to show something else."""
    return "".join(char if char.isprintable() else char.encode("unicode_escape").decode("ascii") for char in str(text))


def _shown_lines(text):
    """Like _shown, for longer text such as a question or a reply, but keeping its line breaks and tabs."""
    lines = str(text).replace("\r\n", "\n").split("\n")
    return "\n".join("\t".join(_shown(part) for part in line.split("\t")) for line in lines)


def _pending_commands(messages):
    """The text of each agent command in the messages that waits for a decision, as a question or a warning shows
    it."""
    for message in messages:
        for field in _EXECUTION_FIELDS:
            execution = message.get(field)
            if isinstance(execution, dict) and execution.get("status") in ("Pending", "PendingAuthorization"):
                yield _shown(execution.get("command") or field)


def _pending_questions(messages):
    """The agent's unanswered questions, each with its options, as a warning shows them."""
    for message in messages:
        question = message.get("userQuestion")
        if isinstance(question, dict) and question.get("status") == "Pending" and question.get("question"):
            options = [option.get("label") for option in question.get("options") or [] if isinstance(option, dict)]
            options = [_shown(label) for label in options if label]
            yield _shown_lines(question["question"]) + (f" ({', '.join(options)})" if options else "")


@register_command("sre thread wait", is_preview=True)
class ThreadWait(_AgentDataPlaneCommand, _MessagePages, _GeneratedThreadListMessages):
    __doc__ = f"""Wait until the agent stops working on a thread.

    Checks the thread every --interval seconds until the agent has answered the last message and stopped working on it, then prints the thread's ID, its state and the agent's reply to the last user message. When the agent is waiting for an approval or for your answer to a question, the command says so. The command fails if the service reports that the run failed (state Failed), when --timeout is reached, or when the agent hasn't started on the last message after 60 seconds.
    Needs a running agent and any SRE Agent role on it: {role_names(READ_ROLES)}.

    :example: Wait up to 10 minutes for the agent's reply
        az sre thread wait -g myrg --agent-name myagent --thread-id <thread-id> --timeout 600
    """

    _result = None
    # Where the thread's last user message is, so later checks read the thread from there on.
    _from = 0

    @classmethod
    def _build_arguments_schema(cls, *args, **kwargs):
        if cls._args_schema is not None:
            return cls._args_schema
        schema = super()._build_arguments_schema(*args, **kwargs)
        # The polling sets the page itself.
        schema.top._registered = False
        schema.skip._registered = False
        schema.timeout = AAZIntArg(
            options=["--timeout"],
            help="Seconds to wait before giving up.",
            default=WAIT_TIMEOUT_SECONDS,
            fmt=AAZIntArgFormat(minimum=1),
        )
        schema.interval = AAZIntArg(
            options=["--interval"],
            help="Seconds between checks.",
            default=WAIT_INTERVAL_SECONDS,
            fmt=AAZIntArgFormat(minimum=1),
        )
        return schema

    def _execute_operations(self):
        self.pre_operations()
        self._result = self._wait()
        self.post_operations()

    def _output(self, *args, **kwargs):
        return self._result

    def _answered(self):
        """Whether a complete message follows the thread's last user message.

        This assumes that the service lists a sent message by the time the request that sends it returns. The
        live runs are consistent with that, but it isn't confirmed: until the new message is listed, the reply to
        the message before it would count as the answer."""
        messages = self._list_messages(skip=self._from)
        users = [index for index, message in enumerate(messages) if _is_user(message)]
        if not users:
            return bool(messages)
        self._from += users[-1]
        return users[-1] < len(messages) - 1

    def _wait(self):
        thread_id = _arg_value(self.ctx.args.thread_id)
        timeout = _arg_value(self.ctx.args.timeout) or WAIT_TIMEOUT_SECONDS
        interval = _arg_value(self.ctx.args.interval) or WAIT_INTERVAL_SECONDS
        start = time.monotonic()
        started = False
        self._from = 0
        progress = self.cli_ctx.get_progress_controller()
        progress.begin()
        try:
            while True:
                progress.add(message="Waiting for the agent")
                _, state = self._messages_page(0, 0)
                # Until the agent starts on a message just sent, the state can still be Idle, or the Waiting or
                # PendingApproval from before. So the run is over only after Processing, or once it has answered.
                if state == "Processing":
                    started = True
                elif started or self._answered():
                    break
                elapsed = time.monotonic() - start
                limit = timeout if started else min(timeout, NOT_STARTED_SECONDS)
                if elapsed >= limit:
                    if started:
                        raise CLIError(
                            f"The agent was still working on thread '{thread_id}' after {limit} seconds. Run "
                            f"'az sre thread wait --thread-id {thread_id}' with the same agent options to keep "
                            "waiting.")
                    raise CLIError(
                        f"The agent didn't start on the last message in thread '{thread_id}' within {limit} "
                        f"seconds. Run 'az sre thread wait --thread-id {thread_id}' with the same agent options to "
                        "keep waiting, or " + self._hint("check the agent with 'az sre agent show'.",
                                                         "ask the agent's owner to check it."))
                time.sleep(min(interval, limit - elapsed))
        finally:
            progress.end()
        reply, replies = _reply(self._list_messages(skip=self._from))
        if state == "Failed":
            raise CLIError(f"The agent's run on thread '{thread_id}' failed."
                           + (f" It said: {_shown_lines(reply)}" if reply else ""))
        if state == "PendingApproval":
            pending = "; ".join(sorted(set(filter(None, _pending_commands(replies)))))
            logger.warning(
                "The agent is waiting for an approval on thread '%s'%s. 'az sre thread list --needs-attention' "
                "lists what's waiting; approve or reject it in the SRE Agent portal.",
                thread_id, f" before it runs: {pending}" if pending else "")
        if state == "Waiting":
            questions = "; ".join(dict.fromkeys(_pending_questions(replies)))
            logger.warning(
                "The agent is waiting for your answer on thread '%s'%s. Answer with 'az sre thread send --thread-id "
                "%s --message <answer>' with the same agent options.",
                thread_id, f": {questions}" if questions else "", thread_id)
        return {"threadId": thread_id, "state": state, "reply": reply}


class _WaitsForReply:
    """For the commands that send the agent a message: --no-wait, and otherwise 'thread wait' after the request. Put
    it before _AgentDataPlaneCommand in the bases."""

    ROLES = WRITE_ROLES
    _reply = None

    @classmethod
    def _build_arguments_schema(cls, *args, **kwargs):
        if cls._args_schema is not None:
            return cls._args_schema
        schema = super()._build_arguments_schema(*args, **kwargs)
        schema.no_wait = AAZBoolArg(
            options=["--no-wait"],
            help="Return as soon as the service accepts the message, without waiting for the agent's reply.",
        )
        return schema

    def pre_operations(self):
        self._reply = None
        super().pre_operations()

    def _wait_for_reply(self, thread_id, done):
        """Unless --no-wait, wait like 'thread wait'. done says what the request did; if the wait fails, the error
        starts with it and says how to keep waiting, since running the command again would send the message
        again."""
        if _arg_value(self.ctx.args.no_wait):
            return
        keep_waiting = (f"Run 'az sre thread wait --thread-id {thread_id}' with the same agent options to wait for "
                        "the reply.")
        try:
            self._reply = self._call(ThreadWait, thread_id=thread_id, timeout=WAIT_TIMEOUT_SECONDS,
                                     interval=WAIT_INTERVAL_SECONDS)
        except KeyboardInterrupt:
            logger.warning("%s. %s", done, keep_waiting)
            raise
        except Exception as ex:  # pylint: disable=broad-except
            reason = str(ex)
            message = f"{done}, but waiting for the agent's reply failed: {reason}"
            if "az sre thread wait" not in reason:
                message += f" {keep_waiting}"
            raise (type(ex) if isinstance(ex, AzCLIError) else CLIError)(message) from ex

    def _output(self, *args, **kwargs):
        return self._reply if self._reply is not None else super()._output(*args, **kwargs)


class _ThreadShowSubagent(_AgentDataPlaneCommand, _GeneratedThreadShowSubagent):
    """Not registered: 'thread create --subagent' runs it."""

    ROLES = WRITE_ROLES

    def _not_found(self, message):
        name = _arg_value(self.ctx.args.subagent_name)
        return InvalidArgumentValueError(
            f"Subagent '{name}' doesn't exist on the agent. " + self._hint(
                "List its subagents with 'az sre subagent list', or leave out --subagent to use the main agent.",
                "Check the name with the agent's owner, or leave out --subagent to use the main agent."))


class _ThreadState(_AgentDataPlaneCommand, _MessagePages, _GeneratedThreadListMessages):
    """Not registered: 'thread send' runs it to see whether the thread waits for an approval."""

    AZ_NAME = None
    ROLES = WRITE_ROLES
    _result = None

    def _execute_operations(self):
        self.pre_operations()
        _, state = self._messages_page(0, 0)
        commands = []
        if state == "PendingApproval":
            commands = sorted(set(filter(None, _pending_commands(_reply(self._list_messages())[1]))))
        self._result = {"state": state, "pendingCommands": commands}
        self.post_operations()

    def _output(self, *args, **kwargs):
        return self._result


class ThreadCreate(_WaitsForReply, _AgentDataPlaneCommand, _GeneratedThreadCreate):

    def pre_operations(self):
        super().pre_operations()
        subagent = _arg_value(self.ctx.args.subagent)
        if subagent:
            # The service ignores an unknown subagent. The check reuses the endpoint pre_operations found.
            self._call(_ThreadShowSubagent, subagent_name=subagent)

    def post_operations(self):
        super().post_operations()
        thread_id = (self.ctx.vars.instance.to_serialized_data() or {}).get("id")
        if not thread_id:
            raise CLIError("The agent didn't return the new thread's ID.")
        self._wait_for_reply(thread_id, f"Started thread '{thread_id}'")


class ThreadSend(_WaitsForReply, _AgentDataPlaneCommand, _GeneratedThreadSend):

    @classmethod
    def _build_arguments_schema(cls, *args, **kwargs):
        if cls._args_schema is not None:
            return cls._args_schema
        schema = super()._build_arguments_schema(*args, **kwargs)
        schema.yes = AAZBoolArg(
            options=["--yes", "-y"],
            help="Send without asking first when the agent is waiting for an approval, which the message cancels.",
        )
        return schema

    def pre_operations(self):
        super().pre_operations()
        if not _arg_value(self.ctx.args.yes):
            self._confirm(_arg_value(self.ctx.args.thread_id))

    def _confirm(self, thread_id):
        """Ask first when the thread waits for an approval: the service cancels the pending approvals and the
        commands waiting on them, and runs the new message instead."""
        thread = self._call(_ThreadState, thread_id=thread_id)
        if thread["state"] == "PendingApproval":
            commands = "; ".join(thread["pendingCommands"])
            user_confirmation(
                f"The agent is waiting for an approval on thread '{thread_id}'"
                + (f" before it runs: {commands}" if commands else "")
                + ". Sending a message cancels the pending approvals and the commands waiting on them, and the "
                "agent works on your message instead. Send it anyway?")

    def post_operations(self):
        super().post_operations()
        thread_id = _arg_value(self.ctx.args.thread_id)
        self._wait_for_reply(thread_id, f"Sent the message to thread '{thread_id}'")

    def _explain(self, status, message):
        if status == 422:
            thread_id = _arg_value(self.ctx.args.thread_id)
            return CLIError(
                f"The agent is still working on thread '{thread_id}', so it can't take another message yet. Run "
                f"'az sre thread wait --thread-id {thread_id}' with the same agent options, then send the message "
                "again.")
        return None
