# --------------------------------------------------------------------------------------------
# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License. See License.txt in the project root for license information.
#
# -o table transformers for commands whose default az auto-table output is
# either unreadable or uses an internal wire value a user wouldn't
# recognize from the portal:
#   - 'sre access list' / 'sre managed-resource list': raw 'az role
#     assignment list' results, a dozen-plus top-level string fields and no
#     nesting, so az's default auto-table dumps every one of them as a
#     column -- confirmed live to wrap into an unreadable wall of text in a
#     normal terminal width.
#   - 'sre connector list' / 'sre connector show': properties.
#     dataConnectorType is an internal wire value (e.g. 'KustoClient') that
#     does not appear anywhere in the portal UI, which only ever shows the
#     display name (e.g. 'Azure Data Explorer') -- confirmed a source of
#     user confusion, so -o table resolves it to the portal name.
#   - 'sre thread list', 'thread create --no-wait', 'thread
#     list-needs-attention', 'incident list', 'incident create', 'incident
#     show', 'approval list' and 'live-report list': az's default table
#     leaves out every field named id, so it showed no thread, approval or
#     report ID to act on, and it showed the threads' evaluatedTimestamp and
#     trajectoryGeneratedTimestamp, which read 0001-01-01T00:00:00 on every
#     thread seen. Their tables show the IDs in columns named after the
#     options that take them, such as ThreadId for --thread-id. 'sre
#     approval list' also shows each agent command, shortened, since the
#     agent's description of it is often as general as "Updating Azure
#     resource".
#   - 'sre incident count': az's default table leaves out lists, and both
#     of its counts are lists, so it showed nothing. Its table has a row per
#     count.
#   - 'sre thread hook list' and 'response-plan preview': az's default table
#     shows every field, such as each hook's long description and each Azure
#     Monitor incident's resource IDs, too wide for a terminal.
# Every other 'sre ... list' command (hook, knowledge, tool, skill, plugin,
# automation, incident-filter) returns a generic Microsoft.App/agents/*
# extension resource with no such wire-name mismatch, which already
# renders narrow/legible and does not need a transformer here.
# --------------------------------------------------------------------------------------------
from collections import OrderedDict

from .custom import CONNECTOR_TYPE_PORTAL_NAMES
from .data_plane import _shown


def _short_timestamp(value):
    """Trim an ARM ISO-8601 timestamp's fractional seconds for compact display,
    e.g. '2026-11-03T18:10:42.126877+00:00' -> '2026-11-03T18:10:42Z'.
    Assumes UTC ('+00:00'), which is what this RP always returns.
    """
    if not value:
        return value
    return value.split(".", 1)[0].split("+", 1)[0].rstrip("Z") + "Z"


def access_list_table_format(result):
    """Curated columns for 'sre access list': who has access to the agent
    itself, and what role -- the scope is always the agent, so it's omitted
    as redundant. Shows the object ID when there's no display name (names
    are only filled in with --show-names).
    """
    return [
        OrderedDict([
            ("Principal", item.get("principalName") or item.get("principalId")),
            ("Type", item.get("principalType")),
            ("Role", item.get("roleDefinitionName")),
            ("GrantedOn", _short_timestamp(item.get("createdOn"))),
        ])
        for item in result
    ]


def managed_resource_list_table_format(result):
    """Curated columns for 'sre managed-resource list': what external scope
    the agent's own identity can reach, and with what role -- the
    principal here is always the agent's own identity, so PrincipalName
    (a GUID/app-id, not human-readable) is omitted as noise. ManagedResource
    says whether the scope is on the portal's Managed resources page; a
    managed resource without a listed role assignment has only that and its
    scope.
    """
    return [
        OrderedDict([
            ("Scope", item.get("scope")),
            ("Role", item.get("roleDefinitionName")),
            ("ManagedResource", item.get("managedResource")),
            ("PrincipalType", item.get("principalType")),
            ("GrantedOn", _short_timestamp(item.get("createdOn"))),
        ])
        for item in result
    ]


def _connector_row(item):
    """Curated row for a single connector: resolves the raw
    properties.dataConnectorType wire value (e.g. 'KustoClient') to the
    real portal display name (e.g. 'Azure Data Explorer') so -o table
    output matches what a user actually sees in the portal, instead of
    the internal API name that caused confusion (see CONNECTOR_TYPE_
    PORTAL_NAMES in custom.py). Only -o table is affected -- -o json/yaml
    continue to return the raw dataConnectorType unchanged, since scripts
    rely on that exact wire value. Types with no confirmed portal display
    name (the 14 unlocked 2026-11-02, plus the 4 Knowledge* types) fall
    back to showing the wire value as-is.
    """
    if not isinstance(item, dict):
        return item
    properties = item.get("properties") or {}
    wire_type = properties.get("dataConnectorType")
    return OrderedDict([
        ("Name", item.get("name")),
        ("Type", CONNECTOR_TYPE_PORTAL_NAMES.get(wire_type, wire_type)),
        ("ProvisioningState", properties.get("provisioningState")),
        ("ConsentStatus", item.get("consentStatus")),
    ])


