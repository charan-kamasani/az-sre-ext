# --------------------------------------------------------------------------------------------
# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License. See License.txt in the project root for license information.
#
# Overrides for the agent data-plane commands, generated from the provisional
# TypeSpec under specification/app/data-plane (via its Swagger). The generated
# commands under aaz/latest/sre/thread, incident and approval, and the
# data-plane commands in the knowledge, automation scheduled-task and
# connector groups, build every request; this module adds what the Swagger
# can't express:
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
#     'thread list-messages', the subagent check in 'thread create' and 'send',
#     the question 'thread send' asks before it cancels pending approvals,
#     'thread wait', which 'thread create' and 'send' run unless --no-wait,
#     the state check after 'thread cancel', and the 204 'thread rename' gets
#     for a missing thread;
#   - 'incident list', 'show' and 'count' on the thread routes, with
#     --status and --title-contains sent as a filter;
#   - 'approval list', and the question, the signed-in user's object ID and
#     the wait for the command that 'approval approve' and 'reject' need;
#   - 'knowledge search --top' and its JSON matches, the indexer in
#     'knowledge show-status', the scheduled task's ID that 'run' and
#     'list-runs' look up by --name, and the connector definition
#     'connector test' sends and the failed test it reports.
# Classes without @register_command keep the generated command's name, help,
# examples and preview flag, which scripts/generate_sre_extension.py sets.
# commands.py registers the commands defined here like those in custom.py.
# --------------------------------------------------------------------------------------------

# pylint: disable=protected-access,too-few-public-methods

import json
import re
import time
from urllib.parse import urlparse

from azure.cli.core.aaz import (
    AAZBoolArg, AAZHttpOperation, AAZIntArg, AAZIntArgFormat, AAZStrArg, AAZStrArgFormat, AAZUuidArg, register_client,
    register_command)
from azure.cli.core.aaz.exceptions import AAZUnknownFieldError
from azure.cli.core.azclierror import (
    AzCLIError, AzureInternalError, CLIError, InvalidArgumentValueError, NoTTYError, RequiredArgumentMissingError,
    ResourceNotFoundError, UserFault)
from azure.cli.core.util import user_confirmation
from azure.core.exceptions import HttpResponseError, ServiceResponseError
from knack import prompting
from knack.log import get_logger

from . import agent_api
from .aaz.latest._clients import AAZMicrosoftAppDataPlaneClient
from .aaz.latest.sre.approval import Approve as _GeneratedApprovalApprove
from .aaz.latest.sre.approval import ShowCommand as _GeneratedApprovalShowCommand
from .aaz.latest.sre.approval import ShowOboScope as _GeneratedApprovalShowOboScope
from .aaz.latest.sre.automation.scheduled_task import ListIds as _GeneratedScheduledTaskListIds
from .aaz.latest.sre.automation.scheduled_task import ListRuns as _GeneratedScheduledTaskListRuns
from .aaz.latest.sre.automation.scheduled_task import Run as _GeneratedScheduledTaskRun
from .aaz.latest.sre.connector import ShowDefinition as _GeneratedConnectorShowDefinition
from .aaz.latest.sre.connector import ShowStatus as _GeneratedConnectorShowStatus
from .aaz.latest.sre.connector import Test as _GeneratedConnectorTest
from .aaz.latest.sre.incident import Count as _GeneratedIncidentCount
from .aaz.latest.sre.incident import Create as _GeneratedIncidentCreate
from .aaz.latest.sre.incident import ShowByAlertId as _GeneratedIncidentShowByAlertId
from .aaz.latest.sre.knowledge import Search as _GeneratedKnowledgeSearch
from .aaz.latest.sre.knowledge import ShowIndexerStatus as _GeneratedKnowledgeShowIndexerStatus
from .aaz.latest.sre.knowledge import ShowStatus as _GeneratedKnowledgeShowStatus
from .aaz.latest.sre.thread import Cancel as _GeneratedThreadCancel
from .aaz.latest.sre.thread import Create as _GeneratedThreadCreate
from .aaz.latest.sre.thread import Delete as _GeneratedThreadDelete
from .aaz.latest.sre.thread import List as _GeneratedThreadList
from .aaz.latest.sre.thread import ListMessages as _GeneratedThreadListMessages
from .aaz.latest.sre.thread import ListNeedsAttention as _GeneratedThreadListNeedsAttention
from .aaz.latest.sre.thread import Rename as _GeneratedThreadRename
from .aaz.latest.sre.thread import Send as _GeneratedThreadSend
from .aaz.latest.sre.thread import Show as _GeneratedThreadShow
from .aaz.latest.sre.thread import ShowSubagent as _GeneratedThreadShowSubagent
from .custom import (
    _arg_value, _check_connector_name, _decode_jwt_claims, _is_azuresre_https_url, _missing_agent_endpoint_error,
    _validate_agent_url)
from .roles import (
    ADMIN_ROLES, CONNECTOR_READ_ROLES, CONNECTOR_WRITE_ROLES, MEMORY_READ_ROLES, READ_ROLES, SCHEDULED_TASK_ROLES,
    WRITE_ROLES, role_names)

logger = get_logger(__name__)

# The generated client, and the subclass of it that the data-plane operations use instead (_AgentApiClient).
DATA_PLANE_CLIENT = "AAZMicrosoftAppDataPlaneClient_sre"
AGENT_API_CLIENT = "SreAgentApiClient_sre"

