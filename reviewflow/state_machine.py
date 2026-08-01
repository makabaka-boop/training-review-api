"""Version lifecycle state machine.

Allowed states: draft, under_review, approved, published, withdrawn.

Transition rules (enforced centrally so views/services never mutate status
directly):

    draft         --submit-->   under_review
    under_review  --approve-->  approved
    under_review  --reject-->   draft
    approved      --publish-->  published
    approved      --reject-->   draft        (send a rejected approval back)
    published     --withdraw--> withdrawn

Key guarantees requested by the spec:
  * only an ``approved`` version can be published;
  * a version that has been published then withdrawn can NEVER be approved
    again (``withdrawn`` is terminal — no outgoing transitions).
"""
from .errors import InvalidTransitionError
from .models import VersionStatus

S = VersionStatus

# action -> (allowed source states, destination state)
TRANSITIONS = {
    "submit": ({S.DRAFT}, S.UNDER_REVIEW),
    "approve": ({S.UNDER_REVIEW}, S.APPROVED),
    "reject": ({S.UNDER_REVIEW, S.APPROVED}, S.DRAFT),
    "publish": ({S.APPROVED}, S.PUBLISHED),
    "withdraw": ({S.PUBLISHED}, S.WITHDRAWN),
}

# Human-friendly explanation used in error messages per action.
_ACTION_HINT = {
    "submit": "only a draft version can be submitted for review",
    "approve": "only a version under review can be approved",
    "reject": "only a version under review or approved can be rejected",
    "publish": "only an approved version can be published",
    "withdraw": "only a published version can be withdrawn",
}


def can_transition(current_status, action):
    """Return True if ``action`` is legal from ``current_status``."""
    rule = TRANSITIONS.get(action)
    if rule is None:
        return False
    allowed_sources, _dest = rule
    return current_status in allowed_sources


def next_status(current_status, action):
    """Return the destination status for a legal transition or raise.

    Raises :class:`InvalidTransitionError` (HTTP 409) when the action is not
    permitted from the current status.
    """
    rule = TRANSITIONS.get(action)
    if rule is None:
        raise InvalidTransitionError(f"Unknown action '{action}'.")
    allowed_sources, dest = rule
    if current_status not in allowed_sources:
        hint = _ACTION_HINT.get(action, "transition not allowed")
        raise InvalidTransitionError(
            f"Cannot '{action}' a version in status '{current_status}': {hint}.",
            details={
                "action": action,
                "current_status": current_status,
                "allowed_from": sorted(str(s) for s in allowed_sources),
            },
        )
    return dest
