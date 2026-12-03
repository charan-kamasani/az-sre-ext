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
#   - readable errors for the agent API's five JSON error shapes, its HTML
#     pages and an agent without an endpoint yet, including the roles a 403
#     needs;
#   - --message, --filter and --title-contains taken as typed, not as AAZ
#     shorthand syntax;
#   - 'thread list --title-contains' and '--needs-attention', paging in
#     'thread list-messages', the subagent check in 'thread create', the
#     question 'thread send' asks before it cancels pending approvals, and
#     'thread wait', which 'thread create' and 'send' run unless --no-wait.
# Classes without @register_command keep the generated command's name, help,
# examples and preview flag, which scripts/generate_sre_extension.py sets.
# commands.py registers the commands defined here like those in custom.py.
# --------------------------------------------------------------------------------------------

# pylint: disable=protected-access,too-few-public-methods

import json
import time
from urllib.parse import urlparse

from azure.cli.core.aaz import AAZBoolArg, AAZIntArg, AAZIntArgFormat, AAZStrArg, has_value, register_command
from azure.cli.core.aaz.exceptions import AAZUnknownFieldError
from azure.cli.core.azclierror import (
    AzCLIError, AzureInternalError, AzureResponseError, BadRequestError, CLIError, ForbiddenError,
    InvalidArgumentValueError, ResourceNotFoundError, UnauthorizedError)
from azure.cli.core.util import user_confirmation
from azure.core.exceptions import HttpResponseError
from azure.core.pipeline.policies import RetryPolicy, SansIOHTTPPolicy
from knack.log import get_logger

from .aaz.latest._clients import AAZMicrosoftAppDataPlaneClient
from .aaz.latest.sre.thread import Create as _GeneratedThreadCreate
from .aaz.latest.sre.thread import List as _GeneratedThreadList
from .aaz.latest.sre.thread import ListMessages as _GeneratedThreadListMessages
from .aaz.latest.sre.thread import ListNeedsAttention as _GeneratedThreadListNeedsAttention
from .aaz.latest.sre.thread import Send as _GeneratedThreadSend
from .aaz.latest.sre.thread import Show as _GeneratedThreadShow
from .aaz.latest.sre.thread import ShowSubagent as _GeneratedThreadShowSubagent
from .custom import (
    DataPlaneRouteUnavailableError, _arg_value, _is_azuresre_https_url, _missing_agent_endpoint_error,
    _validate_agent_url)

logger = get_logger(__name__)

# AAZ has no public way to take an option's value as typed, so _TextArg overrides decode_str in a private AAZ class.
# If a later Azure CLI moves or renames either, _TextArg falls back to AAZ's usual parsing, rather than a failed
# import here breaking every 'az sre' command.
try:
    from azure.cli.core.aaz._arg_action import AAZSimpleTypeArgAction  # pylint: disable=ungrouped-imports
    AAZSimpleTypeArgAction.decode_str  # pylint: disable=pointless-statement
except (ImportError, AttributeError) as err:
    AAZSimpleTypeArgAction = None
    logger.debug("Options that take free text use AAZ's usual parsing: %s", err)

DATA_PLANE_CLIENT = "AAZMicrosoftAppDataPlaneClient_sre"

# The built-in roles that passed each route in the live checks. They aren't
# nested, so each tuple names every role that works. 'az sre access grant
# --role' takes the second value. A 403 names these roles, and
# scripts/generate_sre_extension.py reads them for the commands' help.
READ_ROLES = (("Reader", "reader"), ("Standard User", "user"), ("Author", "author"), ("Administrator", "admin"))
WRITE_ROLES = (("Standard User", "user"), ("Administrator", "admin"))

WAIT_TIMEOUT_SECONDS = 3600
WAIT_INTERVAL_SECONDS = 1
# How long 'thread wait' waits for the agent to start on the last message before it gives up.
NOT_STARTED_SECONDS = 60
# There's no largest page, so this only bounds how much each request returns.
MESSAGES_PAGE_SIZE = 100
THREAD_FILTER_FIELDS = (
    "source, title, id, incidentId, incidentStatus, threadOrigin, agentMode, favorite and modelTier")
