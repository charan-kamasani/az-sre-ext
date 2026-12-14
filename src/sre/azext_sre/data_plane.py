# --------------------------------------------------------------------------------------------
# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License. See License.txt in the project root for license information.
#
# Overrides for the agent data-plane CLI commands, generated from the
# provisional TypeSpec under specification/app/data-plane (via its Swagger).
# The generated CLI commands under aaz/latest/sre/thread, incident and
# approval, and the data-plane CLI commands in the knowledge, automation
# scheduled-task, connector and response-plan groups, build every request;
# this module adds what the Swagger can't express:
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
#     a missing thread, stdin at its end taken as no terminal by the
#     question 'thread delete' asks, the run state 'thread show' adds, the
#     hook 'thread hook enable' and 'disable' print, and the file
#     'thread download-file' saves from the link in the agent's reply;
#   - the warning that 'thread list' and 'incident list' give when there are
#     more items than --top;
#   - 'incident list', 'show' and 'count' on the thread routes, with
#     --status and --title-contains sent as a filter, and the lookup of
#     'incident show' by an Azure Monitor alert's ID;
#   - 'approval list' and 'show', for agent commands and tool approvals; the
#     question, the scope for a run with the caller's permissions and the
#     wait for the agent command that 'approval approve' needs; and what
#     'approve' and 'reject' both need: the agent command or tool approval,
#     found in its thread's messages, the signed-in user's object ID, and a
#     status check, which 'reject' skips when the agent's answer gives the
#     status;
#   - 'knowledge search --top' and its matches as documents, the indexer in
#     'knowledge show-status', every page of 'knowledge file list', the files
#     in the agent's memory that custom.py's 'knowledge list' adds to its
#     knowledge sources, the scheduled task's ID that 'run' and 'list-runs'
#     look up by --name, the connector names 'connector test' and
#     'show-status' refuse before anything is sent, the connector definition
#     'connector test' sends and the failed test it reports, the knowledge
#     source 'connector show-status' finds no status for, and the query
#     'response-plan preview' sends for a saved plan or its own options.
# Classes without @register_command keep the generated CLI command's name,
# help, examples and preview flag, which scripts/generate_sre_extension.py
# sets. commands.py registers the CLI commands defined here like those in
# custom.py.
# --------------------------------------------------------------------------------------------

# pylint: disable=protected-access,too-few-public-methods,too-many-lines

import json
import os
import re
import secrets
import time
from urllib.parse import quote, unquote, urlparse

from azure.cli.core.aaz import (
    AAZBoolArg, AAZHttpOperation, AAZIntArg, AAZIntArgFormat, AAZListArg, AAZStrArg, AAZStrArgFormat, AAZUuidArg,
    has_value, register_client, register_command)
from azure.cli.core.aaz.exceptions import AAZInvalidArgValueError, AAZUnknownFieldError
from azure.cli.core.azclierror import (
    AzureInternalError, CLIError, FileOperationError, InvalidArgumentValueError, MutuallyExclusiveArgumentError,
    NoTTYError, RequiredArgumentMissingError, ResourceNotFoundError)
from azure.core.exceptions import HttpResponseError, ServiceResponseError
from knack import prompting
from knack.log import get_logger

from . import agent_api
from .aaz.latest._clients import AAZMicrosoftAppDataPlaneClient
from .aaz.latest.sre.approval import Approve as _GeneratedApprovalApprove
from .aaz.latest.sre.approval import Decide as _GeneratedApprovalDecide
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
from .aaz.latest.sre.knowledge import Reindex as _GeneratedKnowledgeReindex
from .aaz.latest.sre.knowledge import Search as _GeneratedKnowledgeSearch
from .aaz.latest.sre.knowledge import ShowIndexerStatus as _GeneratedKnowledgeShowIndexerStatus
from .aaz.latest.sre.knowledge import ShowStatus as _GeneratedKnowledgeShowStatus
from .aaz.latest.sre.knowledge.file import Delete as _GeneratedKnowledgeFileDelete
from .aaz.latest.sre.knowledge.file import List as _GeneratedKnowledgeFileList
from .aaz.latest.sre.live_report import Download as _GeneratedLiveReportDownload
from .aaz.latest.sre.live_report import List as _GeneratedLiveReportList
from .aaz.latest.sre.live_report import ListVersions as _GeneratedLiveReportListVersions
from .aaz.latest.sre.live_report import Show as _GeneratedLiveReportShow
from .aaz.latest.sre.response_plan import Preview as _GeneratedResponsePlanPreview
from .aaz.latest.sre.response_plan import ShowFilter as _GeneratedResponsePlanShowFilter
from .aaz.latest.sre.thread import Cancel as _GeneratedThreadCancel
from .aaz.latest.sre.thread import Create as _GeneratedThreadCreate
from .aaz.latest.sre.thread import Delete as _GeneratedThreadDelete
from .aaz.latest.sre.thread import DownloadFile as _GeneratedThreadDownloadFile
from .aaz.latest.sre.thread import List as _GeneratedThreadList
from .aaz.latest.sre.thread import ListMessages as _GeneratedThreadListMessages
from .aaz.latest.sre.thread import ListNeedsAttention as _GeneratedThreadListNeedsAttention
from .aaz.latest.sre.thread import Rename as _GeneratedThreadRename
from .aaz.latest.sre.thread import Send as _GeneratedThreadSend
from .aaz.latest.sre.thread import Show as _GeneratedThreadShow
from .aaz.latest.sre.thread import ShowSubagent as _GeneratedThreadShowSubagent
from .aaz.latest.sre.thread import Update as _GeneratedThreadUpdate
from .aaz.latest.sre.thread.hook import Disable as _GeneratedThreadHookDisable
from .aaz.latest.sre.thread.hook import Enable as _GeneratedThreadHookEnable
from .aaz.latest.sre.thread.hook import List as _GeneratedThreadHookList
from .custom import (
    RESPONSE_PLAN_LIST_CRITERIA, RESPONSE_PLAN_TEXT_CRITERIA, _add_response_plan_match_args, _agent_endpoint_origin,
    _arg_value, _check_agent_target, _check_connector_name, _is_azuresre_https_url, _is_knowledge_type,
    _require_route_segment, _token_object_id, _validate_agent_url)
from .data_plane_text import (
    APPROVAL_TIMEOUT_SECONDS, CANCEL_SECONDS, DEFAULT_THREAD_ORDER, KNOWLEDGE_FILE_DELETE_WARNING, NOT_STARTED_SECONDS,
    REPLY_GRACE_SECONDS, TEXT_VALUES_NOTE, THREAD_DELETE_WARNING, THREAD_FILTER_FIELDS, TOOL_DECISION_USER_HELP)
from .roles import (
    ADMIN_ROLE_HELP, ADMIN_ROLES, CONNECTOR_READ_ROLES, CONNECTOR_WRITE_ROLES, LIVE_REPORT_ROLES, MEMORY_READ_ROLES,
    READ_ROLE_HELP, READ_ROLES, SCHEDULED_TASK_ROLES, WRITE_ROLES)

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
# 'response-plan preview': how many days back it looks, as the portal's preview does by default, and how many
# incidents it lists. The query takes up to 5,000 incidents a page, and the CLI command asks for one more than --top.
PREVIEW_DAYS = 7
PREVIEW_TOP = 50
MAX_PREVIEW_TOP = 4999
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
# The message field that holds a tool approval: a tool call the agent waits to make, such as an Azure CLI write under
# a permission rule that says ask.
_TOOL_APPROVAL_FIELD = "approval"
# Message fields that hold what can wait for a decision.
_DECISION_FIELDS = (*_EXECUTION_FIELDS, _TOOL_APPROVAL_FIELD)
# An agent command's or tool approval's statuses while it waits for a decision.
_WAITING_STATUSES = ("Pending", "PendingAuthorization")
# How long 'approval approve' and 'reject' wait for a tool approval's record to show the decision, counted from the end
# of the decision's request. approve's wait ends sooner if its whole wait, APPROVAL_TIMEOUT_SECONDS from sending the
# decision, ends first (see _DecidesOnCommand._wait_ends).
DECISION_SECONDS = 30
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
    quietly. An operation whose answer can be a web page, such as a file the agent made, sets SERVES_WEB_PAGES, which
    skips the check for the agent web app's page."""

    CLIENT_TYPE = AGENT_API_CLIENT

    @staticmethod
    def serialize_url_param(name, value, required=True, skip_quote=False, **kwargs):
        """Refuse a value for the route's path that would change the route, for every route on the agent's API, before
        the request is built (see _require_route_segment). The CLI commands that take a name in a route check it
        first, before the endpoint lookup, with what the name is; this also covers the others. The error names the
        option the value came from. A value sent unquoted, such as a file's path in a thread, may hold slashes, so
        each segment between them is checked instead."""
        raw = value.to_serialized_data() if hasattr(value, "to_serialized_data") else value
        if raw is not None and has_value(raw):
            options = getattr(getattr(value, "_schema", None), "_options", None)
            what = f"value for {max(options, key=len)}" if options else f"value for {name}"
            for segment in (str(raw).split("/") if skip_quote else (str(raw),)):
                _require_route_segment(segment, what)
        return AAZHttpOperation.serialize_url_param(name, value, required=required, skip_quote=skip_quote, **kwargs)

    def __call__(self, *args, retry=True, **kwargs):
        options = {
            **kwargs,
            # azure-core removes the token from a request redirected to another host, but in older releases, such as
            # the 1.35.1 that Azure CLI 2.81 bundles, a retry of that request gets it back.
            "permit_redirects": False,
            # azure-core would send a 500, which the agent's API answers bad OData with, again, and a POST after a
            # 500, 503 or 504, which could start the agent twice. agent_api.send applies the shared rules instead.
            "retry_status": 0,
        }
        if not getattr(self, "SERVES_WEB_PAGES", False):
            options["raw_response_hook"] = _reject_web_page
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

    _state = None

    def post_operations(self):
        super().post_operations()
        # The thread has no run state; the list of its messages has it.
        self._state = self._call(_ThreadRunState, thread_id=_arg_value(self.ctx.args.thread_id))["state"]

    def _output(self, *args, **kwargs):
        thread = super()._output(*args, **kwargs)
        if isinstance(thread, dict) and thread.get("state") is None:
            thread["state"] = self._state
        return thread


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
    """The text of the agent's answer in the message: "" for its reasoning, its notes on the way, its steps with
    tools, and the card of a tool approval, and the rest without the data for the portal, such as a chart's. A tool
    approval's card says only "Approval Request for Processing Azure SRE Agent Request"; the warnings and 'approval
    list' say what it waits for."""
    if str(message.get("messageType") or "").lower() in _NOT_ANSWER_TYPES:
        return ""
    if any(message.get(field) for field in (*_TOOL_STEP_FIELDS, _TOOL_APPROVAL_FIELD)):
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