WAIT_TIMEOUT_SECONDS = 3600
WAIT_INTERVAL_SECONDS = 1
# How long 'approval approve' waits for the approved command to run. It's also the read timeout of the request that
# approves a command with the caller's permissions, which the service answers only once the command has run.
# scripts/generate_sre_extension.py's help for the command gives the same time in minutes.
APPROVAL_TIMEOUT_SECONDS = 600
# How long 'thread wait' waits for the agent to start on the last message before it gives up.
NOT_STARTED_SECONDS = 60
# How long 'thread cancel' waits for the agent to stop.
CANCEL_SECONDS = 60
# There's no largest page, so this only bounds how much each request returns.
MESSAGES_PAGE_SIZE = 100
# The largest --top and --skip, since the API description declares them as 32-bit integers.
MAX_PAGING_VALUE = 2147483647
# The service returns its own number of search results, so the CLI keeps the first --top.
SEARCH_TOP = 10
# The markers around the prompt a scheduled task's run starts its thread with.
_TASK_PROMPT_MARKERS = ("[SCHEDULED_TASK_EXECUTION]", "[/SCHEDULED_TASK_EXECUTION]")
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
# An agent command's statuses while it waits for a decision.
_WAITING_STATUSES = ("Pending", "PendingAuthorization")
# Incident statuses that also match an incident without a status.
STATUSES_MATCHING_NONE = ("active", "new", "triggered")
_GUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def _optional_arg(args, name):
    """The value of an argument that only some commands define, or None."""
    try:
        return _arg_value(getattr(args, name))
    except AAZUnknownFieldError:
        return None


@register_client(AGENT_API_CLIENT)
class _AgentApiClient(AAZMicrosoftAppDataPlaneClient):
    """The generated data-plane client, except that --agent-url gives the agent's endpoint.

    The generated client always reads the endpoint from the agent's ARM resource, and AAZ has no public way for a
    command to give a client its endpoint, so this subclass is registered under its own name and _AgentApiOperation
    points the generated operations at it. It's the one part that needs a hook from AAZ; the endpoint check and the
    other rules are in _AgentDataPlaneCommand.pre_operations and _AgentApiOperation."""

    @classmethod
    def _build_base_url(cls, ctx, **kwargs):
        agent_url = _optional_arg(ctx.args, "agent_url")
        if agent_url:
            return _validate_agent_url(agent_url)
        return super()._build_base_url(ctx, **kwargs)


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


def _odata_string(text):
    """text inside an OData string literal, which escapes a single quote by doubling it."""
    return text.replace("'", "''")


def _title_clause(text):
    return f"contains(tolower(title),'{_odata_string(text.lower())}')"


def _incident_filter(status=None, title=None):
    """The filter for incident threads, with this incident status, ignoring case, and a title containing this
    text."""
    clauses = ["source eq 'Incident'"]
    if status:
        status = status.lower()
        clause = f"tolower(incidentStatus) eq '{_odata_string(status)}'"
        clauses.append(f"({clause} or incidentStatus eq '')" if status in STATUSES_MATCHING_NONE else clause)
    if title:
        clauses.append(_title_clause(title))
    return " and ".join(clauses)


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
        # Run the generated operations, including those a subclass names as class attributes, through _AgentApiOperation.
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
        try:
            client = self.ctx.get_http_client(AGENT_API_CLIENT)
        except UserFault as ex:
            # The generated client raises a plain UserFault when the agent's ARM resource has no agentEndpoint.
            if type(ex) is not UserFault:  # pylint: disable=unidiomatic-typecheck
                raise
            raise _missing_agent_endpoint_error(_arg_value(self.ctx.args.agent_name)) from None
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
        lookup. A 403 there names this command's roles."""
        command = command_cls(cli_ctx=self.cli_ctx)
        command._given_agent_url = self._agent_url_given()
        command.ROLES = self.ROLES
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


class _PagedList:
    """A list paged with --top and --skip. The API returns no nextLink or total, so the request asks for one item more
    than --top; when that one comes back, it's left out, and a warning gives the --skip value that lists the next
    ones. Put it before _AgentDataPlaneCommand in the bases."""

    # What the list holds, as the warning names it, such as "threads".
    ITEMS = None
    # The --top value as given, when the request asks for one more item to find out whether there are more.
    _given_top = None

    def _paged(self):
        """Whether this run lists a page with --top and --skip."""
        return True

    def pre_operations(self):
        super().pre_operations()
        self._given_top = None
        top = _arg_value(self.ctx.args.top)
        if top and self._paged():
            self._given_top = top
            self.ctx.args.top = min(top + 1, MAX_PAGING_VALUE)

    def _output(self, *args, **kwargs):
        items = super()._output(*args, **kwargs)
        if self._given_top is None or not isinstance(items, list) or len(items) <= self._given_top:
            return items
        logger.warning(
            "There are more %s than the %s listed. Run the same command with --skip %s to list the next ones, or with "
            "a larger --top.", self.ITEMS, self._given_top, (_arg_value(self.ctx.args.skip) or 0) + self._given_top)
        return items[:self._given_top]


class ThreadList(_PagedList, _AgentDataPlaneCommand, _GeneratedThreadList):

    ITEMS = "threads"
    # 'thread list --needs-attention' runs this operation of another generated command instead.
    ThreadsListNeedsAttention = _GeneratedThreadListNeedsAttention.ThreadsListNeedsAttention
    # The --filter value as given, before --title-contains joins it.
    _given_filter = None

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
            clause = _title_clause(title)
            self.ctx.args.filter = f"({self._given_filter}) and {clause}" if self._given_filter else clause

    def _paged(self):
        # What's waiting on you is listed whole.
        return not _arg_value(self.ctx.args.needs_attention)

    def _execute_operations(self):
        if not _arg_value(self.ctx.args.needs_attention):
            super()._execute_operations()
            return
        self.pre_operations()
        self.ThreadsListNeedsAttention(ctx=self.ctx)()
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


