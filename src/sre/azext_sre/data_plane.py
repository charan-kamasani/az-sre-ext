# --------------------------------------------------------------------------------------------
# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License. See License.txt in the project root for license information.
#
# Overrides for the agent data-plane CLI commands, generated from the
# provisional TypeSpec under specification/app/data-plane (via its Swagger).
# The generated CLI commands under aaz/latest/sre/thread, incident and
# approval, and the data-plane CLI commands in the knowledge, automation
# scheduled-task and connector groups, build every request; this module
# adds what the Swagger can't express:
#   - --agent-url instead of --resource-group and --agent-name, which skips
#     the ARM lookup of the agent's endpoint, and an https *.azuresre.ai check
#     on any endpoint before a token is sent to it;
#   - per-call options that don't follow redirects, and agent_api.py's rules
#     for when a request is sent again, which custom.py's _data_plane_request
#     follows too;
#   - readable errors for the agent API's five JSON error shapes, its HTML
#     pages and an agent without an endpoint yet, including the roles a 403
#     needs (also from agent_api.py);
#   - 'thread list --title-contains', paging in 'thread list-messages', the
#     subagent check in 'thread create' and 'send', the question
#     'thread send' asks before it cancels pending approvals, 'thread wait',
#     which 'thread create' and 'send' run unless --no-wait, and its reply,
#     only the agent's answer, the message 'thread send --no-wait' prints,
#     the state check after 'thread cancel', the 204 'thread rename' gets for
#     a missing thread, and stdin at its end taken as no terminal by the
#     question 'thread delete' asks;
#   - the warning that 'thread list' and 'incident list' give when there are
#     more items than --top;
#   - 'incident list', 'show' and 'count' on the thread routes, with
#     --status and --title-contains sent as a filter, and the lookup of
#     'incident show' by an Azure Monitor alert's ID;
#   - 'approval list'; the question, the scope for a run with the caller's
#     permissions and the wait for the agent command that 'approval approve'
#     needs; and what 'approve' and 'reject' both need: the agent command's
#     execution type, from its thread's messages, the signed-in user's object
#     ID, and a status check, which 'reject' skips when the agent's answer
#     gives the status;
#   - 'knowledge search --top' and its matches as documents, the indexer in
#     'knowledge show-status', the files in the agent's memory, every page
#     of them, that custom.py's 'knowledge list' adds to its knowledge
#     sources, the scheduled task's ID that 'run' and 'list-runs' look up by
#     --name, the connector names 'connector test' and 'show-status' refuse
#     before anything is sent, the connector definition 'connector test'
#     sends and the failed test it reports, and the knowledge source
#     'connector show-status' finds no status for.
# Classes without @register_command keep the generated CLI command's name,
# help, examples and preview flag, which scripts/generate_sre_extension.py
# sets. commands.py registers the CLI commands defined here like those in
# custom.py.
# --------------------------------------------------------------------------------------------

# pylint: disable=protected-access,too-few-public-methods

import json
import re
import time
from urllib.parse import urlparse

from azure.cli.core.aaz import (
    AAZBoolArg, AAZHttpOperation, AAZIntArg, AAZIntArgFormat, AAZStrArg, AAZStrArgFormat, AAZUuidArg, has_value,
    register_client, register_command)
from azure.cli.core.aaz.exceptions import AAZUnknownFieldError
from azure.cli.core.azclierror import (
    AzureInternalError, CLIError, InvalidArgumentValueError, NoTTYError, RequiredArgumentMissingError,
    ResourceNotFoundError)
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
from .aaz.latest.sre.knowledge import ListMemoryFiles as _GeneratedKnowledgeListMemoryFiles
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
    _agent_endpoint_origin, _arg_value, _check_agent_target, _check_connector_name, _is_azuresre_https_url,
    _is_knowledge_type, _token_object_id, _validate_agent_url)
from .data_plane_text import (
    APPROVAL_TIMEOUT_SECONDS, CANCEL_SECONDS, DEFAULT_THREAD_ORDER, NOT_STARTED_SECONDS, REPLY_GRACE_SECONDS,
    TEXT_VALUES_NOTE, THREAD_DELETE_WARNING, THREAD_FILTER_FIELDS)
from .roles import (
    ADMIN_ROLE_HELP, ADMIN_ROLES, CONNECTOR_READ_ROLES, CONNECTOR_WRITE_ROLES, MEMORY_READ_ROLES, READ_ROLE_HELP,
    READ_ROLES, SCHEDULED_TASK_ROLES, WRITE_ROLES)

logger = get_logger(__name__)

# The generated client, and the subclass of it that the data-plane operations use instead (_AgentApiClient).
DATA_PLANE_CLIENT = "AAZMicrosoftAppDataPlaneClient_sre"
AGENT_API_CLIENT = "SreAgentApiClient_sre"

WAIT_TIMEOUT_SECONDS = 3600
WAIT_INTERVAL_SECONDS = 1
# There's no largest page, so this only bounds how much each request returns.
MESSAGES_PAGE_SIZE = 100
# The largest --top and --skip, since the API description declares them as 32-bit integers.
MAX_PAGING_VALUE = 2147483647
# The default of 'knowledge search --top', the most matches it prints. The service returns its own number of search
# results, so the CLI keeps the first --top.
SEARCH_TOP = 10
# How the name of a knowledge source's file in the agent's memory starts; the source's name and an extension follow.
# knowledge_files_by_source lists the files with this prefix.
_KNOWLEDGE_FILE_PREFIX = "knowledge_"
# The markers around a message the service writes as the agent's, for the agent to answer, with which a scheduled
# task's run, an HTTP trigger's call and an incident's alert start their threads.
_TRIGGER_PROMPT_MARKERS = (
    ("[SCHEDULED_TASK_EXECUTION]", "[/SCHEDULED_TASK_EXECUTION]"),
    ("[HTTP_TRIGGER_EXECUTION]", "[/HTTP_TRIGGER_EXECUTION]"),
    ("```incident-alert", "```"),
)
# Fields that mark a message as a step the agent took with a tool, whose text says what it did, such as "Skill: ...",
# "MCP Tool: ...", "Read file: ..." or "Terminal: ...", rather than as the agent's own words.
_TOOL_STEP_FIELDS = (
    "fileWriteResult", "grepSearchResult", "hookExecution", "liveReportCard", "mcpToolExecution", "memorySearchResult",
    "readFileResult", "remoteAgentToolExecution", "skillReadResult", "taskToolExecutionGroup", "terminalResult",
    "toolSearchToolResult", "webSearchToolResult")
# messageType of the agent's messages that aren't its answer: its reasoning summaries, notes on its way such as
# "Analyzing the metric: ...", and the insights it records about the run.
_NOT_ANSWER_TYPES = ("reasoning", "intermediateupdate", "trajectoryinsight")
# Data in the agent's messages for the portal to show: a chart's, and a scheduled task's the agent created.
_PORTAL_DATA = re.compile(r"```chart-data\b.*?```|\[SCHEDULED_TASK_CREATED\].*?\[/SCHEDULED_TASK_CREATED\]", re.S)
# The ID in the service's answer to a request that sends a message.
_SENT_MESSAGE_ID = "00000000-0000-0000-0000-000000000000"
# 'thread list --orderby': the fields seen to work.
THREAD_ORDER_FIELDS = "modifiedTimestamp, createdTimestamp and title"
# Message fields that hold an agent command waiting for approval.
_EXECUTION_FIELDS = ("azCliExecution", "kubectlExecution", "psqlExecution")
# An agent command's statuses while it waits for a decision.
_WAITING_STATUSES = ("Pending", "PendingAuthorization")
# Incident statuses that also match an incident without a status.
STATUSES_MATCHING_NONE = ("active", "new", "triggered")
_GUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
# An Azure Monitor alert's resource ID, under a subscription or under the resource the alert is about.
_ALERT_RESOURCE_ID = re.compile(
    r"/subscriptions/[^/]+(?:/.+)?/providers/Microsoft\.AlertsManagement/alerts/(" + _GUID.pattern + ")",
    re.IGNORECASE)


def _optional_arg(args, name):
    """The value of an argument that only some CLI commands define, or None."""
    try:
        return _arg_value(getattr(args, name))
    except AAZUnknownFieldError:
        return None


@register_client(AGENT_API_CLIENT)
class _AgentApiClient(AAZMicrosoftAppDataPlaneClient):
    """The generated data-plane client, except that --agent-url gives the agent's endpoint, and that the endpoint is
    checked before any request sends a token to it, whoever builds the client.

    The generated client always reads the endpoint from the agent's ARM resource, and AAZ has no public way for a CLI
    command to give a client its endpoint, so this subclass is registered under its own name and _AgentApiOperation
    points the generated operations at it. It's the one part that needs a hook from AAZ; the other rules are in
    _AgentApiOperation."""

    @classmethod
    def _build_base_url(cls, ctx, **kwargs):
        """The agent's endpoint as an https *.azuresre.ai origin, which ctx.sre_agent_endpoint keeps for _call."""
        agent_url = _optional_arg(ctx.args, "agent_url")
        ctx.sre_agent_endpoint = _validate_agent_url(agent_url) if agent_url else cls._arm_endpoint(ctx, **kwargs)
        return ctx.sre_agent_endpoint

    @classmethod
    def _arm_endpoint(cls, ctx, **kwargs):
        """What the generated _build_base_url returns, checked by custom.py's _agent_endpoint_origin, like every
        agentEndpoint the extension sends a token to: an agent without one yet, as while it's provisioning, gets a
        clear error rather than AAZ's plain 'ResourceNotFoundError', and an endpoint other than https *.azuresre.ai
        is refused."""
        cls._fetch_endpoint(ctx, **kwargs)
        endpoint = ctx.selectors.endpoint.get()
        endpoint = endpoint.to_serialized_data() if has_value(endpoint) else None
        return _agent_endpoint_origin(endpoint, _arg_value(ctx.args.agent_name))


def _reject_web_page(response):
    """azure-core's raw_response_hook: fail on a successful answer that holds the agent web app's page instead of
    data, as the agent's API gives for a GET on a route it doesn't have."""
    http_response, http_request = response.http_response, response.http_request
    if 200 <= http_response.status_code < 300:
        agent_api.refuse_web_page(
            http_response.headers.get("Content-Type"), http_request.method, urlparse(http_request.url).path)


class _AgentApiOperation:
    """What every generated operation on the agent's API gets: the client that takes --agent-url, per-call options,
    and agent_api's rules for sending a request again. The generated CLI commands call their operations without
    options, so _AgentDataPlaneCommand puts this class first in the bases of each one. A CLI command that can do
    without the answer calls its operation with retry=False, so that a 429 or a gateway error fails at once and
    quietly."""

    CLIENT_TYPE = AGENT_API_CLIENT

    def __call__(self, *args, retry=True, **kwargs):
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
        return agent_api.send(lambda: call(*args, **options), self.method, retry)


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
    return _is_azuresre_https_url(getattr(getattr(response, "request", None), "url", None))