def _tool_call_text(approval):
    """What a tool approval lets the agent do: its command field, such as an Azure CLI write's, or else its tool and
    parameters, or None when the record names neither."""
    command = approval.get("command")
    if isinstance(command, str) and command.strip():
        return command
    display = approval.get("display") if isinstance(approval.get("display"), dict) else {}
    tool = display.get("toolName")
    parameters = [parameter for parameter in display.get("parameters") or []
                  if isinstance(parameter, dict) and parameter.get("name")]
    if not tool and not parameters:
        return None
    values = ", ".join(f"{parameter['name']}={parameter.get('value')}" for parameter in parameters)
    return f"{tool or 'tool'}({values})"


def _decision_text(field, record):
    """What an agent command or tool approval waits to do, as a question, a warning or 'approval list' shows it."""
    if field == _TOOL_APPROVAL_FIELD:
        return _tool_call_text(record) or "a tool call"
    return record.get("command") or field


def _pending_decisions(messages):
    """(message field, record) for each agent command and tool approval in the messages that waits for a decision, in
    the messages' order."""
    for message in messages:
        for field in _DECISION_FIELDS:
            record = message.get(field)
            if isinstance(record, dict) and record.get("status") in _WAITING_STATUSES:
                yield field, record


def _pending_commands(messages, status):
    """(text, ID) of each agent command and tool call in the messages that waits with this status, Pending or
    PendingAuthorization: its text as a question or a warning shows it, and the ID that 'az sre approval approve' and
    'reject' take as --approval-id. Each once, sorted."""
    return sorted({(_shown(_decision_text(field, record)), _shown(record.get("id") or ""))
                   for field, record in _pending_decisions(messages) if record.get("status") == status})


def _started_command(messages, approval):
    """(message field, ID) of the agent command that the agent started for an approved tool call with a command
    field, or None if the messages have none. It's the first agent command after the tool approval with the same
    command field, and with its agentContextId when both have one.

    That's a best guess: nothing links them. In the live checks, the tool approval's toolCallId, orchestrationId and
    consumedTimestamp were null, and the agent command's originalFunctionCall named only its own call. An agent command
    with the same text that the agent ran after the approval for another reason, before the one it started for the
    call, would be taken for it."""
    after = False
    for message in messages:
        record = message.get(_TOOL_APPROVAL_FIELD)
        if isinstance(record, dict) and str(record.get("id")).lower() == str(approval.get("id")).lower():
            after = True
            continue
        for field in _EXECUTION_FIELDS if after else ():
            execution = message.get(field)
            if (isinstance(execution, dict) and execution.get("id")
                    and execution.get("command") == approval.get("command")
                    and (not execution.get("agentContextId") or not approval.get("agentContextId")
                         or execution["agentContextId"] == approval["agentContextId"])):
                return field, execution["id"]
    return None


def _one_per_line(pending):
    """Each agent command or tool call that _pending_commands gives on a line of its own, with its approval ID, so
    that several don't read as one shell line."""
    return "".join(f"\n  {text}" + (f" (approval ID {approval_id})" if approval_id else "")
                   for text, approval_id in pending)


def _waits_for(thread_id, messages):
    """What a thread in state PendingApproval waits for, from its messages: (sentence, hint) for the agent commands and
    tool calls waiting for approval, and for those waiting for authorization, which the agent's own identity couldn't
    run. The sentence lists each on a line of its own. The hint says how to decide them, for the warning that 'thread
    wait' gives, in the plural when several wait."""
    approval = _pending_commands(messages, "Pending")
    if approval:
        if len(approval) == 1:
            yield (f"The agent is waiting for an approval on thread '{thread_id}' before it runs:"
                   + _one_per_line(approval),
                   "'az sre approval approve' or 'reject' with --thread-id and its --approval-id decides it.")
        else:
            yield (f"The agent is waiting for approvals on thread '{thread_id}' before it runs:"
                   + _one_per_line(approval),
                   "'az sre approval approve' or 'reject' with --thread-id and one's --approval-id decides that one.")
    authorization = _pending_commands(messages, "PendingAuthorization")
    if authorization:
        sentence = f"The agent is waiting on thread '{thread_id}' for authorization to run:" + _one_per_line(
            authorization)
        if len(authorization) == 1:
            yield (sentence,
                   "The agent's own identity couldn't run it, so 'az sre approval approve --use-my-permissions' with "
                   "its --approval-id runs it once with your own Azure permissions; 'az sre approval reject' rejects "
                   "it.")
        else:
            yield (sentence,
                   "The agent's own identity couldn't run them, so 'az sre approval approve --use-my-permissions' with "
                   "one's --approval-id runs that one once with your own Azure permissions; 'az sre approval reject' "
                   "rejects one.")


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
                # An agent command or tool call waiting for a decision, or an agent command that runs, may be anywhere
                # in the thread, as 'thread send' and 'approval list' look for it, although the runs saw them only after
                # the last user message. So while the thread reads PendingApproval, read all of it, though a long thread
                # only once (see _whole_thread). The reply still starts after the last user message or trigger's prompt.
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
            for sentence, hint in waits:
                logger.warning("%s\n%s", sentence, hint)
            if not waits:
                logger.warning(
                    "The agent is waiting for an approval on thread '%s', but no agent command or tool call in its "
                    "messages waits for one. Approve or reject that approval in the SRE Agent portal.", thread_id)
        if state == "Waiting":
            questions = "; ".join(dict.fromkeys(_pending_questions(replies)))
            asked = f": {questions}" if questions else ""
            # A question without options already ends its sentence with its question mark. The answer goes in quotes,
            # so that one with spaces or a semicolon stays one value.
            logger.warning(
                "The agent is waiting for your answer on thread '%s'%s%s Answer with 'az sre thread send --thread-id "
                "%s --message \"<answer>\"' with the same agent options.",
                thread_id, asked, "" if asked.endswith(("?", ".", "!")) else ".", thread_id)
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
            found = self._call(_ThreadShowSubagent, subagent=subagent)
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
        name = _arg_value(self.ctx.args.subagent)
        return InvalidArgumentValueError(
            f"Subagent '{name}' doesn't exist on the agent. " + self._hint(
                "List its subagents with 'az sre subagent list', or leave out --subagent to use the main agent.",
                "Check the name with the agent's owner, or leave out --subagent to use the main agent."))


class _ThreadState(_AgentDataPlaneCommand, _MessagePages, _GeneratedThreadListMessages):
    """Not registered: a thread's state and, while it waits for an approval, its messages. 'thread send' runs it to
    name the agent commands and tool calls its message would cancel. 'approval list' runs _ThreadStateAndMessages to
    list them. Like 'thread wait', both look for them in every message, not only since the last user message. An
    agent command or tool approval with status Pending or PendingAuthorization may wait for a decision anywhere in the
    thread, although the runs saw them only after the last user message, and 'approval approve' and 'reject' find one
    in any message. 'thread cancel' runs it too, to see whether the agent stopped. 'thread show' runs _ThreadRunState
    for the state alone."""

    AZ_NAME = None
    _result = None

    def _reads_messages(self, state):
        """Whether to read the messages, for the thread's state."""
        return state == "PendingApproval"

    def _execute_operations(self):
        self.pre_operations()
        _, state = self._messages_page(0, 0)
        self._result = {"state": state, "messages": self._list_messages() if self._reads_messages(state) else []}
        self.post_operations()

    def _output(self, *args, **kwargs):
        return self._result


class _ThreadStateAndMessages(_ThreadState):
    """Not registered: a thread's state and its messages, whatever the state, for 'approval list'."""

    def _reads_messages(self, state):
        return True