def connector_list_table_format(result):
    """Curated columns for 'sre connector list' -o table."""
    return [_connector_row(item) for item in result]


def connector_show_table_format(result):
    """Curated columns for 'sre connector show' -o table."""
    return _connector_row(result)


def _priority_text(priorities):
    """IcM stores priorities as numbers, and ARM may echo an unset list as null."""
    if isinstance(priorities, list):
        return ", ".join(str(p) for p in priorities if p is not None) or "All"
    return str(priorities) if priorities not in (None, "") else "All"


def response_plan_list_table_format(result):
    """Curated columns for 'sre response-plan list' -o table (mirrors the portal grid)."""
    rows = []
    for item in result:
        item = item if isinstance(item, dict) else {}
        props = item.get("properties")
        props = props if isinstance(props, dict) else {}
        rows.append(OrderedDict([
            ("Name", item.get("name")),
            ("Enabled", props.get("isEnabled")),
            ("Platform", props.get("incidentPlatform")),
            ("Subagent", props.get("handlingAgent")),
            ("Priority", _priority_text(props.get("priorities"))),
            ("Mode", props.get("agentMode")),
        ]))
    return rows


def _row(*columns):
    """A table row with its (name, value) columns in this order. Azure CLI leaves out a cell whose value is None, and
    the header takes each column from the first row that has it, so a missing value becomes an empty cell."""
    return OrderedDict((name, "" if value is None else value) for name, value in columns)


def _thread_row(thread):
    """A thread's row: the ID the other 'sre thread' CLI commands take, where the thread came from, when it was last
    active, and its title."""
    return _row(("ThreadId", thread.get("id")),
                ("Source", thread.get("source")),
                ("Modified", _short_timestamp(thread.get("modifiedTimestamp"))),
                ("Title", thread.get("title")))


def thread_list_table_format(result):
    """Curated columns for 'sre thread list' -o table, a row per thread (see _thread_row)."""
    return [_thread_row(item) for item in result]


def thread_create_table_format(result):
    """Curated columns for 'sre thread create' -o table. With --no-wait, the CLI command prints the new thread,
    shown in the columns of 'sre thread list' for its ID. Otherwise it prints the agent's reply with the thread's ID,
    shown as Azure CLI's default table shows it for 'sre thread wait' and 'send': its fields in alphabetical order.
    Both have a threadId, so the reply tells them apart."""
    if "reply" in result:
        return OrderedDict(sorted(result.items()))
    return _thread_row(result)


# What the needs-attention table shows as the ApprovalId of an item that waits for an approval but names no agent
# command, such as a tool approval. In a live check, a tool approval's item had pendingOn Approval and executionId
# null, and nothing else that identifies the approval. 'approval list' lists it with its ID, which the table would need
# a read of each such thread's messages to find.
_SEE_APPROVAL_LIST = "(see az sre approval list)"


def needs_attention_table_format(result):
    """Curated columns for 'sre thread list-needs-attention' -o table: the item's thread, the ID of an agent command
    waiting for approval, which 'sre approval approve' and 'reject' take, or for another approval, such as a tool
    approval's, where to find it, what the item waits for, and the thread's title."""
    def approval_id(item):
        if item.get("executionId") or "approval" not in str(item.get("pendingOn") or "").lower():
            return item.get("executionId")
        return _SEE_APPROVAL_LIST
    return [
        _row(("ThreadId", item.get("threadId")),
             ("ApprovalId", approval_id(item)),
             ("PendingOn", item.get("pendingOn")),
             ("Title", item.get("title")))
        for item in result
    ]


def _incident_row(thread):
    """An incident's row: its thread's ID, the incident's ID on its incident platform, which an incident thread holds
    under status.incidentStatus, the incident's status under incidentDetails, which is what 'sre incident list
    --status' matches and 'sre incident count' counts, when the thread was last active, and its title."""
    status = thread.get("status")
    incident = status.get("incidentStatus") if isinstance(status, dict) else None
    incident = incident if isinstance(incident, dict) else {}
    details = thread.get("incidentDetails")
    details = details if isinstance(details, dict) else {}
    return _row(("ThreadId", thread.get("id")),
                ("IncidentId", incident.get("incidentId")),
                ("Status", details.get("incidentStatus")),
                ("Modified", _short_timestamp(thread.get("modifiedTimestamp"))),
                ("Title", thread.get("title")))


