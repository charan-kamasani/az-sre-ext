# --------------------------------------------------------------------------------------------
# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License. See License.txt in the project root for license information.
# --------------------------------------------------------------------------------------------
"""Help text and values that scripts/generate_sre_extension.py puts in the generated commands and groups, and that
data_plane.py or custom.py uses too. This module imports nothing, so the generator loads it by path without Azure
CLI, as it loads roles.py."""

# The end of the help of an option that takes free text. AAZ reads a value that starts with a single quote, or is
# exactly null or ??, as shorthand syntax, and the page says how to pass one as written.
TEXT_VALUES_NOTE = ("To pass a value that starts with ' or is exactly null or ??, see "
                    "https://github.com/charan-kamasani/az-sre-ext/blob/master/docs/text-values.md.")

# The default of 'thread list --orderby', and the order 'incident list' and 'show' send. Without orderby, the service
# lists the oldest threads first.
DEFAULT_THREAD_ORDER = "modifiedTimestamp desc"

# Fields 'thread list --filter' can filter on, as its help and the error for a filter the agent couldn't run name them.
THREAD_FILTER_FIELDS = "source, title, id, incidentId, incidentStatus, threadOrigin, agentMode, favorite and modelTier"

# How long 'approval approve' waits for the approved agent command to run, in seconds; its help gives it in minutes.
# It's also the read timeout of the request that approves a command with the caller's permissions, which the service
# answers only once the command has run.
APPROVAL_TIMEOUT_SECONDS = 600

# How long 'thread cancel' checks the thread for the agent to stop, in seconds; its help gives the same time.
CANCEL_SECONDS = 60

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
