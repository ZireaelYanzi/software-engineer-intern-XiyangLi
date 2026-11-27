"""Case statuses and the single table of legal status transitions.

Every status change in the application goes through `next_status`, so this
module is the only place that decides what may happen to a case.
"""
from enum import Enum


class Status(str, Enum):
    PENDING = "pending"
    OCR_DONE = "ocr_done"
    OCR_FAILED = "ocr_failed"
    STAGE1_APPROVED = "stage1_approved"
    STAGE1_REJECTED = "stage1_rejected"
    STAGE2_APPROVED = "stage2_approved"
    STAGE2_REJECTED = "stage2_rejected"
    EXPORTED = "exported"


class Action(str, Enum):
    OCR_SUCCEED = "ocr_succeed"
    OCR_FAIL = "ocr_fail"
    OCR_RETRY = "ocr_retry"
    STAGE1_APPROVE = "stage1_approve"
    STAGE1_REJECT = "stage1_reject"
    STAGE2_APPROVE = "stage2_approve"
    STAGE2_REJECT = "stage2_reject"
    EXPORT = "export"


# (current status, action) -> new status. Any pair not listed is illegal.
TRANSITIONS: dict[tuple[Status, Action], Status] = {
    (Status.PENDING, Action.OCR_SUCCEED): Status.OCR_DONE,
    (Status.PENDING, Action.OCR_FAIL): Status.OCR_FAILED,
    # Staff re-queue a failure after the OCR service recovers. Which failures may
    # be re-queued (not unreadable scans) is decided by repository.requeue_retryable.
    (Status.OCR_FAILED, Action.OCR_RETRY): Status.PENDING,
    (Status.OCR_DONE, Action.STAGE1_APPROVE): Status.STAGE1_APPROVED,
    (Status.OCR_DONE, Action.STAGE1_REJECT): Status.STAGE1_REJECTED,
    (Status.STAGE1_APPROVED, Action.STAGE2_APPROVE): Status.STAGE2_APPROVED,
    (Status.STAGE1_APPROVED, Action.STAGE2_REJECT): Status.STAGE2_REJECTED,
    (Status.STAGE2_APPROVED, Action.EXPORT): Status.EXPORTED,
}

# Review stage that each review action belongs to.
REVIEW_STAGE = {
    Action.STAGE1_APPROVE: 1,
    Action.STAGE1_REJECT: 1,
    Action.STAGE2_APPROVE: 2,
    Action.STAGE2_REJECT: 2,
}

# Highest review stage already decided for a case in each status.
_DECIDED_STAGE = {
    Status.STAGE1_APPROVED: 1,
    Status.STAGE1_REJECTED: 1,
    Status.STAGE2_APPROVED: 2,
    Status.STAGE2_REJECTED: 2,
    Status.EXPORTED: 2,
}


class InvalidTransition(Exception):
    """Raised when an action is not allowed from the case's current status."""

    def __init__(self, current: Status, action: Action, reason: str):
        super().__init__(reason)
        self.current = current
        self.action = action
        self.reason = reason


def review_action(stage: int, decision: str) -> Action:
    """Map an API review request, such as stage 1 + "approve", to its action."""
    return Action(f"stage{stage}_{decision}")


def next_status(current: Status, action: Action) -> Status:
    """Return the status after `action`, or raise InvalidTransition with a reason."""
    try:
        return TRANSITIONS[(current, action)]
    except KeyError:
        raise InvalidTransition(current, action, _explain(current, action)) from None


def _explain(current: Status, action: Action) -> str:
    stage = REVIEW_STAGE.get(action)
    if stage is not None and _DECIDED_STAGE.get(current, 0) >= stage:
        return f"stage {stage} decision already recorded; case is '{current.value}'"

    required = " or ".join(f"'{s.value}'" for (s, a) in TRANSITIONS if a == action)
    what = f"stage {stage} review" if stage else action.value.replace("_", " ")
    reason = f"{what} requires status {required}; case is '{current.value}'"
    if not any(s == current for (s, _) in TRANSITIONS):
        reason += " (no further changes are allowed)"
    return reason