def _is_task_prompt(message):
    """Whether the message is the prompt a scheduled task's run starts its thread with.

    The service writes it as the agent's message, with the same author and messageType as the agent's own, so only
    the markers around the task's settings and prompt tell it apart."""
    text = message.get("text")
    text = text.strip() if isinstance(text, str) else ""
    return text.startswith(_TASK_PROMPT_MARKERS[0]) and text.endswith(_TASK_PROMPT_MARKERS[1])


def _is_prompt(message):
    """Whether the agent answers the message: a user's message, or a scheduled task's prompt."""
    return _is_user(message) or _is_task_prompt(message)


def _is_reasoning(message):
    """Whether the message is one of the agent's reasoning summaries, which the service marks with messageType
    Reasoning."""
    return str(message.get("messageType") or "").lower() == "reasoning"


def _reply(messages):
    """The text of the agent's messages since the last message it answers, and those messages.

    The agent answers a user's message, or a scheduled task's prompt. The service answers a sent message with an
    empty ID, so the reply starts after the last such message. The text leaves out the agent's reasoning summaries,
    but the messages returned keep them, so the checks for pending commands and questions read every message the
    agent wrote."""
    start = 0
    for index, message in enumerate(messages):
        if _is_prompt(message):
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


def _pending_executions(messages):
    """(message field, agent command) for each agent command in the messages that waits for a decision."""
    for message in messages:
        for field in _EXECUTION_FIELDS:
            execution = message.get(field)
            if isinstance(execution, dict) and execution.get("status") in _WAITING_STATUSES:
                yield field, execution


def _pending_commands(messages):
    """The text of each agent command in the messages that waits for a decision, as a question or a warning shows
    it."""
    for field, execution in _pending_executions(messages):
        yield _shown(execution.get("command") or field)


def _running(messages):
    """Whether an agent command in the messages is running, as an approved one does until it has run."""
    return any(isinstance(message.get(field), dict) and message[field].get("status") == "Running"
               for message in messages for field in _EXECUTION_FIELDS)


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

    Checks the thread every --interval seconds until the agent has answered the last message and stopped working on it, then prints the thread's ID, its state and the agent's reply to the last user message, or, in a thread a scheduled task's run started, to the task's prompt. When the agent is waiting for an approval or for your answer to a question, the command says so. The command fails if the service reports that the run failed (state Failed), when --timeout is reached, or when the agent hasn't started on the last message after 60 seconds.
    Needs a running agent and any SRE Agent role on it: {role_names(READ_ROLES)}.

    :example: Wait up to 10 minutes for the agent's reply
        az sre thread wait -g myrg --agent-name myagent --thread-id <thread-id> --timeout 600
    """

    _result = None
    # Where the thread's last user message or scheduled task's prompt is, so later checks read the thread from there on.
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
        """Whether a complete message follows the thread's last user message or scheduled task's prompt.

        This assumes that the service lists a sent message by the time the request that sends it returns. The
        live runs are consistent with that, but it isn't confirmed: until the new message is listed, the reply to
        the message before it would count as the answer."""
        messages = self._list_messages(skip=self._from)
        prompts = [index for index, message in enumerate(messages) if _is_prompt(message)]
        if not prompts:
            return bool(messages)
        self._from += prompts[-1]
        return prompts[-1] < len(messages) - 1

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
                "The agent is waiting for an approval on thread '%s'%s. 'az sre approval list' lists the commands "
                "waiting for approval, and 'az sre approval approve' or 'reject' decides one.",
                thread_id, f" before it runs: {pending}" if pending else "")
        if state == "Waiting":
            questions = "; ".join(dict.fromkeys(_pending_questions(replies)))
            logger.warning(
                "The agent is waiting for your answer on thread '%s'%s. Answer with 'az sre thread send --thread-id "
                "%s --message <answer>' with the same agent options.",
                thread_id, f": {questions}" if questions else "", thread_id)
        return {"threadId": thread_id, "state": state, "reply": reply}


class _WaitsForReply:
    """For the commands that send the agent a message: the --subagent check, --no-wait, and otherwise 'thread wait'
    after the request. Put it before _AgentDataPlaneCommand in the bases."""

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

    def _check_subagent(self):
        """The service ignores an unknown subagent, so check that --subagent exists before sending. The check reuses
        the endpoint pre_operations found."""
        subagent = _arg_value(self.ctx.args.subagent)
        if subagent:
            self._call(_ThreadShowSubagent, subagent_name=subagent)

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
    """Not registered: 'thread create --subagent' and 'thread send --subagent' run it."""

    def _not_found(self, message):
        name = _arg_value(self.ctx.args.subagent_name)
        return InvalidArgumentValueError(
            f"Subagent '{name}' doesn't exist on the agent. " + self._hint(
                "List its subagents with 'az sre subagent list', or leave out --subagent to use the main agent.",
                "Check the name with the agent's owner, or leave out --subagent to use the main agent."))


class _ThreadState(_AgentDataPlaneCommand, _MessagePages, _GeneratedThreadListMessages):
    """Not registered: 'thread send' runs it to see whether the thread waits for an approval."""

    AZ_NAME = None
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
        self._check_subagent()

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
        self._check_subagent()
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


class ThreadCancel(_AgentDataPlaneCommand, _GeneratedThreadCancel):

    ROLES = WRITE_ROLES
    _result = None

    def post_operations(self):
        super().post_operations()
        self._result = self._wait_until_stopped(_arg_value(self.ctx.args.thread_id))

    def _wait_until_stopped(self, thread_id):
        """The service accepts a cancel without saying whether the run stopped, so check the thread until the agent
        isn't working on it."""
        start = time.monotonic()
        while True:
            state = self._call(_ThreadState, thread_id=thread_id)["state"]
            if state != "Processing":
                return {"threadId": thread_id, "state": state}
            elapsed = time.monotonic() - start
            if elapsed >= CANCEL_SECONDS:
                raise CLIError(
                    f"The agent was still working on thread '{thread_id}' {CANCEL_SECONDS} seconds after the service "
                    f"accepted the cancel request. Run 'az sre thread cancel --thread-id {thread_id}' with the same "
                    "agent options to try again.")
            time.sleep(min(WAIT_INTERVAL_SECONDS, CANCEL_SECONDS - elapsed))

    def _output(self, *args, **kwargs):
        return self._result