class _AgentDataPlaneCommand:
    """What every data-plane CLI command adds to the generated CLI command it extends: --agent-url, the endpoint
    check, the shared rules for the agent's API in its operations, and readable errors.

    In the bases, mixins that change the CLI command, such as _WaitsForReply, go before this class, and the generated
    CLI command goes last. A helper without hooks, such as _MessagePages, can go between this class and the generated
    CLI command. Python takes each method and attribute from the first class in the MRO that defines it, and the MRO
    follows the order of the bases. So only from before this class can a mixin replace what this class defines, such
    as ROLES or _not_found. A mixin's hooks, such as pre_operations, call super(), so the hooks of the classes after it
    still run.
    """

    # The roles a 403 names.
    ROLES = READ_ROLES
    # Whether the user gave --agent-url, for a CLI command that _call runs on another one's behalf with the endpoint.
    _given_agent_url = None

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        # Build this class's arguments instead of reusing the generated CLI command's cached ones.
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
        args = self.ctx.args
        _check_agent_target(_arg_value(args.agent_name), _arg_value(args.resource_group), _arg_value(args.agent_url))
        # Building the client finds the agent's endpoint and checks it (see _AgentApiClient) before any request is
        # sent. The operations reuse the client, and follow-up CLI commands reuse the endpoint (see _call).
        self.ctx.get_http_client(AGENT_API_CLIENT)
        super().pre_operations()

    def _agent_url_given(self):
        """Whether the user named the agent with --agent-url, and so may have no access to its ARM resource."""
        if self._given_agent_url is not None:
            return self._given_agent_url
        return bool(_optional_arg(self.ctx.args, "agent_url"))

    def _hint(self, with_resource, without_resource):
        """The hint that suits how the user named the agent: a CLI command on its ARM resource, or its owner."""
        return without_resource if self._agent_url_given() else with_resource

    def _agent_api_error(self, response):
        return self._general_error(*agent_api.read_error(response))

    def _general_error(self, status, message, page):
        """The error for a response from the agent's API. A CLI command overrides it for a status it explains better,
        and calls super() for the others."""
        if status == 404 and message is not None:
            return self._not_found(message)
        if status == 500 and page:
            return AzureInternalError(self._page_message())
        error_type, text = agent_api.general_error(status, message, page, self.ROLES, self._agent_url_given())
        return error_type(text)

    def _not_found(self, message):
        """The error for a 404 with the API's own message: the thread's, when the CLI command names one, or else
        agent_api's."""
        thread_id = _optional_arg(self.ctx.args, "thread_id")
        if thread_id:
            return ResourceNotFoundError(f"Thread '{thread_id}' wasn't found on the agent.")
        error_type, text = agent_api.general_error(404, message, False, self.ROLES, self._agent_url_given())
        return error_type(text)

    def _page_message(self):
        """The error for a 500 with the agent's web page instead of an error body."""
        return agent_api.page_message(self._agent_url_given())

    def _call(self, command_cls, **command_args):
        """Run another data-plane CLI command against the endpoint this one already resolved, without a second ARM
        lookup. Options left out get the defaults that the parser gives a typed CLI command. A 403 there names this
        CLI command's roles."""
        command = command_cls(cli_ctx=self.cli_ctx)
        command._given_agent_url = self._agent_url_given()
        command.ROLES = self.ROLES
        command.load_arguments()
        defaults = {name: argument.type.settings["default"] for name, argument in command.arguments.items()
                    if "default" in argument.type.settings}
        return command(command_args={
            **defaults, "agent_url": self.ctx.sre_agent_endpoint, "subscription": self.ctx.subscription_id,
            **command_args})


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


class ThreadListNeedsAttention(_AgentDataPlaneCommand, _GeneratedThreadListNeedsAttention):
    pass


class _PagedList:
    """A list paged with --top and --skip. The API returns no nextLink or total, so the request asks for one item more
    than --top. When that one comes back, it's left out, and a warning gives the --skip value that lists the next
    ones.

    Put it before _AgentDataPlaneCommand in the bases, as every mixin goes, so that what it defines comes first in the
    MRO. Its pre_operations and _output call super(), so the hooks of the classes after it still run."""

    # What the list holds, as the warning names it, such as "threads".
    ITEMS = None
    # The --top value as given, when the request asks for one more item to find out whether there are more.
    _given_top = None

    def pre_operations(self):
        super().pre_operations()
        self._given_top = None
        top = _arg_value(self.ctx.args.top)
        if top:
            self._given_top = top
            self.ctx.args.top = min(top + 1, MAX_PAGING_VALUE)

    def _output(self, *args, **kwargs):
        items = super()._output(*args, **kwargs)
        if self._given_top is None or not isinstance(items, list) or len(items) <= self._given_top:
            return items
        logger.warning(
            "There are more %s than the %s listed. Run the same CLI command with --skip %s to list the next ones, or "
            "with a larger --top.", self.ITEMS, self._given_top,
            (_arg_value(self.ctx.args.skip) or 0) + self._given_top)
        return items[:self._given_top]


class ThreadList(_PagedList, _AgentDataPlaneCommand, _GeneratedThreadList):

    ITEMS = "threads"
    # The --filter value as given, before --title-contains joins it.
    _given_filter = None

    @classmethod
    def _build_arguments_schema(cls, *args, **kwargs):
        if cls._args_schema is not None:
            return cls._args_schema
        schema = super()._build_arguments_schema(*args, **kwargs)
        schema.title_contains = AAZStrArg(
            options=["--title-contains"],
            help="Only threads whose title contains this text, ignoring case. " + TEXT_VALUES_NOTE,
        )
        return schema

    def pre_operations(self):
        super().pre_operations()
        self._given_filter = _arg_value(self.ctx.args.filter)
        title = _arg_value(self.ctx.args.title_contains)
        if title:
            clause = _title_clause(title)
            self.ctx.args.filter = f"({self._given_filter}) and {clause}" if self._given_filter else clause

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


def _is_trigger_prompt(message):
    """Whether the message is what a scheduled task's run, an HTTP trigger's call or an incident's alert asks the
    agent to do, with which it starts its thread.

    The service writes it as the agent's message, with the same author and messageType as the agent's own, so only
    the markers around it tell it apart."""
    text = message.get("text")
    text = text.strip() if isinstance(text, str) else ""
    return any(text.startswith(start) and text.endswith(end) for start, end in _TRIGGER_PROMPT_MARKERS)


def _is_prompt(message):
    """Whether the agent answers the message: a user's message, or what a trigger asks it to do."""
    return _is_user(message) or _is_trigger_prompt(message)


def _answer_text(message):
    """The text of the agent's answer in the message: "" for its reasoning, its notes on the way and its steps with
    tools, and the rest without the data for the portal, such as a chart's."""
    if str(message.get("messageType") or "").lower() in _NOT_ANSWER_TYPES:
        return ""
    if any(message.get(field) for field in _TOOL_STEP_FIELDS):
        return ""
    text = message.get("text")
    return _PORTAL_DATA.sub("", text).strip() if isinstance(text, str) else ""


def _reply(messages):
    """The text of the agent's answer since the last message it answers, and the messages since then.

    The agent answers a user's message, or what a trigger asks it to do. The service answers a sent message with an
    empty ID, so the reply starts after the last such message. The text keeps only the agent's answer (see
    _answer_text), but the messages returned keep everything the agent wrote since then, so the check for the agent's
    questions reads every one of them."""
    start = 0
    for index, message in enumerate(messages):
        if _is_prompt(message):
            start = index + 1
    replies = messages[start:]
    text = "\n\n".join(filter(None, map(_answer_text, replies)))
    return text, replies


def _reply_listed(messages):
    """Whether messages list the agent's reply since the last message it answers: the text of an answer (see _reply), or
    a question that waits for the user's answer, which its userQuestion holds whether or not the message has text."""
    text, replies = _reply(messages)
    return bool(text) or any(True for _ in _pending_questions(replies))


def _shown(text):
    """Text the agent wrote, for a question or a warning, with each character that isn't printable escaped as repr()
    would, such as \\r or \\x1b, so that the terminal shows all of it and can't be made to show something else."""
    return "".join(char if char.isprintable() else char.encode("unicode_escape").decode("ascii") for char in str(text))


def _shown_lines(text):
    """Like _shown, for longer text such as a question or a reply, but keeping its line breaks and tabs."""
    lines = str(text).replace("\r\n", "\n").split("\n")
    return "\n".join("\t".join(_shown(part) for part in line.split("\t")) for line in lines)


# What Azure CLI says when it can't ask a question.
_NO_TTY = "Unable to prompt for confirmation as no tty available."


def _ask(question, refusal):
    """Ask question, as Azure CLI's user_confirmation does, and fail unless the answer is yes. Without a terminal, fail
    with refusal after Azure CLI's own message: what the question was about and how to skip it, which Azure CLI's
    'Use --yes' alone doesn't say. Stdin at its end counts as no terminal: Windows reports stdin from NUL as a
    terminal, so knack asks, and reading the answer gives the end of input."""
    try:
        approved = prompting.prompt_y_n(question)
    except (prompting.NoTTYException, EOFError) as ex:
        raise NoTTYError(f"{_NO_TTY} {refusal}") from ex
    if not approved:
        raise CLIError("Operation cancelled.")


def _pending_executions(messages):
    """(message field, agent command) for each agent command in the messages that waits for a decision."""
    for message in messages:
        for field in _EXECUTION_FIELDS:
            execution = message.get(field)
            if isinstance(execution, dict) and execution.get("status") in _WAITING_STATUSES:
                yield field, execution


def _pending_commands(messages, status):
    """The text of each agent command in the messages that waits with this status, Pending or PendingAuthorization,
    as a question or a warning shows it: each once, sorted."""
    return sorted({_shown(execution.get("command") or field) for field, execution in _pending_executions(messages)
                   if execution.get("status") == status})


def _pending_tools(messages):
    """Each tool the agent waits for an approval to use, as a question or a warning shows it: each once, sorted. When
    the approval says what the tool would run, in its "command" field, that follows the tool's name in parentheses. A
    message holds such a tool approval as its approval object, with status Pending. The 'approval' CLI commands decide
    agent commands only, so a tool approval is approved or rejected in the portal."""
    tools = set()
    for message in messages:
        approval = message.get("approval")
        if isinstance(approval, dict) and approval.get("status") == "Pending":
            display = approval.get("display")
            tool = (display.get("toolName") if isinstance(display, dict) else None) or "a tool"
            command = approval.get("command")
            tools.add(_shown(tool) + (f" ({_shown(command)})" if command else ""))
    return sorted(tools)