# 'thread list --orderby': the default, which scripts/generate_sre_extension.py sets, and the fields seen to work.
DEFAULT_THREAD_ORDER = "modifiedTimestamp desc"
THREAD_ORDER_FIELDS = "modifiedTimestamp, createdTimestamp and title"
# Message fields that hold an agent command waiting for approval.
_EXECUTION_FIELDS = ("azCliExecution", "kubectlExecution", "psqlExecution")


def _optional_arg(args, name):
    """The value of an argument that only some commands define, or None."""
    try:
        return _arg_value(getattr(args, name))
    except AAZUnknownFieldError:
        return None


class _TextArg(AAZStrArg):
    """A string option whose value is used as typed.

    AAZ reads a string option's value as shorthand syntax: a value that starts with a single quote is a quoted
    string, so the quotes are dropped, or the command fails when text follows the closing quote; 'null' is
    refused; and '??' shows help without running the command. Chat text and OData filters can look like any of
    these.
    """

    def _build_cmd_action(self):
        if AAZSimpleTypeArgAction is None:
            return super()._build_cmd_action()

        class Action(AAZSimpleTypeArgAction):
            _schema = self

            @classmethod
            def decode_str(cls, value):
                return value

        return Action


def _take_as_typed(arg):
    """Make a generated string option a _TextArg, keeping its generated options, help and checks."""
    arg.__class__ = _TextArg


class _AgentApiRetryPolicy(RetryPolicy):
    """azure-core's retries, except for a 500, and for a POST unless the service asks with Retry-After.

    The agent's API answers bad OData with a 500, so retrying it only adds seconds, and a resent thread create
    or send could start the agent twice.
    """

    def is_retry(self, settings, response):
        if not response.http_response.headers.get("Retry-After") and (
                response.http_response.status_code == 500 or response.http_request.method.upper() == "POST"):
            return False
        return super().is_retry(settings, response)


class _RejectWebPage(SansIOHTTPPolicy):
    """Fail on a successful answer that holds the agent web app's page instead of data, as the agent's API
    gives for a GET on a route it doesn't have."""

    def on_response(self, request, response):
        http_response = response.http_response
        content_type = (http_response.headers.get("Content-Type") or "").lower()
        if 200 <= http_response.status_code < 300 and "html" in content_type:
            http_request = request.http_request
            raise DataPlaneRouteUnavailableError(
                f"The agent doesn't support '{http_request.method} {urlparse(http_request.url).path}' "
                "(it returned a web page, not data).")


def _guard_data_plane_client():
    """Resolve the generated client's endpoint from --agent-url when it's given, explain an agent without an
    endpoint yet, send a token only to an https *.azuresre.ai endpoint, don't follow redirects, retry less, and
    refuse a web page in place of data.

    The generated client always reads the endpoint from the agent's ARM resource and trusts whatever it says.
    azure-core removes the token from a request redirected to another host, but in older releases, such as the
    1.35.1 that Azure CLI 2.81 bundles, a retry of that request gets it back, so redirects aren't followed. aaz-dev
    has no hook for these changes, and register_client refuses a replacement class, so this wraps the generated
    class methods. The endpoint is kept on the command context for follow-up commands.
    """
    client = AAZMicrosoftAppDataPlaneClient
    build_base_url = client._build_base_url.__func__
    fetch_endpoint = client._fetch_endpoint.__func__
    build_configuration = client._build_configuration.__func__
    build_per_call_policies = client._build_per_call_policies.__func__
    if getattr(build_base_url, "_sre_guarded", False):
        return

    def _build_base_url(cls, ctx, **kwargs):
        agent_url = _optional_arg(ctx.args, "agent_url")
        if agent_url:
            endpoint = _validate_agent_url(agent_url)
        else:
            endpoint = build_base_url(cls, ctx, **kwargs)
            if not _is_azuresre_https_url(endpoint):
                raise CLIError(
                    f"Refusing to call agent endpoint {endpoint!r}: "
                    "it is not an https endpoint on *.azuresre.ai."
                )
        ctx.sre_agent_endpoint = endpoint
        return endpoint

    def _fetch_endpoint(cls, ctx, **kwargs):
        fetch_endpoint(cls, ctx, **kwargs)
        if not has_value(ctx.selectors.endpoint.get()):
            raise _missing_agent_endpoint_error(_arg_value(ctx.args.agent_name))

    def _build_configuration(cls, ctx, credential, **kwargs):
        return build_configuration(cls, ctx, credential, **{
            **kwargs, "permit_redirects": False, "retry_policy": _AgentApiRetryPolicy(**kwargs)})

    def _build_per_call_policies(cls, ctx, **kwargs):
        return [*build_per_call_policies(cls, ctx, **kwargs), _RejectWebPage()]

    _build_base_url._sre_guarded = True
    client._build_base_url = classmethod(_build_base_url)
    client._fetch_endpoint = classmethod(_fetch_endpoint)
    client._build_configuration = classmethod(_build_configuration)
    client._build_per_call_policies = classmethod(_build_per_call_policies)