class ThreadRename(_AgentDataPlaneCommand, _GeneratedThreadRename):

    ROLES = WRITE_ROLES

    def post_operations(self):
        super().post_operations()
        # The service answers a rename of a thread that doesn't exist with 204 and no thread, and changes nothing.
        if _optional_arg(self.ctx.vars, "instance") is None:
            raise self._not_found(None)


class ThreadDelete(_AgentDataPlaneCommand, _GeneratedThreadDelete):

    ROLES = ADMIN_ROLES


class _IncidentFilters:
    """--status and --title-contains, sent as the filter on incident threads in place of --filter. Put it before
    _AgentDataPlaneCommand in the bases."""

    @classmethod
    def _build_arguments_schema(cls, *args, **kwargs):
        if cls._args_schema is not None:
            return cls._args_schema
        schema = super()._build_arguments_schema(*args, **kwargs)
        schema.filter._registered = False
        schema.status = AAZStrArg(
            options=["--status"],
            help="Only incidents with this status, such as active or resolved, ignoring case.",
            fmt=AAZStrArgFormat(min_length=1),
        )
        schema.title_contains = AAZStrArg(
            options=["--title-contains"],
            help="Only incidents whose title contains this text, ignoring case. " + SHORTHAND_NOTE,
        )
        return schema

    def pre_operations(self):
        super().pre_operations()
        self.ctx.args.filter = _incident_filter(
            _arg_value(self.ctx.args.status), _arg_value(self.ctx.args.title_contains))


@register_command("sre incident list", is_preview=True)
class IncidentList(_PagedList, _IncidentFilters, _AgentDataPlaneCommand, _GeneratedThreadList):
    __doc__ = f"""List incidents, most recently active first.

    An incident is a thread whose source is Incident, such as one the agent opened for an alert from its incident platform. --status matches the incident's status from that platform, status.incidentStatus.status in the output, ignoring case; active, new and triggered also match an incident without a status.
    Needs a running agent and any SRE Agent role on it: {role_names(READ_ROLES)}.

    :example: List the 10 most recently active incidents
        az sre incident list -g myrg --agent-name myagent --top 10
    :example: List the active incidents whose title mentions checkout
        az sre incident list -g myrg --agent-name myagent --status active --title-contains checkout
    """

    ITEMS = "incidents"

    @classmethod
    def _build_arguments_schema(cls, *args, **kwargs):
        if cls._args_schema is not None:
            return cls._args_schema
        schema = super()._build_arguments_schema(*args, **kwargs)
        # The command sets the order. An unregistered option's default isn't sent.
        schema.orderby._registered = False
        schema.top._help["short-summary"] = (
            "Maximum number of incidents to list. If there are more, a warning gives the --skip value that lists the "
            "next ones.")
        schema.skip._help["short-summary"] = "Number of incidents to skip, for paging."
        return schema

    def pre_operations(self):
        super().pre_operations()
        # Without orderby the service lists the oldest threads first.
        self.ctx.args.orderby = DEFAULT_THREAD_ORDER


class IncidentCount(_IncidentFilters, _AgentDataPlaneCommand, _GeneratedIncidentCount):
    pass


class IncidentCreate(_AgentDataPlaneCommand, _GeneratedIncidentCreate):

    ROLES = WRITE_ROLES


class _IncidentShowByAlertId(_AgentDataPlaneCommand, _GeneratedIncidentShowByAlertId):
    """Not registered: 'incident show' runs it when no thread has the incident ID it was given, a GUID."""

    def _not_found(self, message):
        alert_id = _arg_value(self.ctx.args.alert_id)
        return ResourceNotFoundError(
            f"Incident '{alert_id}' wasn't found on the agent, as an incident ID or as an Azure Monitor alert ID.")


@register_command("sre incident show", is_preview=True)
class IncidentShow(_AgentDataPlaneCommand, _GeneratedThreadList):
    __doc__ = f"""Show an incident's thread.

    Finds the incident's thread by the incident's ID on its incident platform, which 'az sre incident list' shows as status.incidentStatus.incidentId. When the agent has several threads for the incident, the command shows the most recently active one and names the others. When none has the ID and it's a GUID, the command also looks for the thread of an Azure Monitor alert with that ID.
    Needs a running agent and any SRE Agent role on it: {role_names(READ_ROLES)}.

    :example: Show the thread for an incident
        az sre incident show -g myrg --agent-name myagent --incident-id <incident-id>
    """

    _thread = None

    @classmethod
    def _build_arguments_schema(cls, *args, **kwargs):
        if cls._args_schema is not None:
            return cls._args_schema
        schema = super()._build_arguments_schema(*args, **kwargs)
        # The command sets the filter and the order, and reads every thread of the incident.
        for arg in (schema.filter, schema.orderby, schema.top, schema.skip):
            arg._registered = False
        schema.incident_id = AAZStrArg(
            options=["--incident-id"],
            help="The incident's ID on its incident platform.",
            required=True,
            fmt=AAZStrArgFormat(min_length=1),
        )
        return schema

    def _execute_operations(self):
        self.pre_operations()
        incident_id = _arg_value(self.ctx.args.incident_id)
        self.ctx.args.filter = f"source eq 'Incident' and incidentId eq '{_odata_string(incident_id)}'"
        # The most recently active thread comes first.
        self.ctx.args.orderby = DEFAULT_THREAD_ORDER
        self.ThreadsList(ctx=self.ctx)()
        threads = self.ctx.vars.instance.value.to_serialized_data() or []
        if not threads and _GUID.fullmatch(incident_id):
            threads = [self._call(_IncidentShowByAlertId, alert_id=incident_id)]
        if not threads:
            raise ResourceNotFoundError(f"Incident '{incident_id}' wasn't found on the agent.")
        if len(threads) > 1:
            logger.warning(
                "The agent has %d threads for incident '%s', and this is the most recently active one. 'az sre thread "
                "show --thread-id <thread-id>' shows the others: %s.", len(threads), incident_id,
                ", ".join(str(thread.get("id")) for thread in threads[1:]))
        self._thread = threads[0]
        self.post_operations()

    def _output(self, *args, **kwargs):
        return self._thread