# What the warning after a thread ends in PendingApproval adds to each kind of wait that _waits_for describes.
_WAIT_HINTS = {
    "approval": "'az sre approval list' lists the agent commands waiting for approval, and 'az sre approval approve' "
                "or 'reject' decides one.",
    "authorization": "The agent's own identity couldn't run it, so 'az sre approval approve --use-my-permissions' runs "
                     "it once with your own Azure permissions; 'az sre approval reject' rejects it, and 'az sre "
                     "approval list' gives its ID.",
    "tool": "Approve or reject it in the SRE Agent portal.",
}


def _waits_for(thread_id, messages):
    """What a thread in state PendingApproval waits for, from its messages: (kind, sentence) for the agent commands
    waiting for approval ("approval"), those waiting for authorization ("authorization"), which the agent's own
    identity couldn't run, and the tools waiting for approval ("tool")."""
    approval = "; ".join(_pending_commands(messages, "Pending"))
    if approval:
        yield "approval", f"The agent is waiting for an approval on thread '{thread_id}' before it runs: {approval}."
    authorization = "; ".join(_pending_commands(messages, "PendingAuthorization"))
    if authorization:
        yield "authorization", f"The agent is waiting on thread '{thread_id}' for authorization to run: {authorization}."
    tools = "; ".join(_pending_tools(messages))
    if tools:
        yield "tool", (f"The agent is waiting for an approval on thread '{thread_id}' that isn't an agent command, "
                       f"before it uses: {tools}.")


def _pending_questions(messages):
    """The agent's unanswered questions, each with its options, as a warning shows them."""
    for message in messages:
        question = message.get("userQuestion")
        if isinstance(question, dict) and question.get("status") == "Pending" and question.get("question"):
            options = [option.get("label") for option in question.get("options") or [] if isinstance(option, dict)]
            options = [_shown(label) for label in options if label]
            yield _shown_lines(question["question"]) + (f" ({', '.join(options)})" if options else "")


def _nothing_waits(thread_id, state, messages):
    """Whether the thread reads PendingApproval although nothing in its messages waits for a decision.

    That's so while an approved agent command runs, which callers check first (see _works_on_agent_command). Otherwise,
    a thread can read that for about a second after an approved agent command has run, until the agent goes on. So
    'thread wait' and 'thread send' keep checking such a thread, and take it as waiting for an approval only once it has
    read that way for NOT_STARTED_SECONDS. 'thread cancel' checks it again too, and takes it as stopped at its last
    check."""
    return state == "PendingApproval" and not any(_waits_for(thread_id, messages))


def _runs(message):
    """Whether the message holds an agent command with status Running."""
    return any(isinstance(message.get(field), dict) and message[field].get("status") == "Running"
               for field in _EXECUTION_FIELDS)


def _works_on_agent_command(thread_id, state, messages):
    """Whether the thread reads PendingApproval because an approved agent command runs: nothing in its messages waits
    for a decision, and an agent command in them has status Running.

    In a live run where no message was sent meanwhile, threads read PendingApproval for as long as an approved agent
    command ran, up to about 150 seconds. That's the agent working, not waiting for anyone. So 'thread wait' keeps
    waiting, 'thread cancel' keeps checking and 'thread send' sends without asking, all as during Processing. In another
    live run, a message sent during the run made the thread read Processing at once, and Idle once the agent had
    answered it, even while the agent command still ran (see the plan's 'thread send' section). The agent command may
    have started before the thread's last message, as when 'thread send' sends during a run, so the wait doesn't count
    it as the agent starting on that message (see ThreadWait._wait)."""
    return _nothing_waits(thread_id, state, messages) and any(_runs(message) for message in messages)


def _runs_before_last_message(messages):
    """Whether an agent command that comes before the thread's last user message still runs. It belongs to the turn
    before that message, as when 'thread send' sends while it runs."""
    users = [index for index, message in enumerate(messages) if _is_user(message)]
    return bool(users) and any(_runs(message) for message in messages[:users[-1]])


def _unsettled(message):
    """Whether the message holds what 'thread wait' reads from a thread's earlier messages and what can still change: an
    agent command that waits for a decision or runs, or a tool call that waits for an approval (see _waits_for and
    _works_on_agent_command)."""
    return any(isinstance(message.get(field), dict) and message[field].get("status") in (*_WAITING_STATUSES, "Running")
               for field in (*_EXECUTION_FIELDS, "approval"))


class _EarlierTurn:
    """Whether the reply that 'thread wait' finds after the thread's last user message may be the end of the turn
    before that message, rather than the agent's answer to it.

    After a message sent while an approved agent command from the turn before it runs, the agent could end that turn
    once the run is over, after the new message. In the live runs, the agent started on the new message at once, and
    the earlier turn's ending never came. So the wait flags the reply when a check saw that agent command run before
    any sign that the agent had started on the message, and the agent command had finished by the first sign,
    Processing or a complete message after the last user message. A check sees it run only while the thread reads
    PendingApproval: a check of the wait, or 'thread send''s check before sending, which _WaitAfterRun passes on. So
    without such a check, as in a 'thread wait' started after the run, or after 'thread send --yes', the wait doesn't
    flag a reply that could be the end of that turn."""

    def __init__(self, seen=False):
        # Whether a check saw an agent command from before the last user message run, with no sign of a start since.
        self._seen = seen
        # Whether that agent command had finished by the first sign.
        self.ended = False

    def run(self, messages):
        """A check that read the whole thread, messages, while an approved agent command runs, before the wait has
        seen the agent start on the last message."""
        if _is_user(messages[-1]):
            # The running agent command comes before the last user message, and nothing follows that message yet.
            self._seen = True
        else:
            self.started(lambda: messages)

    def started(self, read):
        """A sign that the agent started on the last message. read returns the whole thread, which is read only at the
        first sign after a check that saw an earlier turn's agent command run."""
        if self._seen:
            self.ended = not _runs_before_last_message(read())
            self._seen = False


def _timed_out(thread_id, seconds):
    """The error when --timeout ends 'thread wait', or the check that 'thread cancel' makes after the cancel, while the
    agent still works on the thread. For 'thread wait', that includes a thread that reads PendingApproval with nothing
    waiting."""
    return CLIError(
        f"The agent was still working on thread '{thread_id}' after {seconds} seconds. Run 'az sre thread wait "
        f"--thread-id {thread_id}' with the same agent options to keep waiting.")


def _poll(cli_ctx, check, timeout, message):
    """Call check(final) every WAIT_INTERVAL_SECONDS, with progress that shows message, until it returns something
    other than None, and return that. final is True for the last check, timeout seconds after the first; this returns
    what that one returns, None included."""
    deadline = time.monotonic() + timeout
    progress = cli_ctx.get_progress_controller()
    progress.begin()
    try:
        while True:
            progress.add(message=message)
            now = time.monotonic()
            final = now >= deadline
            result = check(final)
            if result is not None or final:
                return result
            time.sleep(min(WAIT_INTERVAL_SECONDS, deadline - now))
    finally:
        progress.end()


