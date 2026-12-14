# --------------------------------------------------------------------------------------------
# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License. See License.txt in the project root for license information.
# --------------------------------------------------------------------------------------------
"""The built-in SRE Agent roles. This module imports nothing, so scripts/generate_sre_extension.py loads it without
Azure CLI and names the same roles in the CLI commands' help that the CLI commands name in a 403."""

# Each role by the name 'az sre access grant --role' takes, in the order its help lists them. The full role name
# starts with "SRE Agent ".
ROLES = {
    "admin": "Administrator",
    "user": "Standard User",
    "author": "Author",
    "reader": "Reader",
}

# The roles that each data-plane route allows, from the built-in role definitions, whose data permissions the Roles
# section of docs/data-plane-commands.md lists. They aren't nested, so each tuple names every role that works. A 403
# suggests granting the first one.
READ_ROLES = ("reader", "user", "author", "admin")
WRITE_ROLES = ("user", "admin")
ADMIN_ROLES = ("admin",)
MEMORY_READ_ROLES = ("reader", "user", "admin")
SCHEDULED_TASK_ROLES = ("user", "admin")
CONNECTOR_READ_ROLES = ("user", "author", "admin")
CONNECTOR_WRITE_ROLES = ("author", "admin")
# A live report's own routes: show, its versions and its HTML. Only Reader and Administrator have been checked, so
# these name only those two, until Standard User and Author are (the plan's Still open).
LIVE_REPORT_ROLES = ("reader", "admin")


def role_names(roles, prefix=""):
    """The roles' names as "A, B or C", each after prefix, such as "SRE Agent "."""
    names = [prefix + ROLES[role] for role in roles]
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} or {names[-1]}"


# The end of a data-plane CLI command's help: what it needs to run.
READ_ROLE_HELP = f"Needs a running agent and any SRE Agent role on it: {role_names(READ_ROLES)}."
WRITE_ROLE_HELP = f"Needs a running agent and the SRE Agent {role_names(WRITE_ROLES)} role on it."
ADMIN_ROLE_HELP = f"Needs a running agent and the SRE Agent {role_names(ADMIN_ROLES)} role on it."
MEMORY_READ_ROLE_HELP = f"Needs a running agent and the SRE Agent {role_names(MEMORY_READ_ROLES)} role on it."
SCHEDULED_TASK_ROLE_HELP = f"Needs a running agent and the SRE Agent {role_names(SCHEDULED_TASK_ROLES)} role on it."
CONNECTOR_READ_ROLE_HELP = f"Needs a running agent and the SRE Agent {role_names(CONNECTOR_READ_ROLES)} role on it."
CONNECTOR_WRITE_ROLE_HELP = f"Needs a running agent and the SRE Agent {role_names(CONNECTOR_WRITE_ROLES)} role on it."
LIVE_REPORT_ROLE_HELP = f"Needs a running agent and the SRE Agent {role_names(LIVE_REPORT_ROLES)} role on it."