def _flags(text):
    """The flags in a value such as "Approval, CliExecution"."""
    return {flag.strip() for flag in str(text or "").split(",") if flag.strip()}


def _approval_item(thread_id, field, execution):
    """An agent command waiting for a decision, as 'approval list' prints it."""
    fields = ("id", "status", "command", "description", "requiredScopes", "createdTimestamp")
    return {"threadId": thread_id, **{name: execution.get(name) for name in fields}, "executionType": field}


class _ThreadApprovals(_AgentDataPlaneCommand, _MessagePages, _GeneratedThreadListMessages):
    """Not registered: 'approval list' runs it for each thread, for the thread's state and messages."""

    AZ_NAME = None
    _result = None

    def _execute_operations(self):
        self.pre_operations()
        _, state = self._messages_page(0, 0)
        self._result = {"state": state, "messages": self._list_messages()}
        self.post_operations()

    def _output(self, *args, **kwargs):
        return self._result


@register_command("sre approval list", is_preview=True)
class ApprovalList(_AgentDataPlaneCommand, _GeneratedThreadListNeedsAttention):
    __doc__ = f"""List the agent commands waiting for approval.

    In review mode, the agent can wait for approval before it runs an Azure CLI, kubectl or psql command, such as one that changes resources. This lists the commands waiting across the agent, or in one thread with --thread-id. 'az sre approval approve' and 'reject' take a command's threadId and id.
    A command with status PendingAuthorization was approved, but the agent's own identity lacks a permission the command needs; approving it again runs it with yours. A thread waiting for an approval of another kind is named in a warning; approve or reject that one in the SRE Agent portal.
    Needs a running agent and any SRE Agent role on it: {role_names(READ_ROLES)}.

    :example: List the commands waiting for approval
        az sre approval list -g myrg --agent-name myagent
    :example: List the commands waiting in one thread
        az sre approval list -g myrg --agent-name myagent --thread-id <thread-id>
    """

    _approvals = None

    @classmethod
    def _build_arguments_schema(cls, *args, **kwargs):
        if cls._args_schema is not None:
            return cls._args_schema
        schema = super()._build_arguments_schema(*args, **kwargs)
        schema.thread_id = AAZUuidArg(
            options=["-t", "--thread-id"],
            help="Only this thread's commands. The thread's ID, a GUID.",
        )
        return schema

    def _execute_operations(self):
        self.pre_operations()
        thread_id = _arg_value(self.ctx.args.thread_id)
        if thread_id:
            threads = [thread_id]
        else:
            # One item per thread that waits for someone; keep those that wait for an approval.
            self.ThreadsListNeedsAttention(ctx=self.ctx)()
            items = self.ctx.vars.instance.value.to_serialized_data() or []
            threads = list(dict.fromkeys(
                item["threadId"] for item in items
                if item.get("threadId") and (item.get("executionId") or "Approval" in _flags(item.get("pendingOn")))))
        self._approvals = []
        for thread in threads:
            found = self._call(_ThreadApprovals, thread_id=thread)
            approvals = [_approval_item(thread, field, execution)
                         for field, execution in _pending_executions(found["messages"])]
            self._approvals.extend(approvals)
            if found["state"] == "PendingApproval" and not approvals and not _running(found["messages"]):
                logger.warning(
                    "Thread '%s' is waiting for an approval that isn't an agent command. Approve or reject it in the "
                    "SRE Agent portal.", thread)
        self.post_operations()

    def _output(self, *args, **kwargs):
        return self._approvals


class _ApprovalShowOboScope(_AgentDataPlaneCommand, _GeneratedApprovalShowOboScope):
    """Not registered: 'approval approve' runs it for a command waiting for authorization."""


