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
# has run; its help gives it in minutes. In the live runs, the service answered a decision that runs the agent command
# with the caller's permissions only after it had run the agent command, or with an answer that it hadn't, and for an
# agent command that ran longer than about 100 seconds, a gateway answered 504 while it ran on. So that request's read
# timeout is the same, and the wait for the agent command's status after it gets what's left. A decision that runs a
# tool call with the caller's permissions (Authorized) gets the same read timeout. For a tool call, the waits for its
# record to show the decision, and for the agent command the agent starts for it to appear, start and run, get what's
# left too.
APPROVAL_TIMEOUT_SECONDS = 600

# How long, in seconds, the CLI commands wait for something that usually happens within seconds:
# - 'thread wait', for the agent to start on the last message, counted from the wait's start or from its last check
#   that saw an approved agent command run;
# - 'thread wait' and 'thread send', for a thread that reads PendingApproval with nothing waiting or running to go on;
# - 'approval approve', for the approved agent command to start running, counted from the end of the decision's
#   request. For a tool call, that includes the waits for its record to show the decision and for the agent command
#   the agent starts for it to appear;
# - 'approval approve' and 'reject', for the agent command's status to move from the one before the decision, when the
#   agent's answer doesn't settle it.
# The help of 'thread wait', 'thread send' and 'approval approve' gives it.
NOT_STARTED_SECONDS = 60

# The default of 'thread cancel --timeout': how long, in seconds, it checks the thread for the agent to stop working on
# it, while the thread reads Processing, or PendingApproval while an approved agent command runs or with nothing
# waiting. Its help gives it.
CANCEL_SECONDS = 60

# How long, in seconds, 'thread wait' checks again when the thread reads Idle or Waiting with no reply listed after the
# last message, before it prints the reply as it is with a warning. It limits that wait in 'thread wait', where it never
# goes past --timeout, and so in the wait of 'thread create' and 'thread send'. No live run recorded such a read after
# Processing: in the run aimed at it, each answer's timeStamp, which the service sets when the message completes, came
# 0.04 to 0.47 seconds before the first Idle read, and a window shorter than the gaps between its reads, about 0.3
# seconds, couldn't be ruled out. The help of 'thread wait' gives it.
REPLY_GRACE_SECONDS = 5

# What 'thread delete' and 'knowledge file delete' say before they delete: their questions start with it, and so do
# their errors without a terminal. A {name} in braces is the value of that argument, which data_plane.py fills in
# through _asks_first. A live report the agent wrote in a thread keeps its link to the thread.
THREAD_DELETE_WARNING = (
    "Deleting thread '{thread_id}' also deletes the scheduled tasks that run in it, and the live reports the agent "
    "wrote in it keep pointing to the deleted thread.")
KNOWLEDGE_FILE_DELETE_WARNING = "The agent will no longer find the content of '{name}'."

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