@register_command("sre thread wait", is_preview=True)
class ThreadWait(_AgentDataPlaneCommand, _MessagePages, _GeneratedThreadListMessages):
    __doc__ = f"""Wait until the agent stops working on a thread.

    Checks the thread every --interval seconds until the agent has answered the last message and stopped working on it, then prints the thread's ID, its state and the agent's reply to the last user message, or, in a thread a scheduled task's run, an HTTP trigger's call or an incident's alert started, to what that asks. The reply leaves out the agent's reasoning, its notes on the way, its steps with tools, such as "Terminal: ...", and data for the portal, such as a chart's; 'az sre thread list-messages' shows every message. When the agent is waiting for an approval or for your answer to a question, the CLI command says so. If the agent stops with no reply to the last message listed, the CLI command checks again for up to {REPLY_GRACE_SECONDS} seconds, within --timeout, and if none is listed by then, prints the empty reply with a warning. While the thread reads PendingApproval because an approved agent command runs, the CLI command keeps waiting. The agent can answer a message sent during that run before the agent command ends: the thread then reads Idle, and the CLI command ends although the agent command still runs. The CLI command warns that the reply may be the end of the turn before the last message only if one of its checks saw an approved agent command from that turn run, which a check sees only while the thread reads PendingApproval, and that agent command finished before the thread showed the agent starting on that message. It fails if the service reports that the run failed (state Failed), when --timeout is reached, or when the agent hasn't started on the last message {NOT_STARTED_SECONDS} seconds after the CLI command began or after its last check that saw an approved agent command run.
    {READ_ROLE_HELP}

    :example: Wait up to 10 minutes for the agent's reply
        az sre thread wait -g myrg --agent-name myagent --thread-id <thread-id> --timeout 600
    """

    _result = None
    # Where the thread's last user message or trigger's prompt is, so later checks read the thread from there on.
    _from = 0
    # Whether a check before the wait saw an approved agent command run before the last user message (see
    # _WaitAfterRun).
    RUN_SEEN = False
    # The messages at the start of the thread that _whole_thread keeps from its last read.
    _settled = ()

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

    def _whole_thread(self):
        """Every message in the thread. The first call reads the whole thread, one request per MESSAGES_PAGE_SIZE
        messages. A later one keeps the messages before the first that the call before found unsettled (see
        _unsettled), and reads the thread again from there, so a long thread is read whole once. It also moves _from to
        the last user message or trigger's prompt."""
        messages = [*self._settled, *self._list_messages(skip=len(self._settled))]
        first = next((index for index, message in enumerate(messages) if _unsettled(message)), len(messages))
        self._settled = messages[:first]
        prompts = [index for index, message in enumerate(messages) if _is_prompt(message)]
        if prompts:
            self._from = prompts[-1]
        return messages

    def _answered(self):
        """Whether a complete message follows the thread's last user message or trigger's prompt.

        This assumes that the service lists a sent message by the time the request that sends it returns: until the
        new message is listed, the reply to the message before it would count as the answer. In the first live run on
        Dec 14, the first full read after the service's answer listed each message sent, and in one run a full read
        sent before that answer already did (see the plan's 'thread wait' section)."""
        messages = self._list_messages(skip=self._from)
        prompts = [index for index, message in enumerate(messages) if _is_prompt(message)]
        if not prompts:
            return bool(messages)
        self._from += prompts[-1]
        return prompts[-1] < len(messages) - 1

    def _wait(self):
        thread_id = _arg_value(self.ctx.args.thread_id)
        timeout = _arg_value(self.ctx.args.timeout)
        interval = _arg_value(self.ctx.args.interval)
        start = time.monotonic()
        started = False
        # From when the agent could start on the last message: when the wait began, or the last check that saw an
        # approved agent command run.
        ready = start
        # When the thread began to read PendingApproval with nothing waiting (see _nothing_waits), or None.
        nothing_waits_since = None
        # When the thread began to read Idle or Waiting with no reply listed (see REPLY_GRACE_SECONDS), or None.
        unlisted_since = None
        # Whether the reply may be the end of the turn before the last message (see _EarlierTurn).
        earlier = _EarlierTurn(self.RUN_SEEN)
        self._from = 0
        self._settled = ()
        progress = self.cli_ctx.get_progress_controller()
        progress.begin()
        try:
            while True:
                progress.add(message="Waiting for the agent")
                _, state = self._messages_page(0, 0)
                # An agent command waiting for a decision, or one that runs, may be anywhere in the thread, as
                # 'thread send' and 'approval list' look for it, although the runs saw them only after the last user
                # message. So while the thread reads PendingApproval, read all of it, though a long thread only once
                # (see _whole_thread). The reply still starts after the last user message or trigger's prompt.
                whole = self._whole_thread() if state == "PendingApproval" else None
                running = whole is not None and _works_on_agent_command(thread_id, state, whole)
                # Until the agent starts on a message just sent, the state can still be Idle, or the Waiting or
                # PendingApproval from before. So the run is over only after Processing, or once it has answered. While
                # an approved agent command runs, the agent works on the thread, as during Processing, so the wait goes
                # on. But the agent command may have started before the last message, so it isn't the agent starting on
                # that message, and once it ends, the wait goes on as for any message. No run recorded a thread that
                # read PendingApproval after a message sent during a run until the run ended; in the runs that recorded
                # such a message, the thread read Processing at once. When the agent command is part of the agent's
                # reply to the last message, its own message follows that one, so the message counts as answered then.
                # Each sign of the agent starting, and each check during a run, goes to _EarlierTurn as well.
                if state == "Processing":
                    earlier.started(self._whole_thread)
                    started = True
                elif running:
                    ready = time.monotonic()
                    if not started:
                        earlier.run(whole)
                elif started or self._answered():
                    earlier.started(lambda: self._whole_thread() if whole is None else whole)
                    messages = self._list_messages(skip=self._from) if whole is None else whole
                    if state in ("Idle", "Waiting") and not _reply_listed(messages):
                        # The agent stopped, but its reply isn't listed: no run recorded that, but the state may have
                        # come before the listing, so check again for a while, never past --timeout.
                        now = time.monotonic()
                        unlisted_since = now if unlisted_since is None else unlisted_since
                        deadline = min(unlisted_since + REPLY_GRACE_SECONDS, start + timeout)
                        if now >= deadline:
                            break
                        time.sleep(min(interval, deadline - now))
                        continue
                    unlisted_since = None
                    if not _nothing_waits(thread_id, state, messages):
                        break
                    now = time.monotonic()
                    nothing_waits_since = now if nothing_waits_since is None else nothing_waits_since
                    deadline = min(nothing_waits_since + NOT_STARTED_SECONDS, start + timeout)
                    if now >= start + timeout:
                        raise _timed_out(thread_id, timeout)
                    if now >= deadline:
                        break
                    time.sleep(min(interval, deadline - now))
                    continue
                nothing_waits_since = None
                unlisted_since = None
                now = time.monotonic()
                # --timeout ends every wait. Until the agent starts, so does NOT_STARTED_SECONDS from when it could
                # start, which moves with each check while an approved agent command still runs.
                deadline = start + timeout if started else min(start + timeout, ready + NOT_STARTED_SECONDS)
                if now >= deadline:
                    if started or running:
                        raise _timed_out(thread_id, timeout)
                    raise CLIError(
                        f"The agent didn't start on the last message in thread '{thread_id}' within "
                        f"{round(deadline - start)} seconds. Run 'az sre thread wait --thread-id {thread_id}' with "
                        "the same agent options to keep waiting, or "
                        + self._hint("check the agent with 'az sre agent show'.", "ask the agent's owner to check it."))
                time.sleep(min(interval, deadline - now))
        finally:
            progress.end()
        reply, replies = _reply(messages)
        if state == "Failed":
            raise CLIError(f"The agent's run on thread '{thread_id}' failed."
                           + (f" It said: {_shown_lines(reply)}" if reply else ""))
        if earlier.ended:
            logger.warning(
                "The reply on thread '%s' may be the end of the agent's turn before the last message, not its answer "
                "to that message: an agent command from that turn finished before the thread showed the agent "
                "starting on the message. Read the thread with 'az sre thread list-messages --thread-id %s' with the "
                "same agent options.", thread_id, thread_id)
        if state in ("Idle", "Waiting") and not _reply_listed(messages):
            logger.warning(
                "Thread '%s' reads %s, but no reply to the last message is listed. Read the thread with 'az sre thread "
                "list-messages --thread-id %s' with the same agent options.", thread_id, state, thread_id)
        if state == "PendingApproval":
            waits = list(_waits_for(thread_id, messages))
            for kind, sentence in waits:
                logger.warning("%s %s", sentence, _WAIT_HINTS[kind])
            if not waits:
                logger.warning(
                    "The agent is waiting for an approval on thread '%s', but no agent command or tool call in its "
                    "messages waits for one. Approve or reject that approval in the SRE Agent portal.", thread_id)
        if state == "Waiting":
            questions = "; ".join(dict.fromkeys(_pending_questions(replies)))
            logger.warning(
                "The agent is waiting for your answer on thread '%s'%s. Answer with 'az sre thread send --thread-id "
                "%s --message <answer>' with the same agent options.",
                thread_id, f": {questions}" if questions else "", thread_id)
        return {"threadId": thread_id, "state": state, "reply": reply}


class _WaitAfterRun(ThreadWait):
    """Not registered: the wait that 'thread send' runs after its check before sending saw an approved agent command
    run (see ThreadSend._confirm). The message comes after that agent command, so the wait starts as one whose own
    check saw it run before any sign of a start (see _EarlierTurn)."""

    AZ_NAME = None
    RUN_SEEN = True


class _NotIdempotent:
    """For a CLI command whose request would do it again if it were sent again: start a second thread, send a message
    twice, open a second incident or start a second run. A gateway's 502 or 504 can come back after the agent got the
    request, and so can a request that gets no answer, and the CLI doesn't send such a request again. Then its error
    says that the request may or may not have done it, and names the CLI command that checks. A 503 or 429 says the
    service didn't take the request, so its error doesn't change.

    The request is under way from the end of pre_operations, after _before_sending, until post_operations. Only an
    error then is the request's: what the CLI command reads or checks before it, such as a scheduled task's lookup,
    and what it does after it, such as 'thread wait', keep their own errors.

    Put it before _AgentDataPlaneCommand in the bases, so that its _general_error replaces _AgentDataPlaneCommand's.
    Its hooks call super(), so the hooks of the classes after it still run."""

    # What the request does, such as "starts the thread", and what it may or may not have done then.
    REQUEST = None
    MAY_HAVE = None
    # The CLI command that checks, with the options to give it.
    CHECK = None
    # Whether the request is under way.
    _sending = False

    def pre_operations(self):
        self._sending = False
        super().pre_operations()
        self._before_sending()
        self._sending = True

    def _before_sending(self):
        """What the CLI command checks once it has the agent's endpoint and before it sends its request."""

    def post_operations(self):
        self._sending = False
        super().post_operations()

    def _execute_operations(self):
        try:
            super()._execute_operations()
        except ServiceResponseError as ex:
            if not self._sending:
                raise
            raise AzureInternalError(self._may_have_arrived(f"no answer ({ex})")) from ex

    def _general_error(self, status, message, page):
        # A gateway's 502 or 504 can come back after the agent got the request; a 503 says the service didn't take it.
        # Checking _sending is defensive: what runs before or after the request does so through _call, whose CLI
        # command gives its own errors, so only the request's errors come here.
        if self._sending and status in agent_api.GATEWAY_STATUSES and status not in agent_api.NOT_TAKEN_STATUSES:
            return AzureInternalError(self._may_have_arrived(f"{status} ({message or 'no details'})"))
        return super()._general_error(status, message, page)

    def _may_have_arrived(self, got):
        """The error when what the request got from the agent's API, got, doesn't tell whether the agent got it."""
        return (f"The request that {self.REQUEST} got {got} from the agent's API, so {self.MAY_HAVE}. Before you run "
                f"the CLI command again, check with {self._check()}.")

    def _check(self):
        """The CLI command that shows whether the request did it, with the options to give it."""
        return self.CHECK


class _WaitsForReply(_NotIdempotent):
    """For the CLI commands that send the agent a message, a request that isn't idempotent (see _NotIdempotent): the
    --subagent check, --no-wait, and otherwise 'thread wait' after the request.

    Put it before _AgentDataPlaneCommand in the bases, so that its ROLES replaces _AgentDataPlaneCommand's. Its hooks
    call super(), so the hooks of the classes after it still run."""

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
        the endpoint pre_operations found. When the agent spells the subagent's name in another case, the message
        names it as the agent does: whether the service matches the message's name ignoring case, as the check may,
        isn't known."""
        subagent = _arg_value(self.ctx.args.subagent)
        if subagent:
            found = self._call(_ThreadShowSubagent, subagent_name=subagent)
            name = found.get("name") if isinstance(found, dict) else None
            if isinstance(name, str) and name != subagent and name.casefold() == subagent.casefold():
                self.ctx.args.subagent = name

    def _wait_for_reply(self, thread_id, done, wait=ThreadWait):
        """Unless --no-wait, wait like 'thread wait', with wait, ThreadWait or a subclass. done says what the request
        did; if the wait fails, the error starts with it and says how to keep waiting, since running the CLI command
        again would send the message again."""
        if _arg_value(self.ctx.args.no_wait):
            return
        keep_waiting = (f"Run 'az sre thread wait --thread-id {thread_id}' with the same agent options to wait for "
                        "the reply.")
        try:
            self._reply = self._call(wait, thread_id=thread_id)
        except KeyboardInterrupt:
            logger.warning("%s. %s", done, keep_waiting)
            raise
        except Exception as ex:  # pylint: disable=broad-except
            reason = str(ex)
            message = f"{done}, but waiting for the agent's reply failed: {reason}"
            if "az sre thread wait" not in reason:
                message += f" {keep_waiting}"
            agent_api.replace_message(ex, message)
            raise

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
    """Not registered: a thread's state and, while it waits for an approval, its messages. 'thread send' runs it to
    name the agent commands and tool calls its message would cancel. 'approval list' runs _ThreadStateAndMessages to
    list the agent commands. Like 'thread wait', both look for them in every message, not only since the last user
    message. An agent command with status Pending or PendingAuthorization may wait for a decision anywhere in the
    thread, although the runs saw them only after the last user message, and 'approval approve' and 'reject' find
    one in any message. 'thread cancel' runs it too, to see whether the agent stopped."""

    AZ_NAME = None
    # Whether to read the messages whatever the thread's state.
    ALWAYS_READ_MESSAGES = False
    _result = None

    def _execute_operations(self):
        self.pre_operations()
        _, state = self._messages_page(0, 0)
        read = self.ALWAYS_READ_MESSAGES or state == "PendingApproval"
        self._result = {"state": state, "messages": self._list_messages() if read else []}
        self.post_operations()

    def _output(self, *args, **kwargs):
        return self._result