class _DecidesOnCommand:
    """What 'approval approve' and 'reject' share: they find the agent command in its thread's messages, send the
    decision with the signed-in account's object ID, and print the command's status. Put it before
    _AgentDataPlaneCommand in the bases."""

    ROLES = ADMIN_ROLES
    # The decision's action, and what the command says it did.
    ACTION = None
    DONE = None
    # Reads the agent command's status, an operation of another generated command.
    ExecutionsGetStatus = _GeneratedApprovalShowCommand.ExecutionsGetStatus
    _result = None

    @classmethod
    def _build_arguments_schema(cls, *args, **kwargs):
        if cls._args_schema is not None:
            return cls._args_schema
        schema = super()._build_arguments_schema(*args, **kwargs)
        # The command fills these in.
        for arg in (schema.execution_type, schema.action, schema.user, schema.x_sreagent_obo_scope):
            arg._registered = False
            arg._required = False
        return schema

    def pre_operations(self):
        super().pre_operations()
        thread_id = _arg_value(self.ctx.args.thread_id)
        approval_id = _arg_value(self.ctx.args.approval_id)
        field, execution = self._find(thread_id, approval_id)
        status = execution.get("status")
        if status not in _WAITING_STATUSES:
            raise InvalidArgumentValueError(
                f"Agent command '{approval_id}' in thread '{thread_id}' isn't waiting for approval: its status is "
                f"{status}.")
        self._prepare(thread_id, execution)
        self.ctx.args.execution_type = field
        self.ctx.args.action = self.ACTION
        self.ctx.args.user = self._object_id()

    def _find(self, thread_id, approval_id):
        """The message field that holds the agent command, and the command, from the thread's messages."""
        messages = self._call(ThreadListMessages, thread_id=thread_id)
        for message in reversed(messages):
            for field in _EXECUTION_FIELDS:
                execution = message.get(field)
                if isinstance(execution, dict) and str(execution.get("id")).lower() == approval_id.lower():
                    return field, execution
        raise ResourceNotFoundError(
            f"Thread '{thread_id}' has no agent command '{approval_id}'. 'az sre approval list' lists the commands "
            "waiting for approval.")

    def _prepare(self, thread_id, execution):
        """What to do before the decision is sent."""

    def _object_id(self):
        """The signed-in account's object ID, read from the token the agent's API gets."""
        credential = self.ctx.get_login_credential()
        token = credential.get_token(*AAZMicrosoftAppDataPlaneClient._AAD_CREDENTIAL_SCOPES).token
        try:
            object_id = _decode_jwt_claims(token).get("oid")
        except ValueError:
            object_id = None
        if not isinstance(object_id, str) or not object_id:
            raise CLIError("Couldn't read your object ID from your Azure sign-in, and the decision must name it. Run "
                           "'az login' and try again.")
        return object_id

    def _see_status(self):
        return (f"'az sre thread list-messages --thread-id {_arg_value(self.ctx.args.thread_id)}' with the same "
                "agent options shows the command's status.")

    def _execute_operations(self):
        self.pre_operations()
        approval_id = _arg_value(self.ctx.args.approval_id)
        try:
            # A command approved with the caller's permissions has run by the time the service answers.
            self.ExecutionsAct(ctx=self.ctx)(read_timeout=APPROVAL_TIMEOUT_SECONDS)
        except KeyboardInterrupt:
            logger.warning("The decision on agent command '%s' was sent, so it may have taken effect. %s",
                           approval_id, self._see_status())
            raise
        except ServiceResponseError as ex:
            raise CLIError(
                f"The agent didn't answer the decision on agent command '{approval_id}' ({ex}). It may have taken "
                f"effect: {self._see_status()}") from ex
        except HttpResponseError as ex:
            status = getattr(ex.response, "status_code", None)
            if status not in agent_api.GATEWAY_STATUSES:
                raise
            # The gateway in front of the agent gave up, which can happen after the agent got the decision, as
            # agent_api.send says of a delete.
            _, message, _ = agent_api.read_error(ex.response)
            raise CLIError(
                f"The agent didn't answer the decision on agent command '{approval_id}' ({status}: "
                f"{message or 'no details'}). It may have taken effect: {self._see_status()}") from ex
        self.post_operations()

    def post_operations(self):
        super().post_operations()
        done = (f"{self.DONE} agent command '{_arg_value(self.ctx.args.approval_id)}' in thread "
                f"'{_arg_value(self.ctx.args.thread_id)}'")
        try:
            self._result = self._outcome()
        except KeyboardInterrupt:
            logger.warning("%s. %s", done, self._see_status())
            raise
        except Exception as ex:  # pylint: disable=broad-except
            raise (type(ex) if isinstance(ex, AzCLIError) else CLIError)(
                f"{done}, but checking on the command failed: {ex} {self._see_status()}") from ex
        self._report(done)

    def _command_status(self):
        try:
            self.ExecutionsGetStatus(ctx=self.ctx)()
        except HttpResponseError as ex:
            raise self._agent_api_error(ex.response) from ex
        return self.ctx.vars.instance.to_serialized_data() or {}

    def _outcome(self):
        """The command's status after the decision."""
        return self._command_status()

    def _report(self, done):
        """What to say about the command's status, which the command prints. done says what the decision was."""

    def _not_found(self, message):  # pylint: disable=unused-argument
        return ResourceNotFoundError(
            f"Agent command '{_arg_value(self.ctx.args.approval_id)}' wasn't found in thread "
            f"'{_arg_value(self.ctx.args.thread_id)}'.")

    def _output(self, *args, **kwargs):  # pylint: disable=unused-argument
        return self._result


