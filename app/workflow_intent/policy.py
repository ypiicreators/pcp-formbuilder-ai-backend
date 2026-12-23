"""Product rules for compiling any SOP into a workflow graph.

Change these defaults here — not in the LLM prompt — so every prompt
is compiled the same way.
"""

from __future__ import annotations

# Officer send-back: "reuse_if_same_actions" keeps the original desk when the
# revisit uses the same button set; "new_card" always clones (legacy).
OFFICER_SEND_BACK_MODE = "reuse_if_same_actions"

# Returned to Citizen is a last step. Citizen resubmit restarts at the
# first officer in the live engine; the graph has no resubmit edges.
CITIZEN_RETURN_IS_TERMINAL = True
ON_CITIZEN_RESUBMIT = "restart_workflow"

# Role tokens that may own "Send Back to Citizen" when the SOP does not
# name a specific desk. Matched against role labels / step names.
DEFAULT_CITIZEN_SEND_BACK_ROLE_TOKENS = frozenset({"sdm"})

# Same role with a different action set → another card.
SAME_ROLE_DIFFERENT_ACTIONS = "new_card"

# Always materialize these terminals when the matching action appears.
ENSURE_APPROVE_TERMINAL = True
ENSURE_REJECT_TERMINAL = True
ENSURE_CITIZEN_RETURN_TERMINAL = True

# Virtual stage key for the workflow's existing initial card on the canvas.
PORTAL_INITIAL_KEY = "portal_initial"