class _ThreadStateAndMessages(_ThreadState):
    """Not registered: a thread's state and its messages, whatever the state, for 'approval list'."""

    ALWAYS_READ_MESSAGES = True


class ThreadCreate(_WaitsForReply, _AgentDataPlaneCommand, _GeneratedThreadCreate):

    REQUEST = "starts the thread"
    MAY_HAVE = "the thread may or may not have been created"
    CHECK = "'az sre thread list --top 5' with the same agent options"

    def _before_sending(self):
        self._check_subagent()

    def post_operations(self):
        super().post_operations()
        thread_id = (self.ctx.vars.instance.to_serialized_data() or {}).get("id")
        if not thread_id:
            raise CLIError("The agent didn't return the new thread's ID.")
        self._wait_for_reply(thread_id, f"Started thread '{thread_id}'")


def _still_working(thread_id):
    """The error for a message that the agent can't take yet, which 'thread send' gives for the service's 422."""
    return CLIError(
        f"The agent is still working on thread '{thread_id}', so it can't take another message yet. Run "
        f"'az sre thread wait --thread-id {thread_id}' with the same agent options, then send the message again.")


class ThreadSend(_WaitsForReply, _AgentDataPlaneCommand, _GeneratedThreadSend):

    REQUEST = "sends the message"
    MAY_HAVE = "the message may or may not have reached the agent"
    # Whether the check before sending saw an approved agent command run (see _confirm).
    _saw_run = False

    @classmethod
    def _build_arguments_schema(cls, *args, **kwargs):
        if cls._args_schema is not None:
            return cls._args_schema
        schema = super()._build_arguments_schema(*args, **kwargs)
        schema.yes = AAZBoolArg(
            options=["--yes", "-y"],
            help="Send without checking the thread first, so without asking when the agent is waiting for an approval, "
                 "which the message cancels.",
        )
        return schema

    def _before_sending(self):
        self._saw_run = False
        self._check_subagent()
        if not _arg_value(self.ctx.args.yes):
            self._confirm(_arg_value(self.ctx.args.thread_id))

    def _check(self):
        return (f"'az sre thread list-messages --thread-id {_arg_value(self.ctx.args.thread_id)}' with the same agent "
                "options")

    def _confirm(self, thread_id):
        """Ask first when the thread waits for an approval: the service cancels the pending approvals and the agent
        commands waiting on them, and runs the new message instead. While an approved agent command runs (see
        _works_on_agent_command), nothing waits for a decision, so send without asking, as during Processing; the
        message then comes after that agent command, so the wait after it starts as one that saw it run (see
        _WaitAfterRun). A thread that reads PendingApproval with nothing waiting or running gets the question only once
        it has read that way for NOT_STARTED_SECONDS (see _nothing_waits)."""
        # Only an approval needs the question. The message is sent even when the thread reads Processing, since the
        # agent can finish before the message arrives; if it hasn't, the service answers 422 (see _general_error).
        start = time.monotonic()
        progress = None
        try:
            while True:
                thread = self._call(_ThreadState, thread_id=thread_id)
                state, messages = thread["state"], thread["messages"]
                if state != "PendingApproval":
                    return
                if _works_on_agent_command(thread_id, state, messages):
                    self._saw_run = True
                    return
                if not _nothing_waits(thread_id, state, messages) or time.monotonic() - start >= NOT_STARTED_SECONDS:
                    break
                if progress is None:
                    progress = self.cli_ctx.get_progress_controller()
                    progress.begin()
                progress.add(message="Checking what the agent is waiting for")
                time.sleep(WAIT_INTERVAL_SECONDS)
        finally:
            if progress is not None:
                progress.end()
        waiting = " ".join(sentence for _, sentence in _waits_for(thread_id, messages))
        statement = ((waiting or f"The agent is waiting for an approval on thread '{thread_id}'.")
                     + " Sending a message cancels the pending approvals and the agent commands waiting on them, and "
                     "the agent works on your message instead.")
        _ask(f"{statement} Send it anyway?", f"{statement} To send it anyway, which cancels them, use --yes.")

    def post_operations(self):
        super().post_operations()
        thread_id = _arg_value(self.ctx.args.thread_id)
        self._wait_for_reply(thread_id, f"Sent the message to thread '{thread_id}'",
                             _WaitAfterRun if self._saw_run else ThreadWait)

    def _general_error(self, status, message, page):
        if status == 422:
            return _still_working(_arg_value(self.ctx.args.thread_id))
        return super()._general_error(status, message, page)

    def _output(self, *args, **kwargs):
        result = super()._output(*args, **kwargs)
        if self._reply is None and isinstance(result, dict):
            # With --no-wait: the message as the service returned it, which has no thread ID, and an ID of zeros
            # that no CLI command takes.
            result = {"threadId": _arg_value(self.ctx.args.thread_id),
                      **{key: value for key, value in result.items() if key != "id" or value != _SENT_MESSAGE_ID}}
        return result


class ThreadCancel(_AgentDataPlaneCommand, _GeneratedThreadCancel):

    ROLES = WRITE_ROLES
    _result = None

    @classmethod
    def _build_arguments_schema(cls, *args, **kwargs):
        if cls._args_schema is not None:
            return cls._args_schema
        schema = super()._build_arguments_schema(*args, **kwargs)
        schema.timeout = AAZIntArg(
            options=["--timeout"],
            help="Seconds to wait for the agent to stop before giving up.",
            default=CANCEL_SECONDS,
            fmt=AAZIntArgFormat(minimum=1),
        )
        return schema

    def post_operations(self):
        super().post_operations()
        self._result = self._wait_until_stopped(_arg_value(self.ctx.args.thread_id))

    def _wait_until_stopped(self, thread_id):
        """The service accepts a cancel without saying whether the run stopped, so check the thread with _poll until
        the agent isn't working on it, for up to --timeout seconds. The agent works on the thread while it reads
        Processing, and while it reads PendingApproval because an approved agent command runs (see
        _works_on_agent_command). A thread that reads PendingApproval with nothing waiting can go on within about a
        second (see _nothing_waits), so it's checked again too, and counts as stopped if it still reads that way at the
        last check. A thread that reads Idle counts as stopped, also while an approved agent command runs, as one can
        after the agent has answered a message sent during the run."""
        timeout = _arg_value(self.ctx.args.timeout)

        def stopped(final):
            thread = self._call(_ThreadState, thread_id=thread_id)
            state, messages = thread["state"], thread["messages"]
            if state == "Processing" or _works_on_agent_command(thread_id, state, messages):
                return None
            if _nothing_waits(thread_id, state, messages) and not final:
                return None
            return {"threadId": thread_id, "state": state}

        result = _poll(self.cli_ctx, stopped, timeout, "Waiting for the agent to stop")
        if result is None:
            raise _timed_out(thread_id, timeout)
        return result

    def _output(self, *args, **kwargs):
        return self._result


class ThreadRename(_AgentDataPlaneCommand, _GeneratedThreadRename):

    ROLES = WRITE_ROLES

    def post_operations(self):
        super().post_operations()
        # The service answers a rename of a thread that doesn't exist with 204 and no thread, and changes nothing.
        if _optional_arg(self.ctx.vars, "instance") is None:
            raise self._not_found(None)


def _ask_before_deleting_a_thread(command_args):
    """The confirmation of 'thread delete', which knack calls with the CLI command's arguments before it runs, unless
    --yes is given: the generated question, asked with _ask, so that without a terminal the error says what it was
    about. True for yes; _ask fails otherwise."""
    del command_args
    _ask(_GeneratedThreadDelete.AZ_CONFIRMATION, f"{THREAD_DELETE_WARNING} To delete the thread anyway, use --yes.")
    return True


class ThreadDelete(_AgentDataPlaneCommand, _GeneratedThreadDelete):

    ROLES = ADMIN_ROLES
    # knack takes a confirmation that's a bool, a string or a callable.
    AZ_CONFIRMATION = staticmethod(_ask_before_deleting_a_thread)


class _IncidentFilters:
    """--status and --title-contains, sent as the filter on incident threads in place of --filter.

    Put it before _AgentDataPlaneCommand in the bases, as every mixin goes, so that what it defines comes first in the
    MRO. Its _build_arguments_schema and pre_operations call super(), so the hooks of the classes after it still
    run."""

    @classmethod
    def _build_arguments_schema(cls, *args, **kwargs):
        if cls._args_schema is not None:
            return cls._args_schema
        schema = super()._build_arguments_schema(*args, **kwargs)
        schema.filter._registered = False
        schema.status = AAZStrArg(
            options=["--status"],
            help="Only incidents with this status on their platform, ignoring case, such as acknowledged or "
                 "resolved for Azure Monitor: the incident's incidentDetails.incidentStatus. active, new and "
                 "triggered also match an incident without one.",
            fmt=AAZStrArgFormat(min_length=1),
        )
        schema.title_contains = AAZStrArg(
            options=["--title-contains"],
            help="Only incidents whose title contains this text, ignoring case. " + TEXT_VALUES_NOTE,
        )
        return schema

    def pre_operations(self):
        super().pre_operations()
        self.ctx.args.filter = _incident_filter(
            _arg_value(self.ctx.args.status), _arg_value(self.ctx.args.title_contains))


@register_command("sre incident list", is_preview=True)
class IncidentList(_PagedList, _IncidentFilters, _AgentDataPlaneCommand, _GeneratedThreadList):
    __doc__ = f"""List incidents, most recently active first.

    An incident is a thread whose source is Incident, such as one the agent opened for an alert from its incident platform. --status matches the incident's status on that platform, incidentDetails.incidentStatus in the output, ignoring case. An Azure Monitor incident has none until the agent acknowledges its alert, if it does; then acknowledged, and resolved once the alert is resolved. active, new and triggered also match an incident without a status. status.incidentStatus.status can differ, such as new before the agent acknowledges an Azure Monitor alert, or closed for an incident whose status is resolved.
    {READ_ROLE_HELP}

    :example: List the 10 most recently active incidents
        az sre incident list -g myrg --agent-name myagent --top 10
    :example: List the acknowledged incidents whose title mentions checkout
        az sre incident list -g myrg --agent-name myagent --status acknowledged --title-contains checkout
    """

    ITEMS = "incidents"

    @classmethod
    def _build_arguments_schema(cls, *args, **kwargs):
        if cls._args_schema is not None:
            return cls._args_schema
        schema = super()._build_arguments_schema(*args, **kwargs)
        # The CLI command sets the order. An unregistered option's default isn't sent.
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


class IncidentCreate(_NotIdempotent, _AgentDataPlaneCommand, _GeneratedIncidentCreate):

    ROLES = WRITE_ROLES
    REQUEST = "opens the incident"
    MAY_HAVE = "the incident may or may not have been opened"
    CHECK = "'az sre incident list --top 5' with the same agent options"


class _IncidentShowByAlertId(_AgentDataPlaneCommand, _GeneratedIncidentShowByAlertId):
    """Not registered: 'incident show' runs it for an Azure Monitor alert ID that no thread has as its incident ID."""