class ApprovalApprove(_DecidesOnCommand, _AgentDataPlaneCommand, _GeneratedApprovalApprove):

    ACTION = "run"
    DONE = "Approved"

    @classmethod
    def _build_arguments_schema(cls, *args, **kwargs):
        if cls._args_schema is not None:
            return cls._args_schema
        schema = super()._build_arguments_schema(*args, **kwargs)
        schema.yes = AAZBoolArg(
            options=["--yes", "-y"],
            help="Approve without asking first. A command waiting for authorization also needs --use-my-permissions.",
        )
        schema.use_my_permissions = AAZBoolArg(
            options=["--use-my-permissions"],
            help="With --yes, approve a command waiting for authorization, which runs with your own permissions.",
        )
        return schema

    def _prepare(self, thread_id, execution):
        """Ask first unless --yes. A command waiting for authorization runs with the caller's own permissions, so
        find the scope it runs with, and skip the question only with --use-my-permissions too."""
        text = str(execution.get("command") or "(the agent gave no command text)")
        command = _shown(text)
        note = "" if command == text else " The command contains invisible or control characters, shown as escapes."
        yes = _arg_value(self.ctx.args.yes)
        if execution.get("status") != "PendingAuthorization":
            if not yes:
                user_confirmation(
                    f"The agent is waiting for approval to run this command in thread '{thread_id}': {command}."
                    f"{note} Approving runs it with the agent's own identity. Approve it?")
            return
        scope = (self._call(_ApprovalShowOboScope) or {}).get("scope") or execution.get("requiredScopes")
        if not scope:
            raise CLIError(
                f"The agent didn't name the permission that agent command '{execution.get('id')}' needs, so the "
                "CLI can't approve it with yours. Approve it in the SRE Agent portal.")
        self.ctx.args.x_sreagent_obo_scope = scope
        if yes and _arg_value(self.ctx.args.use_my_permissions):
            return
        why = (f"Agent command '{execution.get('id')}' in thread '{thread_id}' would run with your own Azure "
               f"permissions, for {_shown(scope)}, because the agent's own identity can't run it.")
        if yes:
            raise RequiredArgumentMissingError(
                f"{why} --yes alone doesn't approve that: add --use-my-permissions, or leave out --yes to be asked "
                "first.")
        question = (f"The agent's own identity can't run this command in thread '{thread_id}': {command}.{note} "
                    f"Approving runs it once with your own Azure permissions, for {_shown(scope)}. Approve it?")
        try:
            approved = prompting.prompt_y_n(question)
        except prompting.NoTTYException as ex:
            raise NoTTYError(f"Unable to prompt for confirmation as no tty available. {why} To approve it without "
                             "the question, use --yes with --use-my-permissions.") from ex
        if not approved:
            raise CLIError("Operation cancelled.")

    def _outcome(self):
        """Wait until the approved command has run, or waits for something else."""
        deadline = time.monotonic() + APPROVAL_TIMEOUT_SECONDS
        progress = self.cli_ctx.get_progress_controller()
        progress.begin()
        try:
            while True:
                progress.add(message="Waiting for the command to run")
                execution = self._command_status()
                if execution.get("status") not in ("Pending", "Running"):
                    break
                if time.monotonic() >= deadline:
                    raise CLIError(f"The command was still running after {APPROVAL_TIMEOUT_SECONDS} seconds.")
                time.sleep(WAIT_INTERVAL_SECONDS)
        finally:
            progress.end()
        return execution

    def _report(self, done):
        """Say how to go on when the command waits for authorization again, as 'thread wait' does when a thread
        waits on the user, and fail when it ended without completing, such as Failed or Cancelled."""
        execution = self._result
        status = execution.get("status")
        if status == "PendingAuthorization":
            logger.warning(
                "The command is waiting for approval again, because the agent's identity lacks a permission it needs: "
                "%s. Approving it again runs it with your own permissions: 'az sre approval approve --thread-id %s "
                "--approval-id %s' with the same agent options.",
                _shown(execution.get("requiredScopes") or "not named"), _arg_value(self.ctx.args.thread_id),
                _arg_value(self.ctx.args.approval_id))
        elif status != "Completed":
            error = _shown_lines(str(execution.get("error") or "").strip())
            reason = f": {error}" if error else ""
            raise CLIError(f"{done}, but the command ended with status {status}{reason}"
                           f"{'' if reason.endswith('.') else '.'} {self._see_status()}")


@register_command("sre approval reject", is_preview=True)
class ApprovalReject(_DecidesOnCommand, _AgentDataPlaneCommand, _GeneratedApprovalApprove):
    __doc__ = f"""Reject an agent command.

    The agent doesn't run the command, and goes on with the thread without it. Rejecting doesn't ask first. It prints the agent command's status.
    Needs a running agent and the SRE Agent {role_names(ADMIN_ROLES)} role on it.

    :example: Reject a command the agent is waiting to run
        az sre approval reject -g myrg --agent-name myagent --thread-id <thread-id> --approval-id <approval-id>
    """

    ACTION = "cancel"
    DONE = "Rejected"


def _search_match(match):
    """A search match as the JSON object it holds, as a small text file's does, or else as its text."""
    try:
        value = json.loads(match)
    except (TypeError, ValueError):
        return match
    return value if isinstance(value, dict) else match


class KnowledgeSearch(_AgentDataPlaneCommand, _GeneratedKnowledgeSearch):

    ROLES = MEMORY_READ_ROLES

    @classmethod
    def _build_arguments_schema(cls, *args, **kwargs):
        if cls._args_schema is not None:
            return cls._args_schema
        schema = super()._build_arguments_schema(*args, **kwargs)
        schema.top = AAZIntArg(
            options=["--top"],
            help="Maximum number of matches to print.",
            default=SEARCH_TOP,
            fmt=AAZIntArgFormat(minimum=1),
        )
        return schema

    def _output(self, *args, **kwargs):
        matches = (super()._output(*args, **kwargs) or {}).get("results") or []
        return [_search_match(match) for match in matches[:_arg_value(self.ctx.args.top)]]


class _KnowledgeShowIndexerStatus(_AgentDataPlaneCommand, _GeneratedKnowledgeShowIndexerStatus):
    """Not registered: 'knowledge show-status' runs it."""


class KnowledgeShowStatus(_AgentDataPlaneCommand, _GeneratedKnowledgeShowStatus):

    ROLES = MEMORY_READ_ROLES
    _indexer = None

    def post_operations(self):
        super().post_operations()
        self._indexer = self._call(_KnowledgeShowIndexerStatus)

    def _output(self, *args, **kwargs):
        return {**(super()._output(*args, **kwargs) or {}), "indexer": self._indexer}


