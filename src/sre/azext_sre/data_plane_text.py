# --------------------------------------------------------------------------------------------
# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License. See License.txt in the project root for license information.
# --------------------------------------------------------------------------------------------
"""Help text and values that scripts/generate_sre_extension.py puts in the generated CLI commands and groups, and
that data_plane.py or custom.py uses too. This module imports nothing, so the generator loads it by path without
Azure CLI, as it loads roles.py."""

# The end of the help of an option that takes free text. AAZ reads a value that starts with a single quote, or is
# exactly null or ??, as shorthand syntax, and Azure CLI's shorthand guide says how to pass one as written. Installed
# copies keep their help after this repository changes, so it links to that permanent page, not to docs/text-values.md.
TEXT_VALUES_NOTE = "To pass a value that starts with ' or is exactly null or ??, see https://aka.ms/cli-shorthand."

# The default of 'thread list --orderby', and the order 'incident list' and 'show' send. Without orderby, the service
# lists the oldest threads first.
DEFAULT_THREAD_ORDER = "modifiedTimestamp desc"

# Fields 'thread list --filter' can filter on, as its help and the error for a filter the agent couldn't run name them.
THREAD_FILTER_FIELDS = "source, title, id, incidentId, incidentStatus, threadOrigin, agentMode, favorite and modelTier"

# How long, in seconds, 'approval approve' waits in all, from sending the decision until the approved agent command
# has run; its help gives it in minutes. The service answers a decision that runs the agent command with the caller's
# permissions only once it has run the agent command, or found that it can't get those permissions, so that
# request's read timeout is the same, and the wait for the agent command's status after it gets what's left. A
# decision that runs a tool call with the caller's permissions (Authorized) gets the same read timeout. For a tool call,
# the waits for its record to show the decision, and for the agent command the agent starts for it to appear, start and
# run, get what's left too. And it's how long 'thread send' waits for an approved agent command that runs before it
# sends the message; its help gives that in minutes too.
APPROVAL_TIMEOUT_SECONDS = 600

# How long, in seconds, the CLI commands wait for something that usually happens within seconds:
# - 'thread wait', for the agent to start on the last message;
# - 'thread wait' and 'thread send', for a thread that reads PendingApproval with nothing waiting or running to go on;
# - 'approval approve', for the approved agent command to start running, counted from the end of the decision's
#   request. For a tool call, that includes the waits for its record to show the decision and for the agent command
#   the agent starts for it to appear;
# - 'approval approve' and 'reject', for the agent command's status to move from the one before the decision, when the
#   agent's answer doesn't settle it.
# The help of 'thread wait', 'thread send' and 'approval approve' gives it.
NOT_STARTED_SECONDS = 60

# How long, in seconds, 'thread cancel' checks the thread for the agent to stop working on it: while the thread reads
# Processing, or PendingApproval while an approved agent command runs or with nothing waiting. Its help gives it.
CANCEL_SECONDS = 60

# What 'thread delete' and 'knowledge file delete' say before they delete: in the question that --yes skips, and in
# the error without a terminal. A {name} in braces is the value of that argument, which the CLI command's class in
# data_plane.py fills in (QUESTION_ARGS). A live report the agent wrote in a thread keeps its link to the thread.
THREAD_DELETE_STATEMENT = (
    "Deleting thread '{thread_id}' also deletes the scheduled tasks that run in it, and the live reports the agent "
    "wrote in it keep pointing to the deleted thread.")
KNOWLEDGE_FILE_DELETE_STATEMENT = "The agent will no longer find the content of '{name}'."

# Who the agent's record of a decision on a tool call names, as the help of 'approval approve' and 'reject' says.
TOOL_DECISION_USER_HELP = (
    "For a tool call, the agent's record of the decision names you by your object ID: the CLI sends it, and the agent "
    "stores it as both decisionUser.userId and decisionUser.displayName. 'az sre approval show' shows that record. The "
    "portal's records name the user by an ID too: the PUID claim of the user's token, or the object ID when there's "
    "none. The agent's answer to the decision names you from your token, in decisionMakerName and decisionMakerId."
)

# The help of the groups whose class custom.py defines, which replaces the generated group when the extension loads:
# the class takes it as its docstring, and the generator gives the generated group the same help, with the lines
# after the first joined into one.
CONNECTOR_GROUP_HELP = "Connect an SRE Agent to an external data source it can query or act on."
KNOWLEDGE_GROUP_HELP = """Add files or web pages the agent can read and reason over, and search the agent's memory.

Use 'sre knowledge create --type file' or '--type webpage' to add one.
Repository knowledge sources use 'sre repo connect' instead.
"""
AUTOMATION_GROUP_HELP = """Manage agent automations.

Covers scheduled tasks and HTTP triggers. Response plans live under
'az sre response-plan' instead.
"""
SCHEDULED_TASK_GROUP_HELP = """Manage scheduled tasks that run the agent on a cron timer.

Runs the agent against a prompt, optionally bounded to a time window or
a maximum run count.
"""
RESPONSE_PLAN_GROUP_HELP = """Route incidents to a subagent (portal: Triggers & response plans).

Match criteria use ARM; linked instructions and 'sre response-plan preview'
use the agent API.
"""