class _ThreadRunState(_ThreadState):
    """Not registered: a thread's state without its messages, for 'thread show'."""

    def _reads_messages(self, state):
        return False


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

    def _output(self, *args, **kwargs):
        result = super()._output(*args, **kwargs)
        if self._reply is None and isinstance(result, dict):
            # With --no-wait: the new thread as the service returned it, with its ID also as threadId, the name that
            # 'thread send --no-wait' and the reply give it.
            result = {"threadId": result.get("id"), **result}
        return result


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
        # Each sentence lists what waits on lines of its own, so the rest starts on a line of its own too.
        waiting = "\n".join(sentence for sentence, _ in _waits_for(thread_id, messages))
        statement = ((f"{waiting}\n" if waiting else f"The agent is waiting for an approval on thread '{thread_id}'. ")
                     + "Sending a message cancels the pending approvals and the agent commands waiting on them, and "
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


class _NotEchoedLength(AAZStrArgFormat):
    """AAZStrArgFormat for text that can be long, such as a thread's title. For a value that's too long, AAZ's own
    error quotes all of it, as a lab run saw for a 501-character title. This error gives its length instead."""

    def __call__(self, ctx, value):
        data = value._data
        if isinstance(data, str) and self._max_length is not None and len(data) > self._max_length:
            raise AAZInvalidArgValueError(
                f"It's {len(data)} characters long, and the agent takes up to {self._max_length}.")
        return super().__call__(ctx, value)


class ThreadRename(_AgentDataPlaneCommand, _GeneratedThreadRename):

    ROLES = WRITE_ROLES

    @classmethod
    def _build_arguments_schema(cls, *args, **kwargs):
        if cls._args_schema is not None:
            return cls._args_schema
        schema = super()._build_arguments_schema(*args, **kwargs)
        schema.title._fmt = _NotEchoedLength(max_length=schema.title._fmt._max_length)
        return schema

    def post_operations(self):
        super().post_operations()
        # The service answers a rename of a thread that doesn't exist with 204 and no thread, and changes nothing.
        if _optional_arg(self.ctx.vars, "instance") is None:
            raise self._not_found(None)


def _asks_first(question, refusal, names=()):
    """The confirmation of a CLI command with a question that --yes skips, such as a delete, for its AZ_CONFIRMATION:
    knack calls it with the CLI command's arguments before the CLI command runs, unless --yes is given. It asks
    question, the generated one, with _ask, so that without a terminal the error says what it was about, refusal. True
    for yes; _ask fails otherwise.

    names are the arguments whose values fill the {placeholders} of question and refusal, such as the name of the file
    a delete removes. knack asks before the CLI command runs, so the values come from what Azure CLI parsed."""

    def ask(command_args):
        values = {name: _parsed_value(command_args, name) for name in names}
        _ask(question.format(**values), refusal.format(**values))
        return True
    return ask


def _parsed_value(command_args, dest):
    """An argument's value as Azure CLI parsed it, before the CLI command runs. AAZ keeps the value as operations that
    build it, which it applies to the CLI command's arguments only when the CLI command runs."""
    operations = command_args.get(dest)
    value = {}
    operations.apply(value, dest)
    return value[dest]


class ThreadDelete(_AgentDataPlaneCommand, _GeneratedThreadDelete):

    ROLES = ADMIN_ROLES
    # knack takes a confirmation that's a bool, a string or a callable.
    AZ_CONFIRMATION = staticmethod(_asks_first(
        _GeneratedThreadDelete.AZ_CONFIRMATION, f"{THREAD_DELETE_WARNING} To delete the thread anyway, use --yes.",
        ("thread_id",)))


class ThreadUpdate(_AgentDataPlaneCommand, _GeneratedThreadUpdate):

    ROLES = WRITE_ROLES


class ThreadHookList(_AgentDataPlaneCommand, _GeneratedThreadHookList):

    def _output(self, *args, **kwargs):
        # The service wraps the list: {"hooks": [...]}.
        hooks = (super()._output(*args, **kwargs) or {}).get("hooks")
        return hooks if isinstance(hooks, list) else []


class _TogglesHook:
    """What 'thread hook enable' and 'disable' share. They print the hook as 'thread hook list' lists it after the
    change, rather than the service's message. A 404 for an unknown hook names the hook.

    Put it before _AgentDataPlaneCommand in the bases, so that its ROLES and _not_found replace
    _AgentDataPlaneCommand's. Its hooks call super(), so the hooks of the classes after it still run."""

    ROLES = WRITE_ROLES
    _hook = None

    def pre_operations(self):
        _require_route_segment(_arg_value(self.ctx.args.name), "hook name")
        super().pre_operations()

    def post_operations(self):
        super().post_operations()
        name = _arg_value(self.ctx.args.name)
        hooks = self._call(ThreadHookList, thread_id=_arg_value(self.ctx.args.thread_id))
        # The service ignores the case of the name.
        matches = [hook for hook in hooks if str(hook.get("name") or "").lower() == name.lower()]
        self._hook = matches[0] if matches else None

    def _output(self, *args, **kwargs):
        return self._hook if self._hook is not None else super()._output(*args, **kwargs)

    def _not_found(self, message):
        # An unknown hook gets {"error": "Hook '<name>' not found."}, and a missing thread problem details.
        if message and message.lower().startswith("hook "):
            thread_id = _arg_value(self.ctx.args.thread_id)
            return ResourceNotFoundError(
                f"Hook '{_arg_value(self.ctx.args.name)}' wasn't found on the agent. 'az sre thread hook list "
                f"--thread-id {thread_id}' with the same agent options lists the hooks that apply to the thread.")
        return super()._not_found(message)


class ThreadHookEnable(_TogglesHook, _AgentDataPlaneCommand, _GeneratedThreadHookEnable):
    pass


class ThreadHookDisable(_TogglesHook, _AgentDataPlaneCommand, _GeneratedThreadHookDisable):
    pass


# Where the links in the agent's replies point to a file it made: /api/files/<path>.
_FILES_ROUTE = "/api/files/"


def _thread_file_path(thread_id, name):
    """The path after /api/files/<thread-id>/ for a file the agent made in a thread, with each segment quoted for the
    URL, from the file's name, its path in the thread, or the link to it in the agent's reply.

    The reply links a file as /api/files/<path>, such as /api/files/tmp/ThreadFiles/<thread-id>/<file>, which the
    service answers with 400; the path works after the thread's ID, with its slashes unescaped. A link, which can be a
    whole URL, is unquoted first, and its query left out. A link that already starts with the thread's ID is taken
    as it is. A path that names another thread, first or after tmp/ThreadFiles/, is refused, with the --thread-id
    that reads it."""
    text = name.strip()
    link = text.lower().startswith(("https://", "http://", _FILES_ROUTE))
    if text.lower().startswith(("https://", "http://")):
        text = urlparse(text).path
    elif link:
        text = text.split("#", 1)[0].split("?", 1)[0]
    if text.lower().startswith(_FILES_ROUTE):
        text = text[len(_FILES_ROUTE):]
    segments = text.strip("/").split("/")
    if link:
        segments = [unquote(segment) for segment in segments]
    if any(segment in ("", ".", "..") for segment in segments):
        raise InvalidArgumentValueError(
            f"'{_shown(name)}' isn't a file's name, its path in the thread or the link to it in the agent's reply.")
    if segments[0].lower() == "memories":
        raise InvalidArgumentValueError(
            f"'{_shown(name)}' is one of the agent's memories, which the agent's API doesn't let you download. The "
            "message where the agent wrote it holds its content: see fileWriteResult in 'az sre thread "
            "list-messages'.")

    def check_thread(other):
        if other.lower() != thread_id.lower():
            raise InvalidArgumentValueError(
                f"'{_shown(name)}' is a file in thread '{other}', not in thread '{thread_id}'. Use --thread-id {other}.")

    if _GUID.fullmatch(segments[0]):
        check_thread(segments[0])
        segments = segments[1:]
        if not segments:
            raise InvalidArgumentValueError(f"'{_shown(name)}' names the thread, not a file in it.")
    # The agent's replies link a file it made as tmp/ThreadFiles/<thread-id>/<file>. The service answers a link to
    # another thread's file with a bare 400, so the thread named there must be --thread-id too.
    if (len(segments) > 2 and [segment.lower() for segment in segments[:2]] == ["tmp", "threadfiles"]
            and _GUID.fullmatch(segments[2])):
        check_thread(segments[2])
    return "/".join(quote(segment, safe="") for segment in segments)


class _SavesFile:
    """--file and --overwrite, for a CLI command that saves what it downloads. _file_path checks, before the download,
    that --file is in a folder that exists and isn't a file that's there without --overwrite. _save writes the file.

    Put it before _AgentDataPlaneCommand in the bases, as every mixin goes, so that what it defines comes first in the
    MRO. Its _build_arguments_schema calls super(), so the options of the classes after it are still added."""

    @classmethod
    def _build_arguments_schema(cls, *args, **kwargs):
        if cls._args_schema is not None:
            return cls._args_schema
        schema = super()._build_arguments_schema(*args, **kwargs)
        schema.file = AAZStrArg(
            options=["--file", "-f"],
            help="Where to save it. A file that's there is replaced only with --overwrite.",
            required=True,
            fmt=AAZStrArgFormat(min_length=1),
        )
        schema.overwrite = AAZBoolArg(
            options=["--overwrite"],
            help="Replace --file if it exists.",
        )
        return schema

    def _file_path(self):
        """--file's absolute path, refused when it's a directory, when its folder doesn't exist, or when it's a file
        that's there without --overwrite."""
        path = os.path.abspath(os.path.expanduser(_arg_value(self.ctx.args.file)))
        if os.path.isdir(path):
            raise FileOperationError(f"--file '{path}' is a directory. Give the path of a file in it.")
        if not os.path.isdir(os.path.dirname(path)):
            raise FileOperationError(
                f"The folder of --file '{path}' doesn't exist. Create it, or give the path of a file in a folder that "
                "does.")
        if os.path.exists(path) and not _arg_value(self.ctx.args.overwrite):
            raise FileOperationError(f"File '{path}' already exists. Use --overwrite to replace it.")
        return path

    def _save(self, content):
        """Write content, bytes, to --file, and return the file's path. The content goes to a temporary file in
        --file's folder first, which then replaces --file, so a write that fails partway, as on a full disk, leaves no
        partial file there, and keeps the file --overwrite would have replaced. Without --overwrite, --file is first
        created empty, only if it isn't there, so a file that appeared since the check stays as it is."""
        path = self._file_path()
        folder, name = os.path.split(path)
        temp = os.path.join(folder, f".{name}.{secrets.token_hex(4)}.tmp")
        claimed = False
        try:
            with open(temp, "xb") as file:
                file.write(content)
            if not _arg_value(self.ctx.args.overwrite):
                try:
                    with open(path, "xb"):
                        claimed = True
                except FileExistsError as ex:
                    raise FileOperationError(f"File '{path}' already exists. Use --overwrite to replace it.") from ex
            os.replace(temp, path)
        except OSError as ex:
            if claimed:
                _remove_if_there(path)
            # Such as a folder the caller can't write to, which the check before the download doesn't see.
            raise FileOperationError(f"Couldn't save the file to '{path}': {ex.strerror or ex}.") from ex
        finally:
            _remove_if_there(temp)
        return path


def _remove_if_there(path):
    """Delete a file this CLI command made, if it's still there, as after a failed save."""
    try:
        os.remove(path)
    except OSError:
        pass


class ThreadDownloadFile(_SavesFile, _AgentDataPlaneCommand, _GeneratedThreadDownloadFile):

    _result = None
    # --name as given, for errors, before it becomes the file's path in the request.
    _given_name = None

    class ThreadFilesGet(_GeneratedThreadDownloadFile.ThreadFilesGet):
        """The file as the service sends it, whatever its type: the generated operation would ask for JSON, and its
        pipeline would decode the body, which fails for a type such as image/png. A file the agent made can be a web
        page, so the check for the agent web app's page doesn't apply."""

        SERVES_WEB_PAGES = True

        @property
        def header_parameters(self):
            return {**super().header_parameters, "Accept": "*/*"}

        def __call__(self, *args, **kwargs):
            # A streamed response isn't decoded; on_200 reads its bytes.
            session = self.client.send_request(request=self.make_request(), stream=True, **kwargs)
            if session.http_response.status_code == 200:
                return self.on_200(session)
            return self.on_error(session.http_response)

        def on_200(self, session):
            response = session.http_response
            self.ctx.sre_file = response.body(), response.headers.get("Content-Type")

    def pre_operations(self):
        # Before any request, even the lookup of the agent's endpoint.
        self._file_path()
        self._given_name = _arg_value(self.ctx.args.name)
        self.ctx.args.name = _thread_file_path(_arg_value(self.ctx.args.thread_id), self._given_name)
        super().pre_operations()

    def post_operations(self):
        super().post_operations()
        content, content_type = self.ctx.sre_file
        self._result = {"file": self._save(content), "size": len(content), "contentType": content_type}

    def _output(self, *args, **kwargs):
        return self._result

    def _not_found(self, message):
        # A missing file and a missing thread get the same 404.
        return ResourceNotFoundError(
            f"The agent has no file '{_shown(self._given_name)}' in thread '{_arg_value(self.ctx.args.thread_id)}', or "
            "the thread doesn't exist. Check the thread's ID, and the file's name or the link in the agent's reply.")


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


def _tool_call_fields(record):
    """What 'approval list' and 'show' add to a tool approval: kind (toolCall), toolName (its tool) and call, what it
    lets the agent do as text (see _tool_call_text). The record's own toolName is null: the tool is under display.
    'approval list' gives call as the item's command field, as an agent command's; 'approval show' keeps the record's
    own command field, which says whether the agent then runs the call as an agent command."""
    display = record.get("display") if isinstance(record.get("display"), dict) else {}
    return {"kind": "toolCall", "toolName": display.get("toolName"), "call": _tool_call_text(record)}


def _approval_item(thread_id, field, record):
    """An agent command or tool approval waiting for a decision, as 'approval list' prints it: kind agentCommand, with
    the message field that holds it as executionType, or toolCall, with its tool as toolName."""
    if field != _TOOL_APPROVAL_FIELD:
        return {"threadId": thread_id, "id": record.get("id"), "kind": "agentCommand", "status": record.get("status"),
                "command": record.get("command"), "description": record.get("description"),
                "requiredScopes": record.get("requiredScopes"), "createdTimestamp": record.get("createdTimestamp"),
                "executionType": field, "toolName": None}
    status = record.get("status")
    fields = _tool_call_fields(record)
    return {"threadId": thread_id, "id": record.get("id"), "kind": fields["kind"], "status": status,
            "command": fields["call"], "description": record.get("description"),
            # Like an agent command's requiredScopes: what approving it again runs it with.
            "requiredScopes": record.get("oboTokenScope") if status == "PendingAuthorization" else None,
            "createdTimestamp": record.get("createdTimestamp"), "executionType": None,
            "toolName": fields["toolName"]}


# It reads what's waiting on you as 'thread list-needs-attention' does, then each listed thread's messages.
@register_command("sre approval list", is_preview=True)
class ApprovalList(ThreadListNeedsAttention):
    __doc__ = f"""List the agent commands and tool calls waiting for approval.

    In review mode, the agent can wait for approval before it runs an agent command, such as an Azure CLI or kubectl call that changes resources, listed with kind agentCommand. It can also wait before it uses a tool, such as Azure CLI writes under a permission rule that says ask, listed with kind toolCall and the tool as toolName. This lists both across the agent, or in one thread with --thread-id. 'az sre approval approve' and 'reject' take an item's threadId and id, and 'az sre approval show' shows it.
    An item with status PendingAuthorization failed with the agent's own identity, such as for lack of a permission, whether it was approved first or, like a read-only agent command, ran without needing approval; approving it runs it once with your permissions.
    {READ_ROLE_HELP}

    :example: List the agent commands and tool calls waiting for approval
        az sre approval list -g myrg --agent-name myagent
    :example: List the ones waiting in one thread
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
            help="Only this thread's agent commands and tool calls. The thread's ID, a GUID.",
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
            self._approvals.extend(_approval_item(thread, field, record)
                                   for field, record in _pending_decisions(found["messages"]))
        self.post_operations()

    def _output(self, *args, **kwargs):
        return self._approvals


class _ApprovalShowOboScope(_AgentDataPlaneCommand, _GeneratedApprovalShowOboScope):
    """Not registered: 'approval approve' runs it for an agent command or tool call waiting for authorization."""


def _see_approval_status(thread_id, approval_id):
    """How to check on an agent command or tool approval, for an error that can't say how a decision ended."""
    return (f"'az sre approval show --thread-id {thread_id} --approval-id {approval_id}' with the same agent options "
            "shows its status.")


def _kind_name(field):
    return "tool approval" if field == _TOOL_APPROVAL_FIELD else "agent command"


class _OnApproval:
    """For the CLI commands on one agent command or tool approval, which take --thread-id and --approval-id. They find
    it in its thread's messages. A 404 from an agent command's routes names the agent command and its thread.

    Put it before _AgentDataPlaneCommand in the bases, so that its _not_found replaces _AgentDataPlaneCommand's."""

    def _find(self, thread_id, approval_id):
        """The message field that holds the agent command or tool approval, and its record, from the thread's
        messages."""
        messages = self._call(ThreadListMessages, thread_id=thread_id)
        for message in messages:
            for field in _DECISION_FIELDS:
                record = message.get(field)
                if isinstance(record, dict) and str(record.get("id")).lower() == approval_id.lower():
                    return field, record
        raise ResourceNotFoundError(
            f"Thread '{thread_id}' has no agent command or tool approval '{approval_id}'. 'az sre approval list' lists "
            "the ones waiting for approval.")

    def _not_found(self, message):  # pylint: disable=unused-argument
        return ResourceNotFoundError(
            f"Agent command '{_arg_value(self.ctx.args.approval_id)}' wasn't found in thread "
            f"'{_arg_value(self.ctx.args.thread_id)}'.")


class _ApprovalShowCommand(_OnApproval, _AgentDataPlaneCommand, _GeneratedApprovalShowCommand):
    """Not registered: 'approval approve' and 'reject' run it for the agent command's status after the decision."""


@register_command("sre approval show", is_preview=True)
class ApprovalShow(_OnApproval, _AgentDataPlaneCommand, _GeneratedApprovalShowCommand):
    __doc__ = f"""Show an agent command or a tool approval.

    Finds --approval-id in the thread's messages, whether or not it still waits for approval. For an agent command, it shows its status from the agent and, once it has run, its output: for example, to check on an agent command after 'az sre approval approve' stopped waiting for it. For a tool call, it shows the approval as the agent recorded it, with its status and, once it's decided, who decided it and when. It adds the fields kind (toolCall), toolName (the tool) and call (what the agent waits to do, as 'az sre approval list' gives it in its command field). The record's own command field is the CLI command the agent then runs as an agent command, which approve follows; it's null for a tool call the agent makes itself, such as a container app restart.
    {READ_ROLE_HELP}

    :example: Check on an agent command after its approval stopped waiting
        az sre approval show -g myrg --agent-name myagent --thread-id <thread-id> --approval-id <approval-id>
    """

    _result = None

    @classmethod
    def _build_arguments_schema(cls, *args, **kwargs):
        if cls._args_schema is not None:
            return cls._args_schema
        schema = super()._build_arguments_schema(*args, **kwargs)
        # The CLI command finds the message field that holds it, so this hidden argument isn't an option.
        schema.execution_type._registered = False
        schema.execution_type._required = False
        schema.approval_id._help["short-summary"] = (
            "The ID of the agent command or tool approval: its id in 'az sre approval list', or in the thread's "
            "messages.")
        return schema

    def _execute_operations(self):
        self.pre_operations()
        field, record = self._find(_arg_value(self.ctx.args.thread_id), _arg_value(self.ctx.args.approval_id))
        if field == _TOOL_APPROVAL_FIELD:
            self._result = {**record, **_tool_call_fields(record)}
        else:
            # The agent command's own route has its latest status and output. _find matches --approval-id ignoring
            # case, but the route may not, so it gets the ID as its message has it.
            self.ctx.args.approval_id = str(record.get("id"))
            self.ctx.args.execution_type = field
            self.ExecutionsGetStatus(ctx=self.ctx)()
            self._result = self.ctx.vars.instance.to_serialized_data()
        self.post_operations()

    def _output(self, *args, **kwargs):
        return self._result


class _NoAnswer(CLIError):
    """The gateway in front of the agent gave up on a request that the agent may still have received, such as a
    decision. The CLI command that ran the request with _call then checks whether it took effect, rather than
    failing."""

    def __init__(self, reason):
        super().__init__(f"The agent didn't answer ({reason}).")
        self.reason = reason


def _cant_get_your_permissions(status, message):
    """Whether the agent's API answered a decision sent with the scope header in a way that the CLI takes to mean that
    the agent couldn't get the caller's permissions for that scope, not that the caller's sign-in failed: a 401, or a
    400 with Entra ID's AADSTS error. In the lab runs, the requests before the decision, with the same token,
    succeeded."""
    return status == 401 or (status == 400 and "AADSTS" in (message or ""))


class _CantGetYourPermissions(CLIError):
    """The answer to a decision on a tool approval sent with the scope header, when _cant_get_your_permissions holds.
    'approval approve', which ran the decision with _call, gives the error it gives for the same answer to the
    decision on an agent command (see ApprovalApprove._general_error)."""

    def __init__(self, status, message):
        super().__init__(f"The agent couldn't get your permissions ({status}: {message or 'no details'}).")
        self.status = status
        self.message = message


def _decision_options(with_your_permissions):
    """The options of the request that sends a decision. In the live runs, the service answered a decision that runs an
    agent command with the caller's permissions only after it had run the agent command, or with an answer that it
    hadn't, and for an agent command that ran longer than about 100 seconds, a gateway answered 504 while it ran on. So
    that request may take all of approve's wait. A decision that runs a tool call with the caller's permissions
    (Authorized) gets the same read timeout, since the service may answer it the same way; no live check has seen a
    tool approval that waits for authorization. The service answered the other decisions at once, so they keep
    azure-core's read timeout."""
    return {"read_timeout": APPROVAL_TIMEOUT_SECONDS} if with_your_permissions else {}


class _ApprovalDecide(_AgentDataPlaneCommand, _GeneratedApprovalDecide):
    """Not registered: 'approval approve' and 'reject' run it to decide a tool approval. aaz-dev gives the decision's
    body, an open-ended object, no options, so this takes them."""

    @classmethod
    def _build_arguments_schema(cls, *args, **kwargs):
        if cls._args_schema is not None:
            return cls._args_schema
        schema = super()._build_arguments_schema(*args, **kwargs)
        schema.decision = AAZStrArg(options=["--decision"], help="Approved, Authorized or Cancelled.", required=True)
        schema.user = AAZStrArg(options=["--user"], help="The caller's object ID.", required=True)
        schema.scope = AAZStrArg(options=["--scope"], help="The approval's oboTokenScope.")
        schema.approve_scope = AAZStrArg(options=["--approve-scope"], help="none, or thread.", default="none")
        return schema

    class ApprovalsDecide(_GeneratedApprovalDecide.ApprovalsDecide):

        @property
        def content(self):
            args = self.ctx.args
            return {"status": _arg_value(args.decision), "user": _arg_value(args.user),
                    "scope": _arg_value(args.scope), "approveScope": _arg_value(args.approve_scope)}

    def _execute_operations(self):
        self.pre_operations()
        self.ApprovalsDecide(ctx=self.ctx)(**_decision_options(bool(_arg_value(self.ctx.args.x_sreagent_obo_scope))))
        self.post_operations()

    def _general_error(self, status, message, page):
        if status in agent_api.GATEWAY_STATUSES:
            # The gateway in front of the agent gave up, which can happen after the agent got the decision, so
            # 'approval approve' and 'reject' check the tool approval's status instead.
            return _NoAnswer(f"{status}: {message or 'no details'}")
        if _arg_value(self.ctx.args.x_sreagent_obo_scope) and _cant_get_your_permissions(status, message):
            return _CantGetYourPermissions(status, message)
        return super()._general_error(status, message, page)

    def _not_found(self, message):
        return ResourceNotFoundError(
            f"Tool approval '{_arg_value(self.ctx.args.approval_id)}' wasn't found in thread "
            f"'{_arg_value(self.ctx.args.thread_id)}'.")


class _DecidesOnCommand(_OnApproval):  # pylint: disable=too-many-instance-attributes
    """What 'approval approve' and 'reject' share. They find the agent command or tool approval in its thread's
    messages, send the decision with the signed-in account's object ID, and report the agent command's status or the
    tool approval after it.

    Put it before _AgentDataPlaneCommand in the bases, so that its ROLES and _not_found replace
    _AgentDataPlaneCommand's. Its pre_operations calls super() first, so that the agent's endpoint is found and checked
    before it reads the thread."""

    ROLES = ADMIN_ROLES
    # The API action the decision on an agent command sends: run or cancel.
    ACTION = None
    # The status the decision on a tool approval sends: Approved or Cancelled.
    DECISION = None
    # The past-tense word for the decision in the CLI command's messages once the agent has answered it: Approved or
    # Rejected.
    DONE = None
    _result = None
    # The service's answer to the decision.
    _decision = None
    # The status of the agent command or tool approval before the decision.
    _status_before = None
    # Why the decision got no answer, such as "504: no details". None when it got one.
    _unanswered = None
    # Whether a status read after the decision differed from the one before it.
    _moved = False
    # When the decision was sent, by time.monotonic(). 'approval approve' counts its whole wait from then.
    _sent_at = None
    # When the decision's request ended, by time.monotonic(): with the agent's answer, or without one. The waits for the
    # decision to show count from then (see _wait_ends).
    _request_ended_at = None
    # The tool approval being decided, or None for an agent command. The options of the decision on it are the ctx's
    # sre_tool_decision.
    _tool_approval = None
    # (message field, ID) of the agent command whose status tells how the decision ended: the one decided, or the one
    # the agent started for an approved tool call with a command field. None until there is one.
    _command = None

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
        field, record = self._find(thread_id, approval_id)
        status = record.get("status")
        if status not in _WAITING_STATUSES:
            raise InvalidArgumentValueError(
                f"{_kind_name(field).capitalize()} '{approval_id}' in thread '{thread_id}' isn't waiting for approval: "
                f"its status is {status}.")
        self._status_before = status
        self._command = None
        if field == _TOOL_APPROVAL_FIELD:
            self._tool_approval = record
            decision = {"decision": self.DECISION, "scope": record.get("oboTokenScope"),
                        **self._prepare_tool_call(thread_id, record), "user": self._object_id()}
            # An option left out gets its default.
            self.ctx.sre_tool_decision = {name: value for name, value in decision.items() if value is not None}
        else:
            self._tool_approval = None
            self._command = (field, str(record.get("id")))
            self._prepare(thread_id, record)
            self.ctx.args.execution_type = field
            self.ctx.args.action = self.ACTION
            self.ctx.args.user = self._object_id()
        # _find matches --approval-id ignoring case, but the API's routes may not, so they get the ID as its message
        # has it.
        self.ctx.args.approval_id = str(record.get("id"))

    def _prepare(self, thread_id, execution):
        """What to do before the decision on an agent command is sent."""

    def _prepare_tool_call(self, thread_id, approval):  # pylint: disable=unused-argument
        """What to do before the decision on a tool approval is sent, and the decision's options that differ from
        DECISION and the approval's scope."""
        return {}

    def _kind(self):
        return "tool approval" if self._tool_approval is not None else "agent command"

    def _what(self):
        """What has the status that tells whether the decision took effect."""
        return "the tool approval" if self._tool_approval is not None and self._command is None else "the agent command"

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
        return _see_approval_status(_arg_value(self.ctx.args.thread_id),
                                    self._command[1] if self._command else _arg_value(self.ctx.args.approval_id))

    def _with_your_permissions(self):
        """Whether the decision asks to run the agent command or tool call with the caller's permissions, as for one
        waiting for authorization. For a tool call, _ApprovalDecide sends the scope header with the decision, and
        _prepare_tool_call sets it here too, so that both kinds get the same errors."""
        return bool(_arg_value(self.ctx.args.x_sreagent_obo_scope))

    def _execute_operations(self):
        self.pre_operations()
        thread_id = _arg_value(self.ctx.args.thread_id)
        approval_id = _arg_value(self.ctx.args.approval_id)
        self._decision = {}
        self._unanswered = None
        self._moved = False
        options = _decision_options(self._with_your_permissions())
        self._sent_at = time.monotonic()
        try:
            if self._tool_approval is not None:
                self._decision = self._call(
                    _ApprovalDecide, thread_id=thread_id, approval_id=approval_id, **self.ctx.sre_tool_decision) or {}
            else:
                self.ExecutionsAct(ctx=self.ctx)(**options)
                self._decision = self.ctx.vars.instance.to_serialized_data() or {}
        except KeyboardInterrupt:
            logger.warning("The decision on %s '%s' was sent, so it may have taken effect. %s", self._kind(),
                           approval_id, self._see_status())
            raise
        except ServiceResponseError as ex:
            self._unanswered = str(ex)
        except _NoAnswer as ex:
            self._unanswered = ex.reason
        except _CantGetYourPermissions as ex:
            raise self._general_error(ex.status, ex.message, False) from ex
        except HttpResponseError as ex:
            status = getattr(ex.response, "status_code", None)
            if status not in agent_api.GATEWAY_STATUSES:
                raise
            _, message, _ = agent_api.read_error(ex.response)
            self._unanswered = f"{status}: {message or 'no details'}"
        self._request_ended_at = time.monotonic()
        if self._unanswered:
            # The agent can get the decision before the gateway in front of it gives up, as for an agent command that
            # runs with the caller's permissions for longer than the gateway waits. So the status tells whether the
            # decision arrived.
            logger.warning("The agent didn't answer the decision on %s '%s' (%s), so the CLI checks %s's status "
                           "instead.", self._kind(), approval_id, self._unanswered, self._what())
        self.post_operations()

    def post_operations(self):
        super().post_operations()
        target = (f"{self._kind()} '{_arg_value(self.ctx.args.approval_id)}' in thread "
                  f"'{_arg_value(self.ctx.args.thread_id)}'")
        # Without an answer, the agent may not have received the decision, so the messages don't say it was made.
        done = f"Sent the decision on {target}" if self._unanswered else f"{self.DONE} {target}"
        try:
            self._result = self._outcome()
        except KeyboardInterrupt:
            logger.warning("%s. %s", done, self._see_status())
            raise
        except Exception as ex:  # pylint: disable=broad-except
            agent_api.replace_message(ex, f"{done}, but checking on {self._what()} failed: {ex} {self._see_status()}")
            raise
        self._report(done)

    def _command_status(self):
        field, command_id = self._command
        execution = self._call(
            _ApprovalShowCommand, thread_id=_arg_value(self.ctx.args.thread_id), approval_id=command_id,
            execution_type=field) or {}
        if execution.get("status") != self._status_before:
            self._moved = True
        return execution

    def _not_received(self):
        """Whether the decision got no answer and the status hasn't changed since, so that the agent may not have
        received it."""
        return bool(self._unanswered) and not self._moved

    def _effect_unknown(self):
        """True while neither a read nor the agent's answer has settled the status of the agent command or tool
        approval: no read since the decision has given a status other than the one before it, and the agent's answer,
        if any, doesn't give that status either.

        After a decision without an answer, the agent may not have received it. After an answer, a read right after it
        might still give the status from before the decision, although no run saw that. An answer that gives that
        status itself, such as PendingAuthorization when the agent command didn't run with the caller's permissions,
        settles it, so there's nothing more to wait for."""
        return not self._moved and self._decision.get("status") != self._status_before

    def _wait_ends(self, seconds):
        """When a wait for the decision to show ends, by time.monotonic(): the given seconds after the decision's
        request ended, or APPROVAL_TIMEOUT_SECONDS after the decision was sent, if that's sooner. Only a decision that
        runs with the caller's permissions can take long enough for that to be sooner: approve's whole wait ends
        then."""
        return min(self._request_ended_at + seconds, self._sent_at + APPROVAL_TIMEOUT_SECONDS)

    def _decided_tool_approval(self):
        """The tool approval as its thread's messages hold it once it shows the decision, or the last one read when the
        wait for it ends, DECISION_SECONDS after the decision's request ended (see _wait_ends). While neither a read nor
        the agent's answer has settled its status (see _effect_unknown), read it again, as _outcome reads an agent
        command's status."""
        thread_id = _arg_value(self.ctx.args.thread_id)
        approval_id = _arg_value(self.ctx.args.approval_id)
        ends = self._wait_ends(DECISION_SECONDS)
        while True:
            _, approval = self._find(thread_id, approval_id)
            if approval.get("status") != self._status_before:
                self._moved = True
            if not self._effect_unknown() or time.monotonic() >= ends:
                return approval
            time.sleep(WAIT_INTERVAL_SECONDS)

    def _outcome(self):
        """The agent command's status, or the tool approval, after the decision. The tool approval is read until it
        shows the decision, up to DECISION_SECONDS after the decision's request ended (see _decided_tool_approval).
        While neither a read nor the agent's answer has settled the agent command's status (see _effect_unknown), read
        it again, for up to NOT_STARTED_SECONDS."""
        if self._tool_approval is not None:
            return self._decided_tool_approval()
        start = time.monotonic()
        while True:
            execution = self._command_status()
            if not self._effect_unknown() or time.monotonic() - start >= NOT_STARTED_SECONDS:
                return execution
            time.sleep(WAIT_INTERVAL_SECONDS)

    def _report(self, done):  # pylint: disable=unused-argument
        """Fail when the agent may not have received the decision: it didn't answer, and the status of the agent
        command or tool approval still hadn't moved when the wait for it ended. Overrides call this first, then fail
        unless their own outcome holds, with an error that starts with done."""
        if self._not_received():
            raise CLIError(
                f"The agent didn't answer the decision on {self._kind()} '{_arg_value(self.ctx.args.approval_id)}' "
                f"({self._unanswered}), and {self._what()}'s status, {self._result.get('status')}, hasn't changed "
                f"since, so the agent may not have received it. {self._see_status()}")

    def _output(self, *args, **kwargs):  # pylint: disable=unused-argument
        return self._result


class ApprovalApprove(_DecidesOnCommand, _AgentDataPlaneCommand, _GeneratedApprovalApprove):

    ACTION = "run"
    DECISION = "Approved"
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
            help="Approve without asking first. An agent command or tool call waiting for authorization takes "
                 "--use-my-permissions instead; --yes alone doesn't approve it.",
        )
        schema.use_my_permissions = AAZBoolArg(
            options=["--use-my-permissions"],
            help="Approve an agent command or tool call waiting for authorization without asking first, with or "
                 "without --yes; it runs with your own permissions. It doesn't apply to one that runs with the "
                 "agent's identity.",
        )
        schema.allow_in_thread = AAZBoolArg(
            options=["--allow-in-thread"],
            help="For a tool call: also let the agent make calls like it in the same thread without asking, the "
                 "calls that match the approval's promotionPattern, which the question names, or with --yes a "
                 "warning. A broad pattern also allows later calls that undo your own changes. approve refuses it "
                 "for a tool call that needs an approval each time, has no promotionPattern or waits for "
                 "authorization, and for an agent command it warns and approves only that agent command.",
        )
        return schema

    def _prepare(self, thread_id, execution):
        """Ask first unless --yes. An agent command waiting for authorization runs with the caller's own permissions,
        so find the scope it runs with, and ask first unless --use-my-permissions, which --yes doesn't replace."""
        text = str(execution.get("command") or "(the agent gave no text for it)")
        command = _shown(text)
        note = ("" if command == text
                else " The agent command contains invisible or control characters, shown as escapes.")
        if _arg_value(self.ctx.args.allow_in_thread):
            logger.warning("--allow-in-thread applies only to a tool call. Approving agent command '%s' approves only "
                           "that agent command.", execution.get("id"))
        if execution.get("status") != "PendingAuthorization":
            if _arg_value(self.ctx.args.use_my_permissions):
                logger.warning(
                    "--use-my-permissions applies only to an agent command waiting for authorization. Approving agent "
                    "command '%s' runs it with the agent's own identity.", execution.get("id"))
            if not _arg_value(self.ctx.args.yes):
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
        self._ask_to_use_my_permissions(
            f"Agent command '{execution.get('id')}' in thread '{thread_id}' would run with your own Azure "
            f"permissions, for {_shown(scope)}, because the agent's own identity can't run it.",
            f"The agent's own identity can't run this agent command in thread '{thread_id}': {command}.{note} "
            f"Approving runs it once with your own Azure permissions, for {_shown(scope)}. Approve it?")

    def _prepare_tool_call(self, thread_id, approval):
        """Ask first unless --yes, and the options of the decision: --allow-in-thread for a tool call waiting with
        status Pending, or for one waiting for authorization, which runs with the caller's own permissions, the
        scope it runs with, as for an agent command, and the question unless --use-my-permissions. The portal decides
        tool approvals the same way."""
        approval_id = approval.get("id")
        text = _tool_call_text(approval) or "(the agent gave no details)"
        call = _shown(text)
        note = "" if call == text else " The tool call contains invisible or control characters, shown as escapes."
        allow_in_thread = _arg_value(self.ctx.args.allow_in_thread)
        if approval.get("status") != "PendingAuthorization":
            if _arg_value(self.ctx.args.use_my_permissions):
                logger.warning(
                    "--use-my-permissions applies only to a tool call waiting for authorization. Approving tool "
                    "approval '%s' lets the agent make the call with its own identity.", approval_id)
            allowed = ""
            if allow_in_thread:
                if approval.get("perInvocationApproval"):
                    raise InvalidArgumentValueError(
                        f"Tool approval '{approval_id}' needs an approval for each call, so --allow-in-thread can't "
                        "allow calls like it. Approve it without --allow-in-thread.")
                pattern = approval.get("promotionPattern")
                if not pattern:
                    # In a live check the service accepted approveScope thread for such a tool call, but saved nothing
                    # in the thread's permissions, and the record's approveScope stayed none.
                    raise InvalidArgumentValueError(
                        f"Tool approval '{approval_id}' has no pattern for calls like it (its promotionPattern is "
                        "empty), so --allow-in-thread can't allow them in this thread. Approve it without "
                        "--allow-in-thread.")
                allowed = f" It also lets the agent make calls like it in this thread without asking: {_shown(pattern)}."
            if not _arg_value(self.ctx.args.yes):
                statement = (f"The agent is waiting for approval to make this tool call in thread '{thread_id}': "
                             f"{call}.{note} Approving lets it make the call with its own identity.{allowed}")
                _ask(f"{statement} Approve it?", f"{statement} To approve it without the question, use --yes.")
            elif allow_in_thread:
                # --yes skipped the question that names the pattern, and a broad pattern allows a lot.
                logger.warning("Approving tool approval '%s' also lets the agent make calls like it in thread '%s' "
                               "without asking: %s.", approval_id, thread_id, _shown(approval.get("promotionPattern")))
            return {"approve_scope": "thread"} if allow_in_thread else {}
        if allow_in_thread:
            raise InvalidArgumentValueError(
                f"Tool approval '{approval_id}' waits for authorization, so approving it runs the call once with your "
                "own permissions, and --allow-in-thread doesn't apply. Approve it without --allow-in-thread.")
        # As for an agent command, the agent-wide oboScope, when it isn't null, overrides the approval's own scope.
        scope = (self._call(_ApprovalShowOboScope) or {}).get("scope") or approval.get("oboTokenScope")
        if not scope:
            raise CLIError(
                f"The agent didn't name the permission that tool approval '{approval_id}' needs, so the CLI can't "
                "approve it with yours. Approve it in the SRE Agent portal.")
        self._ask_to_use_my_permissions(
            f"Tool approval '{approval_id}' in thread '{thread_id}' would make the call with your own Azure "
            f"permissions, for {_shown(scope)}, because the agent's own identity can't make it.",
            f"The agent's own identity can't make this tool call in thread '{thread_id}': {call}.{note} Approving "
            f"makes it once with your own Azure permissions, for {_shown(scope)}. Approve it?")
        # The decision sends the header (see _ApprovalDecide). It's set here too, so that the errors after a run with
        # your permissions are those of an agent command (see _with_your_permissions).
        self.ctx.args.x_sreagent_obo_scope = scope
        return {"decision": "Authorized", "x_sreagent_obo_scope": scope}

    def _ask_to_use_my_permissions(self, why, question):
        """Unless --use-my-permissions, ask before an approval that runs with the caller's own permissions. --yes
        doesn't replace --use-my-permissions, and without a terminal the error says to use it."""
        if _arg_value(self.ctx.args.use_my_permissions):
            return
        if _arg_value(self.ctx.args.yes):
            raise RequiredArgumentMissingError(
                f"{why} --yes alone doesn't approve that: add --use-my-permissions, or leave out --yes to be asked "
                "first.")
        _ask(question, f"{why} To approve it without the question, use --use-my-permissions.")

    def _cant_authorize(self, answer):
        """The error for an agent command or tool call that didn't run with the caller's permissions, as the service
        answered, such as for a scope list with one that the agent's app isn't allowed to ask for. Approving it again
        got the same answer in a lab run, so the error says that won't help. For a tool call, it names the agent command
        the agent started for the call, once there is one, or else the tool approval."""
        thread_id = _arg_value(self.ctx.args.thread_id)
        approval_id = _arg_value(self.ctx.args.approval_id)
        if self._tool_approval is None:
            what, needs, reject_id = f"run agent command '{approval_id}'", "the agent command", approval_id
        elif self._command is None:
            what, needs, reject_id = f"make the call of tool approval '{approval_id}'", "the call", approval_id
        else:
            what = f"run agent command '{self._command[1]}', which it started for tool approval '{approval_id}',"
            needs, reject_id = "the agent command", self._command[1]
        return CLIError(
            f"The agent couldn't {what} in thread '{thread_id}' with your permissions ({answer}): it needs permissions "
            f"for {_shown(_arg_value(self.ctx.args.x_sreagent_obo_scope))} that the agent couldn't get with your "
            f"sign-in, so approving it again won't help. Reject it with 'az sre approval reject --thread-id "
            f"{thread_id} --approval-id {reject_id}' with the same agent options, or give the agent's own identity the "
            f"permission {needs} needs.")

    def _cant_authorize_after(self, status):
        """_cant_authorize for a status the decision left: PendingAuthorization after a run with the caller's
        permissions, with the reason the agent's answer gave, if any."""
        reason = self._decision.get("reason")
        return self._cant_authorize(f"{status}: {_shown(reason)}" if reason else status)

    def _general_error(self, status, message, page):
        if self._with_your_permissions() and _cant_get_your_permissions(status, message):
            return self._cant_authorize(f"{status}: {_shown((message or 'no details').split(' Trace ID:')[0])}")
        return super()._general_error(status, message, page)

    def _outcome(self):
        """For an agent command, its status once the wait for it ends (see _command_outcome).

        For a tool approval, the record once it shows the decision, as _DecidesOnCommand._outcome reads it. Approving a
        tool call with a command field, such as an Azure CLI write, doesn't run what the field holds: the agent then
        runs it as an agent command. So that agent command is waited for the same way, and approve exits with code 0
        only when it completed."""
        if self._tool_approval is None:
            return self._command_outcome()
        approval = super()._outcome()
        if (self._not_received() or approval.get("status") not in ("Approved", "Authorized")
                or not approval.get("command")):
            return approval
        started = self._command_started_for(approval)
        if started is None:
            return approval
        self._command = started
        return self._command_outcome()

    def _command_started_for(self, approval):
        """(message field, ID) of the agent command that the agent started for an approved tool call, from the thread's
        messages, or None if none appears within NOT_STARTED_SECONDS after the decision's request ended (see
        _wait_ends), as for an approved agent command to start. In the live checks it appeared within a second of the
        decision."""
        thread_id = _arg_value(self.ctx.args.thread_id)
        ends = self._wait_ends(NOT_STARTED_SECONDS)
        while True:
            started = _started_command(self._call(ThreadListMessages, thread_id=thread_id), approval)
            if started is not None or time.monotonic() >= ends:
                return started
            time.sleep(WAIT_INTERVAL_SECONDS)

    def _command_outcome(self):
        """Wait until the agent command is no longer Pending or Running, and return its status: Completed, Failed or
        Cancelled once it has finished, or PendingAuthorization when it waits for authorization. The agent command is
        the one approved, or the one the agent started for an approved tool call.

        The wait times out when the agent command is still Pending NOT_STARTED_SECONDS after the decision's request
        ended, so it hasn't started, or once APPROVAL_TIMEOUT_SECONDS have passed since the decision was sent (see
        _wait_ends). For a tool call, those count from the decision on the tool call, so the time the agent took to
        show the decision and start the agent command counts too. A run with the caller's permissions can spend most of
        them on the decision's request, so this wait gets what's left. It then returns the last status read, and
        _report fails. While neither a read nor the agent's answer has settled the agent command's status (see
        _effect_unknown), the agent command counts as not started.

        Unlike reject, it reads the agent command's status even after an answer. In a live check, the answer to a run
        with the caller's permissions said Running, although the run had already finished. And an answer that says
        PendingAuthorization ends the wait at once: the agent command didn't run with the caller's permissions."""
        deadline = self._sent_at + APPROVAL_TIMEOUT_SECONDS
        not_started_by = self._wait_ends(NOT_STARTED_SECONDS)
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
                if now >= (deadline if started else not_started_by):
                    self._gave_up_after = round(now - self._sent_at)
                    return execution
                time.sleep(WAIT_INTERVAL_SECONDS)
        finally:
            progress.end()

    def _report(self, done):
        """Fail unless the approval took effect, so that approve exits with code 0 only then. An agent command, or the
        one the agent started for an approved tool call, must have completed. A tool approval's status must be
        Approved, or Authorized for one that waited for authorization, and one with a command field must have started
        an agent command. Each error names the status, and adds what fits it:
        - after a decision without an answer, when the status didn't move: _DecidesOnCommand._report's error;
        - a tool approval still PendingAuthorization after a decision that runs the call with the caller's permissions:
          why approving it again can't work, as for an agent command;
        - a tool approval with another status: how to check on it;
        - a tool call with a command field, when no agent command for it appeared: why the CLI can't tell whether it
          ran;
        - when the wait timed out: the last status read, and whether the agent command had started;
        - PendingAuthorization after a run with the agent's identity: how to approve it with the caller's permissions,
          as 'thread wait' says how to answer the agent;
        - PendingAuthorization after a run with the caller's permissions, including the agent command the agent
          started for a tool call approved that way: why approving it again can't work;
        - any other status, such as Failed or Cancelled: the agent command's error, when it has one."""
        super()._report(done)
        thread_id = _arg_value(self.ctx.args.thread_id)
        if self._tool_approval is not None:
            if self._command is None:
                status = self._result.get("status")
                if status == "PendingAuthorization" and self._with_your_permissions():
                    raise self._cant_authorize_after(status)
                if status not in ("Approved", "Authorized"):
                    raise CLIError(f"{done}, but the tool approval's status is {status}, so the approval hasn't taken "
                                   f"effect. {self._see_status()}")
                if self._result.get("command"):
                    # The end of approve's whole wait can cut that wait short, so the error gives the seconds since the
                    # decision was sent, as approve's other errors do.
                    raise CLIError(
                        f"{done}, but no agent command for it appeared in the thread within "
                        f"{round(time.monotonic() - self._sent_at)} seconds, so the CLI can't tell whether the agent "
                        f"ran it. 'az sre thread wait --thread-id {thread_id}' with the same agent options waits for "
                        "the agent's reply.")
                return
            done = f"{done}, and the agent started agent command '{self._command[1]}' for it"
        execution = self._result
        status = execution.get("status")
        if self._gave_up_after:
            started = ", so it hasn't started" if status == "Pending" else ""
            raise CLIError(f"{done}, but the agent command was still {status} after {self._gave_up_after} "
                           f"seconds{started}. {self._see_status()}")
        if status == "PendingAuthorization":
            if self._with_your_permissions():
                raise self._cant_authorize_after(status)
            scopes = execution.get("requiredScopes")
            for_scopes = f", for {_shown(scopes)}" if scopes else ""
            raise CLIError(
                f"{done}, but the agent's own identity couldn't run it, so it waits for authorization "
                "(PendingAuthorization). Approving it with --use-my-permissions runs it once with your own Azure "
                f"permissions{for_scopes}: 'az sre approval approve --thread-id {thread_id} --approval-id "
                f"{self._command[1]} --use-my-permissions' with the same agent options.")
        if status != "Completed":
            error = _shown_lines(str(execution.get("error") or "").strip())
            reason = f": {error}" if error else ""
            raise CLIError(f"{done}, but the agent command ended with status {status}{reason}"
                           f"{'' if reason.endswith('.') else '.'} {self._see_status()}")