class _ScheduledTaskListIds(_AgentDataPlaneCommand, _GeneratedScheduledTaskListIds):
    """Not registered: the commands that take a scheduled task's --name run it to find the task's ID."""


class _ScheduledTaskByName:
    """For the commands that take a scheduled task's --name, as the other scheduled-task commands do. The agent's API
    takes the task's ID instead, so this finds it. Put it before _AgentDataPlaneCommand in the bases."""

    ROLES = SCHEDULED_TASK_ROLES

    @classmethod
    def _build_arguments_schema(cls, *args, **kwargs):
        if cls._args_schema is not None:
            return cls._args_schema
        schema = super()._build_arguments_schema(*args, **kwargs)
        schema.task_id._registered = False
        schema.task_id._required = False
        schema.name = AAZStrArg(options=["--name", "-n"], help="The task's name.", required=True)
        return schema

    def pre_operations(self):
        super().pre_operations()
        name = _arg_value(self.ctx.args.name)
        tasks = [task for task in self._call(_ScheduledTaskListIds) or [] if isinstance(task, dict)]
        # Azure Resource Manager, which the other scheduled-task commands use, ignores the case of names.
        matches = [task for task in tasks if str(task.get("name") or "").lower() == name.lower()]
        if not matches:
            raise ResourceNotFoundError(
                f"Scheduled task '{name}' wasn't found on the agent. " + self._hint(
                    "List its scheduled tasks with 'az sre automation scheduled-task list'.",
                    "Check the name with the agent's owner."))
        if len(matches) > 1:
            raise CLIError(
                f"The agent has {len(matches)} scheduled tasks named '{name}', so the CLI can't tell which one you "
                "mean.")
        self.ctx.args.task_id = matches[0].get("id")


class ScheduledTaskRun(_ScheduledTaskByName, _AgentDataPlaneCommand, _GeneratedScheduledTaskRun):

    def _output(self, *args, **kwargs):
        # The service wraps the run: {"message": "Task execution initiated successfully", "execution": {...}}.
        result = super()._output(*args, **kwargs) or {}
        return result.get("execution", result)


class ScheduledTaskListRuns(_ScheduledTaskByName, _AgentDataPlaneCommand, _GeneratedScheduledTaskListRuns):
    pass


# A line the connection test's log has at level ERROR or CRITICAL: "<date> <time> <logger> ERROR <message>".
_LOGGED_ERROR = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d[,.]\d+ \S+ (?:ERROR|CRITICAL) (.+)$")
# The last line of a traceback in the log: "<module.ErrorType>: <message>".
_RAISED_ERROR = re.compile(r"^[A-Za-z_][\w.]*(?:Error|Exception): .+$")


def _connection_errors(log):
    """The error lines of a connection test's log, each once, or else its last line. The log can run to dozens of
    lines of progress messages and tracebacks."""
    errors = []
    lines = [line.lstrip(" |+").rstrip() for line in (log or "").splitlines()]
    for line in lines:
        logged = _LOGGED_ERROR.match(line)
        if logged:
            errors.append(logged.group(1))
        elif _RAISED_ERROR.match(line):
            errors.append(line)
    if errors:
        return "; ".join(dict.fromkeys(errors))
    lines = [line for line in lines if line]
    return lines[-1] if lines else "the agent gave no details"


class _ConnectorShowDefinition(_AgentDataPlaneCommand, _GeneratedConnectorShowDefinition):
    """Not registered: 'connector test' runs it."""

    def _not_found(self, message):
        return ResourceNotFoundError(
            f"Connector '{_arg_value(self.ctx.args.connector_name)}' wasn't found on the agent.")


class ConnectorTest(_AgentDataPlaneCommand, _GeneratedConnectorTest):

    ROLES = CONNECTOR_WRITE_ROLES

    class ConnectorsTestConnection(_GeneratedConnectorTest.ConnectorsTestConnection):
        """aaz-dev gives a request body that's an open-ended object no option, and builds the generated one from the
        command's own options, so this sends the connector's definition as the agent returned it."""

        @property
        def content(self):
            return self.ctx.sre_connector_definition

    def pre_operations(self):
        name = _arg_value(self.ctx.args.name)
        _check_connector_name(name)
        super().pre_operations()
        # The service tests the definition it's sent.
        self.ctx.sre_connector_definition = self._call(_ConnectorShowDefinition, connector_name=name)

    def post_operations(self):
        super().post_operations()
        result = self.ctx.vars.instance.to_serialized_data() or {}
        if result.get("success") is False:
            name = _arg_value(self.ctx.args.name)
            # The log can hold text from the connector's own server.
            log = result.get("errorMessage")
            logger.debug("The agent's connection log for connector '%s':\n%s", name, _shown_lines(log or ""))
            raise CLIError(
                f"The agent's test of connector '{name}' failed: {_shown(_connection_errors(log)).rstrip('.')}. Run "
                "the command with --debug to see the agent's whole log.")

    def _not_found(self, message):
        return ResourceNotFoundError(f"Connector '{_arg_value(self.ctx.args.name)}' wasn't found on the agent.")


class ConnectorShowStatus(_AgentDataPlaneCommand, _GeneratedConnectorShowStatus):

    ROLES = CONNECTOR_READ_ROLES

    def pre_operations(self):
        _check_connector_name(_arg_value(self.ctx.args.name))
        super().pre_operations()

    def _not_found(self, message):
        return ResourceNotFoundError(
            f"Connector '{_arg_value(self.ctx.args.name)}' wasn't found on the agent. Knowledge sources have no "
            "status.")