def _alert_guid(incident_id):
    """The Azure Monitor alert ID that incident_id gives, as the agent's API has it, a GUID in lower case: from the GUID
    in any case, or from the alert's resource ID. None for an ID of another kind."""
    match = _ALERT_RESOURCE_ID.fullmatch(incident_id)
    guid = match.group(1) if match else incident_id
    return guid.lower() if _GUID.fullmatch(guid) else None


@register_command("sre incident show", is_preview=True)
class IncidentShow(_AgentDataPlaneCommand, _GeneratedThreadList):
    __doc__ = f"""Show an incident's thread.

    Finds the incident's thread by the incident's ID on its incident platform, which 'az sre incident list' shows as status.incidentStatus.incidentId. When the agent has several threads for the incident, the CLI command shows the most recently active one and names the others. For Azure Monitor, the incident's ID is the alert's GUID in lower case; the CLI command also takes the GUID in other cases, and the alert's resource ID. When no thread has the alert's ID, as for an alert once another one was merged into its incident, the CLI command looks for the thread of the alert.
    {READ_ROLE_HELP}

    :example: Show the thread for an incident
        az sre incident show -g myrg --agent-name myagent --incident-id <incident-id>
    """

    _thread = None

    @classmethod
    def _build_arguments_schema(cls, *args, **kwargs):
        if cls._args_schema is not None:
            return cls._args_schema
        schema = super()._build_arguments_schema(*args, **kwargs)
        # The CLI command sets the filter and the order, and reads every thread of the incident.
        for arg in (schema.filter, schema.orderby, schema.top, schema.skip):
            arg._registered = False
        schema.incident_id = AAZStrArg(
            options=["--incident-id"],
            help="The incident's ID on its incident platform. For Azure Monitor, the alert's GUID or resource ID.",
            required=True,
            fmt=AAZStrArgFormat(min_length=1),
        )
        return schema

    def _execute_operations(self):
        self.pre_operations()
        incident_id = _arg_value(self.ctx.args.incident_id)
        alert_id = _alert_guid(incident_id)
        # The ID as given, and the alert's ID as the API has it when that differs.
        clauses = [f"incidentId eq '{_odata_string(value)}'"
                   for value in dict.fromkeys((incident_id, alert_id or incident_id))]
        self.ctx.args.filter = "source eq 'Incident' and " + (
            clauses[0] if len(clauses) == 1 else f"({' or '.join(clauses)})")
        # The most recently active thread comes first.
        self.ctx.args.orderby = DEFAULT_THREAD_ORDER
        self.ThreadsList(ctx=self.ctx)()
        threads = self.ctx.vars.instance.value.to_serialized_data() or []
        if not threads and alert_id:
            try:
                threads = [self._call(_IncidentShowByAlertId, alert_id=alert_id)]
            except ResourceNotFoundError:
                pass
        if not threads:
            raise ResourceNotFoundError(f"Incident '{incident_id}' wasn't found on the agent" + (
                ", as an incident ID or as an Azure Monitor alert ID." if alert_id else "."))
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


# It reads what's waiting on you as 'thread list-needs-attention' does, then each listed thread's messages.
@register_command("sre approval list", is_preview=True)
class ApprovalList(ThreadListNeedsAttention):
    __doc__ = f"""List the agent commands waiting for approval.

    In review mode, the agent can wait for approval before it runs an agent command, such as an Azure CLI or kubectl call that changes resources. This lists the agent commands waiting across the agent, or in one thread with --thread-id. 'az sre approval approve' and 'reject' take an agent command's threadId and id.
    An agent command with status PendingAuthorization failed with the agent's own identity, such as for lack of a permission, whether it was approved first or, like a read-only agent command, ran without needing approval; approving it runs it once with your permissions. A thread waiting for a tool approval, which isn't an agent command, is named in a warning with the tool; approve or reject that one in the SRE Agent portal.
    {READ_ROLE_HELP}

    :example: List the agent commands waiting for approval
        az sre approval list -g myrg --agent-name myagent
    :example: List the agent commands waiting in one thread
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
            help="Only this thread's agent commands. The thread's ID, a GUID.",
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
            found = self._call(_ThreadStateAndMessages, thread_id=thread)
            self._approvals.extend(_approval_item(thread, field, execution)
                                   for field, execution in _pending_executions(found["messages"]))
            # The warning needs a tool approval in a message's approval field, not only the thread's state. The thread
            # also reads PendingApproval while an approved agent command runs, and for about a second after, with
            # nothing waiting.
            tools = "; ".join(_pending_tools(found["messages"]))
            if found["state"] == "PendingApproval" and tools:
                logger.warning(
                    "Approve or reject the tool approval on thread '%s' in the SRE Agent portal. The CLI can't decide "
                    "tool approvals yet. The agent waits to use: %s.", thread, tools)
        self.post_operations()

    def _output(self, *args, **kwargs):
        return self._approvals


class _ApprovalShowOboScope(_AgentDataPlaneCommand, _GeneratedApprovalShowOboScope):
    """Not registered: 'approval approve' runs it for an agent command waiting for authorization."""


class _OnAgentCommand:
    """For the routes of one agent command, which take --thread-id and --approval-id: a 404 names the agent command
    and its thread.

    Put it before _AgentDataPlaneCommand in the bases, so that its _not_found replaces _AgentDataPlaneCommand's."""

    def _not_found(self, message):  # pylint: disable=unused-argument
        return ResourceNotFoundError(
            f"Agent command '{_arg_value(self.ctx.args.approval_id)}' wasn't found in thread "
            f"'{_arg_value(self.ctx.args.thread_id)}'.")


class _ApprovalShowCommand(_OnAgentCommand, _AgentDataPlaneCommand, _GeneratedApprovalShowCommand):
    """Not registered: 'approval approve' and 'reject' run it for the agent command's status after the decision."""


class _DecidesOnCommand(_OnAgentCommand):
    """What 'approval approve' and 'reject' share. They find the agent command in its thread's messages, send the
    decision with the signed-in account's object ID, and report the agent command's status after it.

    Put it before _AgentDataPlaneCommand in the bases, so that its ROLES and _not_found replace
    _AgentDataPlaneCommand's. Its pre_operations calls super() first, so that the agent's endpoint is found and checked
    before it reads the thread."""

    ROLES = ADMIN_ROLES
    # The API action the decision sends: run or cancel.
    ACTION = None
    # The past-tense word for the decision in the CLI command's messages once the agent has answered it: Approved or
    # Rejected.
    DONE = None
    _result = None
    # The service's answer to the decision.
    _decision = None
    # The agent command's status before the decision.
    _status_before = None
    # Why the decision got no answer, such as "504: no details". None when it got one.
    _unanswered = None
    # Whether a status read after the decision differed from the one before it.
    _moved = False
    # When the decision was sent, by time.monotonic(). 'approval approve' counts its whole wait from then.
    _sent_at = None

    @classmethod
    def _build_arguments_schema(cls, *args, **kwargs):
        if cls._args_schema is not None:
            return cls._args_schema
        schema = super()._build_arguments_schema(*args, **kwargs)
        # The CLI command fills in these hidden arguments itself: the execution type, the action, the user and the
        # OBO scope header.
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
        self._status_before = status
        self._prepare(thread_id, execution)
        # _find matches --approval-id ignoring case, but the API's routes may not, so they get the agent command's ID
        # as its message has it.
        self.ctx.args.approval_id = str(execution.get("id"))
        self.ctx.args.execution_type = field
        self.ctx.args.action = self.ACTION
        self.ctx.args.user = self._object_id()

    def _find(self, thread_id, approval_id):
        """The message field that holds the agent command, and the agent command, from the thread's messages."""
        messages = self._call(ThreadListMessages, thread_id=thread_id)
        for message in messages:
            for field in _EXECUTION_FIELDS:
                execution = message.get(field)
                if isinstance(execution, dict) and str(execution.get("id")).lower() == approval_id.lower():
                    return field, execution
        raise ResourceNotFoundError(
            f"Thread '{thread_id}' has no agent command '{approval_id}'. 'az sre approval list' lists the agent "
            "commands waiting for approval.")

    def _prepare(self, thread_id, execution):
        """What to do before the decision is sent."""

    def _object_id(self):
        """The signed-in account's object ID, read from the token the agent's API gets."""
        credential = self.ctx.get_login_credential()
        token = credential.get_token(*AAZMicrosoftAppDataPlaneClient._AAD_CREDENTIAL_SCOPES).token
        try:
            _, object_id = _token_object_id(token)
        except ValueError:
            object_id = None
        if object_id is None:
            raise CLIError("Couldn't read your object ID from your Azure sign-in, and the decision must name it. Run "
                           "'az login' and try again.")
        return object_id

    def _see_status(self):
        return (f"'az sre thread list-messages --thread-id {_arg_value(self.ctx.args.thread_id)}' with the same "
                "agent options shows the agent command's status.")

    def _with_your_permissions(self):
        """Whether the decision asks to run the agent command with the caller's permissions, as for an agent command
        waiting for authorization."""
        return bool(_arg_value(self.ctx.args.x_sreagent_obo_scope))

    def _execute_operations(self):
        self.pre_operations()
        approval_id = _arg_value(self.ctx.args.approval_id)
        self._decision = {}
        self._unanswered = None
        self._moved = False
        # In the live runs, the service answered a run with the caller's permissions only after it had run the agent
        # command, or with an answer that it hadn't, and for an agent command that ran longer than about 100 seconds,
        # a gateway answered 504 while it ran on. So that request may take all of approve's wait. The service answered
        # other decisions at once, so they keep azure-core's read timeout.
        options = {"read_timeout": APPROVAL_TIMEOUT_SECONDS} if self._with_your_permissions() else {}
        self._sent_at = time.monotonic()
        try:
            self.ExecutionsAct(ctx=self.ctx)(**options)
            self._decision = self.ctx.vars.instance.to_serialized_data() or {}
        except KeyboardInterrupt:
            logger.warning("The decision on agent command '%s' was sent, so it may have taken effect. %s",
                           approval_id, self._see_status())
            raise
        except ServiceResponseError as ex:
            self._unanswered = str(ex)
        except HttpResponseError as ex:
            status = getattr(ex.response, "status_code", None)
            if status not in agent_api.GATEWAY_STATUSES:
                raise
            _, message, _ = agent_api.read_error(ex.response)
            self._unanswered = f"{status}: {message or 'no details'}"
        if self._unanswered:
            # The agent can get the decision before the gateway in front of it gives up, as for an agent command that
            # runs with the caller's permissions for longer than the gateway waits. So the agent command's status
            # tells whether the decision arrived.
            logger.warning("The agent didn't answer the decision on agent command '%s' (%s), so the CLI checks the "
                           "agent command's status instead.", approval_id, self._unanswered)
        self.post_operations()

    def post_operations(self):
        super().post_operations()
        target = (f"agent command '{_arg_value(self.ctx.args.approval_id)}' in thread "
                  f"'{_arg_value(self.ctx.args.thread_id)}'")
        # Without an answer, the agent may not have received the decision, so the messages don't say it was made.
        done = f"Sent the decision on {target}" if self._unanswered else f"{self.DONE} {target}"
        try:
            self._result = self._outcome()
        except KeyboardInterrupt:
            logger.warning("%s. %s", done, self._see_status())
            raise
        except Exception as ex:  # pylint: disable=broad-except
            agent_api.replace_message(
                ex, f"{done}, but checking on the agent command failed: {ex} {self._see_status()}")
            raise
        self._report(done)

    def _command_status(self):
        execution = self._call(
            _ApprovalShowCommand, thread_id=_arg_value(self.ctx.args.thread_id),
            approval_id=_arg_value(self.ctx.args.approval_id),
            execution_type=_arg_value(self.ctx.args.execution_type)) or {}
        if execution.get("status") != self._status_before:
            self._moved = True
        return execution

    def _not_received(self):
        """Whether the decision got no answer and the agent command's status hasn't changed since, so that the agent
        may not have received it."""
        return bool(self._unanswered) and not self._moved

    def _effect_unknown(self):
        """True while neither a read nor the agent's answer has settled the agent command's status: no read since the
        decision has given a status other than the one before it, and the agent's answer, if any, doesn't give that
        status either.

        After a decision without an answer, the agent may not have received it. After an answer, a read right after it
        might still give the status from before the decision, although no run saw that. An answer that gives that
        status itself, such as PendingAuthorization when the agent command didn't run with the caller's permissions,
        settles it, so there's nothing more to wait for."""
        return not self._moved and self._decision.get("status") != self._status_before

    def _outcome(self):
        """The agent command's status after the decision. While neither a read nor the agent's answer has settled it
        (see _effect_unknown), read it again, for up to NOT_STARTED_SECONDS."""
        start = time.monotonic()
        while True:
            execution = self._command_status()
            if not self._effect_unknown() or time.monotonic() - start >= NOT_STARTED_SECONDS:
                return execution
            time.sleep(WAIT_INTERVAL_SECONDS)

    def _report(self, done):  # pylint: disable=unused-argument
        """Fail when the agent may not have received the decision: it didn't answer, and the agent command's status
        still hadn't moved when the wait for it ended. Overrides call this first, then fail unless their own outcome
        holds, with an error that starts with done."""
        if self._not_received():
            raise CLIError(
                f"The agent didn't answer the decision on agent command '{_arg_value(self.ctx.args.approval_id)}' "
                f"({self._unanswered}), and the agent command's status, {self._result.get('status')}, hasn't changed "
                f"since, so the agent may not have received it. {self._see_status()}")

    def _output(self, *args, **kwargs):  # pylint: disable=unused-argument
        return self._result