def incident_list_table_format(result):
    """Curated columns for 'sre incident list' -o table, a row per incident (see _incident_row)."""
    return [_incident_row(item) for item in result]


def incident_table_format(result):
    """Curated columns for 'sre incident create' and 'sre incident show' -o table: the incident's thread, in the columns
    of 'sre incident list', for the thread ID that 'sre thread wait', 'send' and 'show' take."""
    return _incident_row(result)


def incident_count_table_format(result):
    """Curated columns for 'sre incident count' -o table: a row per count, with what it counts by, the status, and the
    number of incidents."""
    return [
        _row(("CountedBy", counted_by), ("Status", count.get("status")), ("Count", count.get("count")))
        for field, counted_by in (("incidentStatusCounts", "Incident status"),
                                  ("investigationStatusCounts", "Investigation status"))
        for count in result.get(field) or []
    ]


def approval_list_table_format(result):
    """Curated columns for 'sre approval list' -o table: the two IDs 'sre approval approve' and 'reject' take, whether
    it's an agent command or a tool call, its status, its command field, shortened, and the agent's description of
    it, which is often as general as "Updating Azure resource". -o json and the question 'approve' asks show the whole
    command field."""
    return [
        _row(("ThreadId", item.get("threadId")),
             ("ApprovalId", item.get("id")),
             ("Kind", item.get("kind")),
             ("Status", item.get("status")),
             ("Command", _short_command(item.get("command"))),
             ("Description", item.get("description")))
        for item in result
    ]


# The most characters of an agent command that a table shows.
COMMAND_WIDTH = 60


def _short_command(command):
    """An agent command's first line, with the characters that aren't printable escaped, as the questions about it
    show them, cut to COMMAND_WIDTH characters. It ends with '...' when there's more."""
    if not isinstance(command, str):
        return command
    lines = command.strip().splitlines() or [""]
    first = _shown(lines[0])
    if len(first) > COMMAND_WIDTH or len(lines) > 1:
        return first[:COMMAND_WIDTH - 3].rstrip() + "..."
    return first


def thread_hook_list_table_format(result):
    """Curated columns for 'sre thread hook list' -o table: the name 'sre thread hook enable' and 'disable' take,
    whether the hook runs in the thread, when it can, and when it runs. Each hook's description, which can be long, is
    in -o json."""
    return [
        _row(("Name", item.get("name")),
             ("IsActive", item.get("isActive")),
             ("ActivationMode", item.get("activationMode")),
             ("EventType", item.get("eventType")))
        for item in result
    ]


def response_plan_preview_table_format(result):
    """Curated columns for 'sre response-plan preview' -o table: each incident's ID on its platform, priority, status,
    when it was created, and its title. Azure Monitor's incidents have two dozen fields, several of them long resource
    IDs, which are in -o json."""
    return [
        _row(("IncidentId", item.get("id")),
             ("Priority", item.get("priority")),
             ("Status", item.get("status")),
             ("Created", _short_timestamp(item.get("createdAt"))),
             ("Title", item.get("title")))
        for item in result
    ]


def live_report_list_table_format(result):
    """Curated columns for 'sre live-report list' -o table: the report ID the other 'sre live-report' CLI commands take,
    its name, its current version, when it last changed, and the thread where the agent wrote it."""
    return [
        _row(("ReportId", item.get("id")),
             ("Name", item.get("name")),
             ("Version", item.get("currentVersionNumber")),
             ("Updated", _short_timestamp(item.get("updatedAt"))),
             ("AuthoringThreadId", item.get("authoringThreadId")))
        for item in result
    ]


# Maps AZ_NAME -> table transformer, applied in commands.py right after each
# custom.py or data_plane.py AAZCommand recipe is instantiated.
TABLE_TRANSFORMERS = {
    "sre access list": access_list_table_format,
    "sre managed-resource list": managed_resource_list_table_format,
    "sre connector list": connector_list_table_format,
    "sre connector show": connector_show_table_format,
    "sre response-plan list": response_plan_list_table_format,
    "sre thread list": thread_list_table_format,
    "sre thread create": thread_create_table_format,
    "sre thread list-needs-attention": needs_attention_table_format,
    "sre incident list": incident_list_table_format,
    "sre incident create": incident_table_format,
    "sre incident show": incident_table_format,
    "sre incident count": incident_count_table_format,
    "sre approval list": approval_list_table_format,
    "sre thread hook list": thread_hook_list_table_format,
    "sre response-plan preview": response_plan_preview_table_format,
    "sre live-report list": live_report_list_table_format,
}
