# --------------------------------------------------------------------------------------------
# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License. See License.txt in the project root for license information.
# --------------------------------------------------------------------------------------------
"""Help text and values that scripts/generate_sre_extension.py puts in the generated data-plane commands, and that
data_plane.py uses too. This module imports nothing, so the generator loads it by path without Azure CLI, as it loads
roles.py."""

# The end of the help of an option that takes free text. AAZ reads a value that starts with a single quote, or is
# exactly null or ??, as shorthand syntax, and the page says how to pass one as written.
TEXT_VALUES_NOTE = ("To pass a value that starts with ' or is exactly null or ??, see "
                    "https://github.com/charan-kamasani/az-sre-ext/blob/master/docs/text-values.md.")

# The default of 'thread list --orderby'. Without orderby, the service lists the oldest threads first.
DEFAULT_THREAD_ORDER = "modifiedTimestamp desc"

# Fields 'thread list --filter' can filter on, as its help and the error for a filter the agent couldn't run name them.
THREAD_FILTER_FIELDS = "source, title, id, incidentId, incidentStatus, threadOrigin, agentMode, favorite and modelTier"