class ApprovalApprove(_DecidesOnCommand, _AgentDataPlaneCommand, _GeneratedApprovalApprove):

    ACTION = "run"
    DONE = "Approved"
    # When the wait timed out before the agent command finished: how many seconds had passed since the decision was
    # sent. Otherwise None.
    _gave_up_after = None

    @classmethod
    def _build_arguments_schema(cls, *args, **kwargs):
        if cls._args_schema is not None:
            return cls._args_schema
        schema = super()._build_arguments_schema(*args, **kwargs)
        schema.yes = AAZBoolArg(
            options=["--yes", "-y"],
            help="Approve without asking first. An agent command waiting for authorization takes --use-my-permissions "
                 "instead; --yes alone doesn't approve it.",
        )
        schema.use_my_permissions = AAZBoolArg(
            options=["--use-my-permissions"],
            help="Approve an agent command waiting for authorization without asking first, with or without --yes; it "
                 "runs with your own permissions. It doesn't apply to an agent command that runs with the agent's "
                 "identity.",
        )
        return schema

    def _prepare(self, thread_id, execution):
        """Ask first unless --yes. An agent command waiting for authorization runs with the caller's own permissions,
        so find the scope it runs with, and ask first unless --use-my-permissions, which --yes doesn't replace."""
        text = str(execution.get("command") or "(the agent gave no text for it)")
        command = _shown(text)
        note = ("" if command == text
                else " The agent command contains invisible or control characters, shown as escapes.")
        yes = _arg_value(self.ctx.args.yes)
        use_my_permissions = _arg_value(self.ctx.args.use_my_permissions)
        if execution.get("status") != "PendingAuthorization":
            if use_my_permissions:
                logger.warning(
                    "--use-my-permissions applies only to an agent command waiting for authorization. Approving agent "
                    "command '%s' runs it with the agent's own identity.", execution.get("id"))
            if not yes:
                statement = (f"The agent is waiting for approval to run this agent command in thread '{thread_id}': "
                             f"{command}.{note} Approving runs it with the agent's own identity.")
                _ask(f"{statement} Approve it?", f"{statement} To approve it without the question, use --yes.")
            return
        # The scope of the token that the agent gets on the caller's behalf to run the agent command: a downstream
        # one, such as Azure Resource Manager's in the agent command's requiredScopes, not the agent API's own. The
        # CLI sends the scope, if any, that the agent's oboScope route gives, and the agent command's requiredScopes
        # when that's null. It was null in every live check, so whether and when the agent sets it is still to confirm
        # live.
        scope = (self._call(_ApprovalShowOboScope) or {}).get("scope") or execution.get("requiredScopes")
        if not scope:
            raise CLIError(
                f"The agent didn't name the permission that agent command '{execution.get('id')}' needs, so the "
                "CLI can't approve it with yours. Approve it in the SRE Agent portal.")
        self.ctx.args.x_sreagent_obo_scope = scope
        if use_my_permissions:
            return
        why = (f"Agent command '{execution.get('id')}' in thread '{thread_id}' would run with your own Azure "
               f"permissions, for {_shown(scope)}, because the agent's own identity can't run it.")
        if yes:
            raise RequiredArgumentMissingError(
                f"{why} --yes alone doesn't approve that: add --use-my-permissions, or leave out --yes to be asked "
                "first.")
        question = (f"The agent's own identity can't run this agent command in thread '{thread_id}': {command}.{note} "
                    f"Approving runs it once with your own Azure permissions, for {_shown(scope)}. Approve it?")
        _ask(question, f"{why} To approve it without the question, use --use-my-permissions.")

    def _cant_authorize(self, answer):
        """The error for an agent command that didn't run with the caller's permissions, as the service answered,
        such as for a scope list with one that the agent's app isn't allowed to ask for. Approving it again got the
        same answer in a lab run, so the error says that won't help."""
        thread_id = _arg_value(self.ctx.args.thread_id)
        approval_id = _arg_value(self.ctx.args.approval_id)
        return CLIError(
            f"The agent couldn't run agent command '{approval_id}' in thread '{thread_id}' with your permissions "
            f"({answer}): it needs permissions for {_shown(_arg_value(self.ctx.args.x_sreagent_obo_scope))} that the "
            "agent couldn't get with your sign-in, so approving it again won't help. Reject it with 'az sre approval "
            f"reject --thread-id {thread_id} --approval-id {approval_id}' with the same agent options, or give the "
            "agent's own identity the permission the agent command needs.")

    def _general_error(self, status, message, page):
        # With the scope header, the CLI takes a 401, or a 400 with Entra ID's AADSTS error, to mean that the agent
        # couldn't get the caller's permissions for that scope, not that the caller's sign-in failed: in the lab runs,
        # the requests before the decision, with the same token, succeeded.
        if self._with_your_permissions() and (status == 401 or (status == 400 and "AADSTS" in (message or ""))):
            return self._cant_authorize(f"{status}: {_shown((message or 'no details').split(' Trace ID:')[0])}")
        return super()._general_error(status, message, page)

    def _outcome(self):
        """Wait until the approved agent command is no longer Pending or Running, and return its status: Completed,
        Failed or Cancelled once it has finished, or PendingAuthorization when it waits for authorization.

        The wait times out when the agent command is still Pending NOT_STARTED_SECONDS after the decision's request
        ended, so it hasn't started, or once APPROVAL_TIMEOUT_SECONDS have passed since the decision was sent. A run
        with the caller's permissions can spend most of those on the decision's request, so this wait gets what's left.
        It then returns the last status read, and _report fails. While neither a read nor the agent's answer has
        settled the agent command's status (see _effect_unknown), the agent command counts as not started.

        Unlike reject, it reads the agent command's status even after an answer. In a live check, the answer to a run
        with the caller's permissions said Running, although the run had already finished. And an answer that says
        PendingAuthorization ends the wait at once: the agent command didn't run with the caller's permissions."""
        start = time.monotonic()
        deadline = self._sent_at + APPROVAL_TIMEOUT_SECONDS
        started = False
        self._gave_up_after = None
        progress = self.cli_ctx.get_progress_controller()
        progress.begin()
        try:
            while True:
                progress.add(message="Waiting for the agent command to run")
                execution = self._command_status()
                status = execution.get("status")
                if not self._effect_unknown():
                    if status == "Running":
                        started = True
                    elif status != "Pending":
                        return execution
                now = time.monotonic()
                if now >= (deadline if started else min(start + NOT_STARTED_SECONDS, deadline)):
                    self._gave_up_after = round(now - self._sent_at)
                    return execution
                time.sleep(WAIT_INTERVAL_SECONDS)
        finally:
            progress.end()

    def _report(self, done):
        """Fail unless the agent command completed, so that approve exits with code 0 only then. Each error names the
        agent command's status, and adds what fits it:
        - after a decision without an answer, when the status didn't move: _DecidesOnCommand._report's error;
        - when the wait timed out: the last status read, and whether the agent command had started;
        - PendingAuthorization after a run with the agent's identity: how to approve it with the caller's permissions,
          as 'thread wait' says how to answer the agent;
        - PendingAuthorization after a run with the caller's permissions: why approving it again can't work;
        - any other status, such as Failed or Cancelled: the agent command's error, when it has one."""
        execution = self._result
        status = execution.get("status")
        super()._report(done)
        if self._gave_up_after:
            started = ", so it hasn't started" if status == "Pending" else ""
            raise CLIError(f"{done}, but the agent command was still {status} after {self._gave_up_after} "
                           f"seconds{started}. {self._see_status()}")
        if status == "PendingAuthorization":
            if self._with_your_permissions():
                reason = self._decision.get("reason")
                raise self._cant_authorize(f"PendingAuthorization: {_shown(reason)}" if reason else status)
            scopes = execution.get("requiredScopes")
            for_scopes = f", for {_shown(scopes)}" if scopes else ""
            raise CLIError(
                f"{done}, but the agent's own identity couldn't run it, so it waits for authorization "
                "(PendingAuthorization). Approving it with --use-my-permissions runs it once with your own Azure "
                f"permissions{for_scopes}: 'az sre approval approve --thread-id {_arg_value(self.ctx.args.thread_id)} "
                f"--approval-id {_arg_value(self.ctx.args.approval_id)} --use-my-permissions' with the same agent "
                "options.")
        if status != "Completed":
            error = _shown_lines(str(execution.get("error") or "").strip())
            reason = f": {error}" if error else ""
            raise CLIError(f"{done}, but the agent command ended with status {status}{reason}"
                           f"{'' if reason.endswith('.') else '.'} {self._see_status()}")