_guard_data_plane_client()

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


def _or(names):
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} or {names[-1]}"


def _role_names(roles):
    return _or([f"SRE Agent {name}" for name, _ in roles])


def _service_message(response):
    """The agent API's own message from any of its five JSON error shapes, or None for an empty body or a page."""
    content_type = (response.headers.get("Content-Type") or "").lower()
    try:
        text = (response.text() or "").strip()
    except Exception:  # pylint: disable=broad-except
        return None
    if not text or "html" in content_type:
        return None
    try:
        body = json.loads(text)
    except ValueError:
        return text[:500]
    if isinstance(body, str):
        return body
    if not isinstance(body, dict):
        return text[:500]
    error = body.get("error")
    if isinstance(error, str):
        return error
    if isinstance(error, dict) and isinstance(error.get("message"), str):
        code = error.get("code")
        return f"{code}: {error['message']}" if isinstance(code, str) and code else error["message"]
    if isinstance(body.get("message"), str):
        return body["message"]
    # RFC 9457 problem details
    parts = [part for part in (body.get("title"), body.get("detail")) if isinstance(part, str) and part]
    errors = body.get("errors")
    if isinstance(errors, dict):
        for field, messages in errors.items():
            for message in messages if isinstance(messages, list) else [messages]:
                parts.append(f"{field}: {message}")
    return " ".join(parts) or text[:500]


def _is_agent_response(response):
    request = getattr(response, "request", None)
    hostname = urlparse(getattr(request, "url", "") or "").hostname or ""
    return hostname.endswith(".azuresre.ai")


class _AgentDataPlaneCommand:
    """What every data-plane command adds to the command it extends: --agent-url and readable errors.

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
        super().pre_operations()

    def _agent_url_given(self):
        """Whether the user named the agent with --agent-url, and so may have no access to its ARM resource."""
        if self._given_agent_url is not None:
            return self._given_agent_url
        return bool(_optional_arg(self.ctx.args, "agent_url"))

    def _hint(self, with_resource, without_resource):
        """The hint that suits how the user named the agent: a command on its ARM resource, or its owner."""
        return without_resource if self._agent_url_given() else with_resource

    def _agent_api_error(self, response):
        status = response.status_code
        message = _service_message(response)
        return self._explain(status, message) or self._general_error(response, status, message)

    def _general_error(self, response, status, message):
        if status == 401:
            return UnauthorizedError(
                "The agent's API didn't accept your sign-in (401). Run 'az login' and try again.")
        if status == 403:
            grant = self.ROLES[0][1]
            return ForbiddenError(
                f"The agent refused the request (403). This command needs one of these roles on the agent: "
                f"{_role_names(self.ROLES)}. Someone who can assign roles on the agent can grant one, for example "
                f"with 'az sre access grant -g <group> --agent-name <agent> --assignee <you> --role {grant}'. "
                "A new role can take a few minutes to apply.")
        if status == 404:
            if message is None:
                return CLIError(
                    "The agent's API answered 404 with no details, which it does while the agent is stopped or "
                    "still starting. " + self._hint(
                        "Check its runningState with 'az sre agent show', start it with 'az sre agent start', or "
                        "try again in a minute.",
                        "Try again in a minute, or ask the agent's owner to start it."))
            return self._not_found(message)
        detail = message or "no details"
        if status in (502, 503, 504):
            return AzureInternalError(
                f"The agent's API isn't answering ({status}: {detail}). If the agent was just started, it can take a "
                "minute or two to answer.")
        if status == 500 and "html" in (response.headers.get("Content-Type") or "").lower():
            return AzureInternalError(self._page_message())
        if status == 400:
            return BadRequestError(f"The agent rejected the request (400): {detail}")
        if status >= 500:
            return AzureInternalError(f"The agent's API failed ({status}): {detail}")
        return AzureResponseError(f"The agent's API answered {status}: {detail}")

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
        return ("The agent's API failed (500) and answered with its web page instead of an error. Try again, and if "
                "it keeps failing, " + self._hint("check the agent with 'az sre agent show'.",
                                                  "ask the agent's owner to check it."))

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
        isn't known, so a page is short only by its full length, which costs at most one more request, and a page
        without a complete message ends the list too."""
        messages = []
        while True:
            size = MESSAGES_PAGE_SIZE if top is None else min(MESSAGES_PAGE_SIZE, top - len(messages))
            page, _ = self._messages_page(size, skip + len(messages))
            complete = [message for message in page if message.get("isComplete") is not False]
            messages.extend(complete)
            if len(page) < size or not complete or (top is not None and len(messages) >= top):
                return messages if top is None else messages[:top]