@register_command("sre approval reject", is_preview=True)
class ApprovalReject(_DecidesOnCommand, _AgentDataPlaneCommand, _GeneratedApprovalApprove):
    __doc__ = f"""Reject an agent command or a tool call.

    The agent doesn't run the agent command or make the tool call, and goes on with the thread without it. Rejecting doesn't ask first. It exits with code 0 only when the rejection takes effect: the status of the agent command or tool approval is then Cancelled, so the agent won't run it. It takes that status from the agent's answer to the rejection, and prints the answer. Only when the answer has no status, or no answer comes, does it read the agent command's status or the tool approval, and print that instead. With any other status, it exits with an error that names the status.
    {TOOL_DECISION_USER_HELP}
    {ADMIN_ROLE_HELP}

    :example: Reject an agent command or tool call waiting for approval
        az sre approval reject -g myrg --agent-name myagent --thread-id <thread-id> --approval-id <approval-id>
    """

    ACTION = "cancel"
    DECISION = "Cancelled"
    DONE = "Rejected"

    def _outcome(self):
        """The status after the rejection, from the agent's answer to it. For an agent command and a tool approval
        alike, the answer gives the new status, such as Cancelled. So a later read that lags behind it can't fail a
        rejection that took effect. Without a status in the answer, or without an answer, read the agent command's
        status or the tool approval instead."""
        if (self._decision or {}).get("status"):
            return self._decision
        return super()._outcome()

    def _report(self, done):
        """Fail unless the rejection took effect. The status of the agent command or tool approval is then Cancelled,
        so the agent won't run it."""
        super()._report(done)
        status = self._result.get("status")
        if status != "Cancelled":
            what = "tool approval" if self._tool_approval is not None else "agent command"
            raise CLIError(f"{done}, but the {what}'s status is {status}, not Cancelled, so the rejection hasn't "
                           f"taken effect. {self._see_status()}")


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