@register_command("sre approval reject", is_preview=True)
class ApprovalReject(_DecidesOnCommand, _AgentDataPlaneCommand, _GeneratedApprovalApprove):
    __doc__ = f"""Reject an agent command.

    The agent doesn't run the agent command, and goes on with the thread without it. Rejecting doesn't ask first. It exits with code 0 only when the rejection takes effect: the agent command's status is then Cancelled, so the agent won't run it. It takes that status from the agent's answer to the rejection, and prints the answer. Only when the answer has no status, or no answer comes, does it read the agent command's status, and print that instead. With any other status, it exits with an error that names the status.
    {ADMIN_ROLE_HELP}

    :example: Reject an agent command waiting for approval
        az sre approval reject -g myrg --agent-name myagent --thread-id <thread-id> --approval-id <approval-id>
    """

    ACTION = "cancel"
    DONE = "Rejected"

    def _outcome(self):
        """The agent command's status after the rejection, from the agent's answer to it. The answer gives the new
        status, such as Cancelled, so a later read that lags behind it can't fail a rejection that took effect.
        Without a status in the answer, or without an answer, read the agent command's status instead."""
        if (self._decision or {}).get("status"):
            return self._decision
        return super()._outcome()

    def _report(self, done):
        """Fail unless the rejection took effect: the agent command's status is then Cancelled, so the agent won't run
        it."""
        super()._report(done)
        status = self._result.get("status")
        if status != "Cancelled":
            raise CLIError(f"{done}, but the agent command's status is {status}, not Cancelled, so the rejection "
                           f"hasn't taken effect. {self._see_status()}")


# The fields of a document in the agent's memory, as a small text file's whole document shows them.
SEARCH_DOCUMENT_FIELDS = ("Id", "Title", "Type", "Filter", "Contents", "DerivedTypeName")
# Where Contents start in the first piece of a longer text file's document, and how the document's last piece ends.
_DOCUMENT_CONTENTS = ',"Contents":"'
_DOCUMENT_END = re.compile(r'","DerivedTypeName":("(?:[^"\\]|\\.)*")\}\s*$')


def _json_text(text):
    """A piece of a JSON string's text with its escapes read, or the text as it is if it isn't one."""
    try:
        return json.loads(f'"{text}"')
    except ValueError:
        return text


def _search_match(match):
    """A search match as a document in the agent's memory, with the fields it doesn't hold null.

    A small text file's match is its whole stored JSON document. A longer text file's matches are pieces of that
    JSON's text: the first holds the document's Id, Title, Type and Filter, the last its DerivedTypeName, and each a
    piece of its Contents. A PDF or Office file's matches are pieces of its text.
    """
    if not isinstance(match, str):
        return match
    try:
        value = json.loads(match)
    except ValueError:
        value = None
    if isinstance(value, dict):
        return value
    document = dict.fromkeys(SEARCH_DOCUMENT_FIELDS)
    text = match
    if text.startswith('{"Id":') and _DOCUMENT_CONTENTS in text:
        head, rest = text.split(_DOCUMENT_CONTENTS, 1)
        try:
            fields = json.loads(head + "}")
        except ValueError:
            fields = None
        if isinstance(fields, dict):
            document.update(fields)
            text = rest
    end = _DOCUMENT_END.search(text)
    if end:
        document["DerivedTypeName"] = json.loads(end.group(1))
        text = text[:end.start()]
    document["Contents"] = _json_text(text)
    return document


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


class _KnowledgeListMemoryFiles(_AgentDataPlaneCommand, _GeneratedKnowledgeListMemoryFiles):
    """Not registered: custom.py's 'knowledge list' runs it, through knowledge_files_by_source, for the index state of
    its knowledge sources. It reads every page, and sends each request once, since 'knowledge list' lists the sources
    without their files when it fails."""

    ROLES = MEMORY_READ_ROLES
    _files = None

    def _execute_operations(self):
        self.pre_operations()
        self._files, tokens = [], set()
        while True:
            self.AgentMemoryListFiles(ctx=self.ctx)(retry=False)
            page = self.ctx.vars.instance.to_serialized_data() or {}
            self._files.extend(file for file in page.get("files") or [] if isinstance(file, dict))
            token = page.get("continuationToken")
            # A token the service gave before would read the same pages again, without end.
            if not token or token in tokens:
                break
            tokens.add(token)
            self.ctx.args.continuation_token = token
        self.post_operations()

    def _output(self, *args, **kwargs):
        return self._files


def _knowledge_source(file_name, names):
    """Which of the knowledge sources' names, in lower case, file_name is the file of. The service adds an extension
    even to a name that has a dot, as in knowledge_notes.md.bin for source notes.md, so the longest name followed by
    a dot wins: knowledge_notes.md is then source notes's, not notes.md's. A name with nothing after it counts only
    when no name is followed by a dot. None if no name fits."""
    if not file_name.startswith(_KNOWLEDGE_FILE_PREFIX):
        return None
    rest = file_name[len(_KNOWLEDGE_FILE_PREFIX):].lower()
    followed = [name for name in names if rest.startswith(name + ".")]
    if followed:
        return max(followed, key=len)
    return rest if rest in names else None


def knowledge_files_by_source(cli_ctx, subscription, resource_group, agent_name, names):
    """The files 'knowledge create' made in the agent's memory for the knowledge sources with these names, by the
    name in lower case, for custom.py's 'knowledge list', which lists the sources through Azure Resource Manager. None
    if the agent's API doesn't list them, as while the agent is stopped or for a role that can't read its memory: the
    error goes to the debug log, and 'knowledge list' lists the sources without their files."""
    # Names in Azure Resource Manager ignore case.
    names = {str(name).lower() for name in names if name}
    try:
        files = _KnowledgeListMemoryFiles(cli_ctx=cli_ctx)(command_args={
            "subscription": subscription, "resource_group": resource_group, "agent_name": agent_name,
            "prefix": _KNOWLEDGE_FILE_PREFIX})
    except Exception as ex:  # pylint: disable=broad-except
        logger.debug("Listing the knowledge sources without their files in the agent's memory: %s", ex)
        return None
    by_source = {}
    for file in files:
        source = _knowledge_source(str(file.get("name") or ""), names)
        if source:
            by_source.setdefault(source, []).append(file)
    return by_source


class _ScheduledTaskListIds(_AgentDataPlaneCommand, _GeneratedScheduledTaskListIds):
    """Not registered: the CLI commands that take a scheduled task's --name run it to find the task's ID."""


class _ScheduledTaskByName:
    """For the CLI commands that take a scheduled task's --name, as the other scheduled-task CLI commands do. The
    agent's API takes the task's ID instead, so this finds the task with that name, or with --name as its ID.

    Put it before _AgentDataPlaneCommand in the bases, so that its ROLES replaces _AgentDataPlaneCommand's. Its
    _build_arguments_schema calls super(), and its pre_operations calls super() first, so that the agent's endpoint
    is found and checked before it looks up the task."""

    ROLES = SCHEDULED_TASK_ROLES

    @classmethod
    def _build_arguments_schema(cls, *args, **kwargs):
        if cls._args_schema is not None:
            return cls._args_schema
        schema = super()._build_arguments_schema(*args, **kwargs)
        schema.task_id._registered = False
        schema.task_id._required = False
        schema.name = AAZStrArg(options=["--name", "-n"], help="The task's name, or its ID.", required=True)
        return schema

    def pre_operations(self):
        super().pre_operations()
        name = _arg_value(self.ctx.args.name)
        tasks = [task for task in self._call(_ScheduledTaskListIds) or [] if isinstance(task, dict)]
        # The name in its own case first, which picks one task even when another has the name in another case. Then
        # the name ignoring case, as Azure Resource Manager, which the other scheduled-task CLI commands use, does; then
        # the task's ID.
        matches = ([task for task in tasks if task.get("name") == name]
                   or [task for task in tasks if str(task.get("name") or "").lower() == name.lower()]
                   or [task for task in tasks if str(task.get("id") or "").lower() == name.lower()])
        if not matches:
            raise ResourceNotFoundError(
                f"Scheduled task '{name}' wasn't found on the agent. " + self._hint(
                    "List its scheduled tasks with 'az sre automation scheduled-task list'.",
                    "Check the name with the agent's owner."))
        if len(matches) > 1:
            ids = ", ".join(str(task.get("id")) for task in matches)
            raise CLIError(
                f"The agent has {len(matches)} scheduled tasks named '{name}', so the CLI can't tell which one you "
                f"mean. Pass the ID of the one you mean as --name: {ids}.")
        self.ctx.args.task_id = matches[0].get("id")


class ScheduledTaskRun(_NotIdempotent, _ScheduledTaskByName, _AgentDataPlaneCommand, _GeneratedScheduledTaskRun):

    REQUEST = "runs the task"
    MAY_HAVE = "the run may or may not have started"
    CHECK = "'az sre automation scheduled-task list-runs' with the same --name and agent options"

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
        CLI command's own options, so this sends the connector's definition as the agent returned it."""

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
                "the CLI command with --debug to see the agent's whole log.")

    def _not_found(self, message):
        return ResourceNotFoundError(f"Connector '{_arg_value(self.ctx.args.name)}' wasn't found on the agent.")


class ConnectorShowStatus(_AgentDataPlaneCommand, _GeneratedConnectorShowStatus):

    ROLES = CONNECTOR_READ_ROLES

    def pre_operations(self):
        _check_connector_name(_arg_value(self.ctx.args.name))
        super().pre_operations()

    def _not_found(self, message):
        # The agent answers 404 both for a name it doesn't have and for a knowledge source.
        name = _arg_value(self.ctx.args.name)
        if not self._is_knowledge_source(name):
            return ResourceNotFoundError(f"Connector '{name}' wasn't found on the agent.")
        return InvalidArgumentValueError(
            f"'{name}' is a knowledge source, and knowledge sources have no status. 'az sre knowledge show-status' "
            "shows the agent's indexer" + self._hint(
                ", and 'az sre knowledge list' whether each knowledge source's file is indexed.", "."))

    def _is_knowledge_source(self, name):
        """Whether the agent's API defines a knowledge source of this name. Any error reads as no, so that it doesn't
        replace the not-found error."""
        try:
            definition = self._call(_ConnectorShowDefinition, connector_name=name)
        except Exception:  # pylint: disable=broad-except
            return False
        properties = definition.get("properties") if isinstance(definition, dict) else None
        return isinstance(properties, dict) and _is_knowledge_type(properties.get("dataConnectorType"))