class ThreadList(_AgentDataPlaneCommand, _GeneratedThreadList):

    # The --filter value as given, before --title-contains joins it.
    _given_filter = None

    @classmethod
    def _build_arguments_schema(cls, *args, **kwargs):
        if cls._args_schema is not None:
            return cls._args_schema
        schema = super()._build_arguments_schema(*args, **kwargs)
        _take_as_typed(schema.filter)
        schema.title_contains = _TextArg(
            options=["--title-contains"],
            help="Only threads whose title contains this text, ignoring case.",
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

    def _execute_operations(self):
        if not _arg_value(self.ctx.args.needs_attention):
            super()._execute_operations()
            return
        self.pre_operations()
        _GeneratedThreadListNeedsAttention.ThreadsListNeedsAttention(ctx=self.ctx)()
        self.post_operations()

    def _page_message(self):
        # The clause --title-contains adds can't be what the agent couldn't run, and neither can the default order.
        order = _arg_value(self.ctx.args.orderby)
        order = None if order == DEFAULT_THREAD_ORDER else order
        if _arg_value(self.ctx.args.needs_attention) or not (self._given_filter or order):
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


def _pending_commands(messages):
    for message in messages:
        for field in _EXECUTION_FIELDS:
            execution = message.get(field)
            if isinstance(execution, dict) and execution.get("status") in ("Pending", "PendingAuthorization"):
                yield execution.get("command") or field


def _pending_questions(messages):
    """The agent's unanswered questions, each with its options."""
    for message in messages:
        question = message.get("userQuestion")
        if isinstance(question, dict) and question.get("status") == "Pending" and question.get("question"):
            options = [option.get("label") for option in question.get("options") or [] if isinstance(option, dict)]
            options = [label for label in options if label]
            yield question["question"] + (f" ({', '.join(options)})" if options else "")


@register_command("sre thread wait", is_preview=True)
class ThreadWait(_AgentDataPlaneCommand, _MessagePages, _GeneratedThreadListMessages):
    __doc__ = f"""Wait until the agent stops working on a thread.

    Checks the thread every --interval seconds until the agent has answered the last message and stopped working on it, then prints the thread's ID, its state and the agent's reply to the last user message. When the agent is waiting for an approval or for your answer to a question, the command says so. The command fails if the service reports that the run failed (state Failed), when --timeout is reached, or when the agent hasn't started on the last message after 60 seconds.
    Needs a running agent and any SRE Agent role on it: {_or([name for name, _ in READ_ROLES])}.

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
            raise CLIError(f"The agent's run on thread '{thread_id}' failed." + (f" It said: {reply}" if reply else ""))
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
    """For the commands that send the agent a message: the message as typed, --no-wait, and otherwise
    'thread wait' after the request. Put it before _AgentDataPlaneCommand in the bases."""

    ROLES = WRITE_ROLES
    _reply = None

    @classmethod
    def _build_arguments_schema(cls, *args, **kwargs):
        if cls._args_schema is not None:
            return cls._args_schema
        schema = super()._build_arguments_schema(*args, **kwargs)
        _take_as_typed(schema.message)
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
            # The service ignores an unknown subagent. Resolve the endpoint now so that both calls share it.
            self.ctx.get_http_client(DATA_PLANE_CLIENT)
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
        self.ctx.get_http_client(DATA_PLANE_CLIENT)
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