class KnowledgeReindex(_AgentDataPlaneCommand, _GeneratedKnowledgeReindex):

    ROLES = WRITE_ROLES


class KnowledgeFileList(_AgentDataPlaneCommand, _GeneratedKnowledgeFileList):
    """Reads every page of the files in the agent's memory."""

    ROLES = MEMORY_READ_ROLES
    # Whether to send a request again under agent_api's rules.
    RETRY = True
    _files = None

    @classmethod
    def _build_arguments_schema(cls, *args, **kwargs):
        if cls._args_schema is not None:
            return cls._args_schema
        schema = super()._build_arguments_schema(*args, **kwargs)
        # The CLI command reads every page.
        schema.page_size._registered = False
        schema.continuation_token._registered = False
        return schema

    def _execute_operations(self):
        self.pre_operations()
        self._files, tokens = [], set()
        while True:
            self.AgentMemoryListFiles(ctx=self.ctx)(retry=self.RETRY)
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


class _KnowledgeFileListOnce(KnowledgeFileList):
    """Not registered: custom.py's 'knowledge list' runs it, through knowledge_files_by_source, for the index state of
    its knowledge sources. It sends each request once, since 'knowledge list' lists the sources without their files
    when it fails."""

    AZ_NAME = None
    RETRY = False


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
        files = _KnowledgeFileListOnce(cli_ctx=cli_ctx)(command_args={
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


class KnowledgeFileDelete(_AgentDataPlaneCommand, _GeneratedKnowledgeFileDelete):

    ROLES = ADMIN_ROLES
    AZ_CONFIRMATION = staticmethod(_asks_first(
        _GeneratedKnowledgeFileDelete.AZ_CONFIRMATION,
        f"{KNOWLEDGE_FILE_DELETE_WARNING} To delete the file anyway, use --yes.", ("name",)))

    def pre_operations(self):
        _require_route_segment(_arg_value(self.ctx.args.name), "file name")
        super().pre_operations()

    def _not_found(self, message):
        # The service says "Document '<name>' not found or could not be deleted".
        return ResourceNotFoundError(
            f"The agent's memory has no file '{_arg_value(self.ctx.args.name)}' that it could delete. 'az sre "
            "knowledge file list' lists the files in its memory.")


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


# The fields of a saved response plan that aren't match criteria. The incident query refuses some of them, such as
# incidentPlatform and isEnabled, as unknown filter properties, and ignores the others.
_PLAN_SETTINGS = frozenset((
    "agentMode", "azMonitorFilterSettings", "configurationWarning", "createdAt", "etag", "handlingAgent",
    "handlingAgents", "icmFilterSettings", "incidentPlatform", "isEnabled", "maxAutomatedInvestigationAttempts",
    "mergeEnabled", "mergeWindowHours", "name", "updatedAt"))
# Azure Monitor's own criteria, which the incident query doesn't apply as a plan does: it refuses
# azMonitorFilterSettings, and in a live check it ignored alertId and targetResourceType, and targetResource matched
# no incident, not even one on that resource. The preview leaves them out, as the portal's does.
_AZ_MONITOR_CRITERIA = ("alertId", "targetResourceType", "targetResource")
# How the incident query's 400 for filter fields it doesn't know starts.
_UNKNOWN_FILTER_PROPERTIES = "Unknown incident filter properties:"


def _given(value):
    """Whether a criterion has a value: a plan saved from the portal has "" or [] for the ones it leaves empty."""
    return value is not None and value not in ("", [], {})


def _plan_criteria(properties):
    """A saved response plan's match criteria as the incident query takes them, and the names of its Azure Monitor
    criteria that the preview leaves out: the plan's properties without its settings and its empty criteria."""
    criteria = {key: value for key, value in properties.items()
                if key not in _PLAN_SETTINGS and key not in _AZ_MONITOR_CRITERIA and _given(value)}
    settings = properties.get("azMonitorFilterSettings")
    settings = settings if isinstance(settings, dict) else {}
    left_out = [key for key in _AZ_MONITOR_CRITERIA if _given(properties.get(key)) or _given(settings.get(key))]
    return criteria, left_out


def _refused_filter_fields(error, criteria):
    """The fields of criteria that the incident query's 400 names as unknown filter properties."""
    response = getattr(error, "response", None)
    if getattr(response, "status_code", None) != 400:
        return []
    _, message, _ = agent_api.read_error(response)
    if not message or not message.startswith(_UNKNOWN_FILTER_PROPERTIES):
        return []
    named = {name.strip() for name in message[len(_UNKNOWN_FILTER_PROPERTIES):].split(",")}
    return [key for key in criteria if key in named]


def _contains_keyword(incident, keywords):
    """Whether the incident's title or description contains any of keywords, which are in lower case."""
    text = " ".join(str(incident.get(field) or "") for field in ("title", "description")).lower()
    return any(keyword in text for keyword in keywords)


class _ResponsePlanShowFilter(_AgentDataPlaneCommand, _GeneratedResponsePlanShowFilter):
    """Not registered: 'response-plan preview --name' runs it."""

    def _not_found(self, message):
        return ResourceNotFoundError(
            f"Response plan '{_arg_value(self.ctx.args.name)}' wasn't found on the agent. " + self._hint(
                "List its plans with 'az sre response-plan list'.", "Check the name with the agent's owner."))


class ResponsePlanPreview(_AgentDataPlaneCommand, _GeneratedResponsePlanPreview):

    _incidents = None

    @classmethod
    def _build_arguments_schema(cls, *args, **kwargs):
        if cls._args_schema is not None:
            return cls._args_schema
        schema = super()._build_arguments_schema(*args, **kwargs)
        schema.name = AAZStrArg(
            options=["--name", "-n"],
            help="A saved response plan, to preview with its criteria. It doesn't take the match options.",
            fmt=AAZStrArgFormat(min_length=1),
        )
        schema.keywords = AAZListArg(
            options=["--keywords"],
            help="Space-separated words. Only incidents whose title or description contains at least one, ignoring "
                 f"case. The CLI applies them to the incidents the agent returns, up to {MAX_PREVIEW_TOP + 1}, since "
                 "the agent's incident query ignores keywords along with match criteria.",
        )
        schema.keywords.Element = AAZStrArg()
        _add_response_plan_match_args(schema)
        schema.status = AAZListArg(
            options=["--status"],
            help="Space-separated incident statuses, ignoring case. Default: all. The incident platform decides "
                 "what each matches, which can differ from the status the list shows.",
        )
        schema.status.Element = AAZStrArg()
        schema.days = AAZIntArg(
            options=["--days"],
            help="How many days back to look.",
            default=PREVIEW_DAYS,
            fmt=AAZIntArgFormat(minimum=1),
        )
        schema.top = AAZIntArg(
            options=["--top"],
            help="Maximum number of incidents to list. If more match, a warning says so.",
            default=PREVIEW_TOP,
            fmt=AAZIntArgFormat(minimum=1, maximum=MAX_PREVIEW_TOP),
        )
        return schema

    class IncidentManagementQueryIncidents(_GeneratedResponsePlanPreview.IncidentManagementQueryIncidents):
        """aaz-dev gives the query, an open-ended object, no options, so the CLI command builds it."""

        @property
        def content(self):
            return self.ctx.sre_incident_query

    def pre_operations(self):
        name = _arg_value(self.ctx.args.name)
        if name is not None:
            _require_route_segment(name, "response plan name")
        super().pre_operations()

    def _criteria(self):
        """The match criteria the CLI command's options give, as 'response-plan create' saves them."""
        criteria = {}
        for key, attr in RESPONSE_PLAN_LIST_CRITERIA + RESPONSE_PLAN_TEXT_CRITERIA:
            if key in _AZ_MONITOR_CRITERIA:
                continue
            value = _arg_value(getattr(self.ctx.args, attr))
            if isinstance(value, list):
                value = [item for item in value if item]
            if value:
                criteria[key] = value
        return criteria

    def _execute_operations(self):
        self.pre_operations()
        args = self.ctx.args
        name = _arg_value(args.name)
        criteria = self._criteria()
        if name and criteria:
            raise MutuallyExclusiveArgumentError(
                "--name previews the saved plan with its own criteria, so it doesn't take the match options. Leave "
                "out --name to preview the options, or the options to preview the plan.")
        if name:
            properties = (self._call(_ResponsePlanShowFilter, name=name) or {}).get("properties")
            criteria, left_out = _plan_criteria(properties if isinstance(properties, dict) else {})
            if left_out:
                logger.warning(
                    "The preview leaves out the plan's Azure Monitor criteria (%s), which the agent's incident query "
                    "doesn't apply, so the list can include incidents the plan wouldn't take.", ", ".join(left_out))
        top = _arg_value(args.top)
        # In a live check, the query ignored Keywords whenever it had a Filter, and without one it matched only the
        # first keyword against the title. So the CLI applies --keywords itself, to the largest page the query gives.
        # Otherwise asking for one incident more than --top shows whether there are more.
        keywords = [word.lower() for word in _arg_value(args.keywords) or [] if word]
        page_size = MAX_PREVIEW_TOP + 1 if keywords else top + 1
        # The query needs a filter or keywords; an empty filter matches every incident, as a plan without criteria
        # does.
        query = {"Filter": criteria, "DurationInDays": _arg_value(args.days), "PageSize": page_size, "PageNumber": 1}
        statuses = [status for status in _arg_value(args.status) or [] if status]
        if statuses:
            query["Statuses"] = statuses
        self.ctx.sre_incident_query = query
        try:
            self.IncidentManagementQueryIncidents(ctx=self.ctx)()
        except HttpResponseError as ex:
            refused = _refused_filter_fields(ex, criteria) if name else []
            if not refused:
                raise
            logger.warning(
                "The agent's incident query doesn't take the plan's %s, so the preview leaves %s out, and the list "
                "can include incidents the plan wouldn't take.", ", ".join(refused),
                "it" if len(refused) == 1 else "them")
            for key in refused:
                del criteria[key]
            self.IncidentManagementQueryIncidents(ctx=self.ctx)()
        result = self.ctx.vars.instance.to_serialized_data() or {}
        incidents = [item for item in result.get("items") or [] if isinstance(item, dict)]
        if keywords:
            if len(incidents) >= page_size:
                logger.warning(
                    "The agent returned %s incidents from the last %s days, the most it returns at once, so "
                    "--keywords searched only those. Narrow the preview with --days or the match options.",
                    len(incidents), _arg_value(args.days))
            incidents = [item for item in incidents if _contains_keyword(item, keywords)]
        if len(incidents) > top:
            logger.warning("More incidents match than the %s listed. Run the CLI command with a larger --top to list "
                           "more.", top)
        incidents.sort(key=lambda item: str(item.get("createdAt") or ""), reverse=True)
        self._incidents = incidents[:top]
        self.post_operations()

    def _output(self, *args, **kwargs):
        return self._incidents

    def _general_error(self, status, message, page):
        if status == 500 and message and "failed to query incidents" in message.lower():
            # The service gave this for every well-formed query on an agent without an incident platform.
            return AzureInternalError(
                f"The agent couldn't query incidents (500: {message}). It answers this way when it has no incident "
                "platform. " + self._hint(
                    "'az sre agent show' shows properties.incidentManagementConfiguration, and 'az sre agent update "
                    "--incident-management-configuration' connects one.",
                    "Check with the agent's owner that it has one."))
        return super()._general_error(status, message, page)


# The SRE Agent portal in Azure's public cloud, for a live report's link.
_SRE_PORTAL = "https://sre.azure.com"


def _endpoint_agent_name(endpoint):
    """The agent's name from its endpoint, https://<name>--<hash>.<...>.azuresre.ai, as the portal reads it when it
    has no resource ID for the agent."""
    label = (urlparse(endpoint).hostname or "").split(".")[0]
    return label.rsplit("--", 1)[0] if "--" in label else label


class _OnLiveReports:
    """For the live-report CLI commands. The agent's API takes the agent's name in the route. The CLI command fills it
    in from --agent-name, or else, with --agent-url, from the endpoint, as the portal does; the route ignores its
    case. A 404 names the report.

    Put it before _AgentDataPlaneCommand in the bases, so that its _not_found replaces _AgentDataPlaneCommand's. Its
    hooks call super(), so the hooks of the classes after it still run."""

    @classmethod
    def _build_arguments_schema(cls, *args, **kwargs):
        if cls._args_schema is not None:
            return cls._args_schema
        schema = super()._build_arguments_schema(*args, **kwargs)
        schema.agent_id._registered = False
        schema.agent_id._required = False
        return schema

    def pre_operations(self):
        report_id = _optional_arg(self.ctx.args, "report_id")
        if report_id is not None:
            _require_route_segment(report_id, "report ID")
        super().pre_operations()
        # A CLI command that _call runs on another's behalf gets the name that one found, since it has only the
        # endpoint.
        if not _optional_arg(self.ctx.args, "agent_id"):
            name = None if self._agent_url_given() else _arg_value(self.ctx.args.agent_name)
            self.ctx.args.agent_id = name or _endpoint_agent_name(self.ctx.sre_agent_endpoint)

    def _not_found(self, message):
        report_id = _optional_arg(self.ctx.args, "report_id")
        if not report_id:
            return super()._not_found(message)
        return ResourceNotFoundError(
            f"Live report '{report_id}' wasn't found on the agent. 'az sre live-report list' lists its reports.")


class LiveReportList(_OnLiveReports, _AgentDataPlaneCommand, _GeneratedLiveReportList):
    pass


class LiveReportShow(_OnLiveReports, _AgentDataPlaneCommand, _GeneratedLiveReportShow):

    ROLES = LIVE_REPORT_ROLES

    def _link(self, report_id):
        """The report's link in the SRE Agent portal, as its Copy link to report gives it, or None outside Azure's
        public cloud, whose portal the CLI doesn't know."""
        if self.cli_ctx.cloud.name != "AzureCloud":
            return None
        report = quote(report_id, safe="")
        endpoint = self.ctx.sre_agent_endpoint
        if self._agent_url_given():
            label = (urlparse(endpoint).hostname or "").split(".")[0]
            return (f"{_SRE_PORTAL}/externalagents/{quote(label, safe='')}/?agentUrl={quote(endpoint, safe='')}"
                    f"#/views/liveReports/{report}")
        agent = (f"/subscriptions/{self.ctx.subscription_id}/resourceGroups/{_arg_value(self.ctx.args.resource_group)}"
                 f"/providers/Microsoft.App/agents/{_arg_value(self.ctx.args.agent_name)}")
        return f"{_SRE_PORTAL}/agents{agent}/views/liveReports/{report}"

    def _output(self, *args, **kwargs):
        # The service also returns the current version's HTML, which 'live-report download' saves.
        report = (super()._output(*args, **kwargs) or {}).get("report")
        report = report if isinstance(report, dict) else {}
        return {**report, "link": self._link(report.get("id") or _arg_value(self.ctx.args.report_id))}


class LiveReportListVersions(_OnLiveReports, _AgentDataPlaneCommand, _GeneratedLiveReportListVersions):

    ROLES = LIVE_REPORT_ROLES


class LiveReportDownload(_SavesFile, _OnLiveReports, _AgentDataPlaneCommand, _GeneratedLiveReportDownload):

    ROLES = LIVE_REPORT_ROLES
    _result = None

    @classmethod
    def _build_arguments_schema(cls, *args, **kwargs):
        if cls._args_schema is not None:
            return cls._args_schema
        schema = super()._build_arguments_schema(*args, **kwargs)
        # Without it, the CLI command reads the report's current version.
        schema.version._required = False
        return schema

    def pre_operations(self):
        # Before any request, even the lookup of the agent's endpoint.
        self._file_path()
        super().pre_operations()
        if _arg_value(self.ctx.args.version) is None:
            report_id = _arg_value(self.ctx.args.report_id)
            version = (self._call(LiveReportShow, report_id=report_id, agent_id=_arg_value(self.ctx.args.agent_id))
                       or {}).get("currentVersionNumber")
            if not isinstance(version, int):
                raise CLIError(f"The agent didn't give live report '{report_id}'s current version. Name one with "
                               "--version: 'az sre live-report list-versions' lists them.")
            self.ctx.args.version = version

    def post_operations(self):
        super().post_operations()
        version = self.ctx.vars.instance.to_serialized_data() or {}
        html = version.get("html")
        if not isinstance(html, str):
            raise CLIError(f"The agent returned no HTML for version {_arg_value(self.ctx.args.version)} of live "
                           f"report '{_arg_value(self.ctx.args.report_id)}'.")
        content = html.encode("utf-8")
        self._result = {"file": self._save(content), "size": len(content), "versionNumber": version.get("versionNumber")}

    def _output(self, *args, **kwargs):
        return self._result

    def _not_found(self, message):
        report_id = _arg_value(self.ctx.args.report_id)
        return ResourceNotFoundError(
            f"Live report '{report_id}' wasn't found on the agent, or it has no version "
            f"{_arg_value(self.ctx.args.version)}. 'az sre live-report list-versions --report-id {report_id}' "
            "lists its versions.")
