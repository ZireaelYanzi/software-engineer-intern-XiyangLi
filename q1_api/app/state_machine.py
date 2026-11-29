"""Case statuses and the single table of legal status transitions.

Every status change in the application goes through `next_status`, so this
module is the only place that decides what may happen to a case.

The review has two stages, so two different people check each case
(the "four-eyes" principle):
- Stage 1: a reviewer compares the CSV data with the fields OCR read from the ID scan.
- Stage 2: a second reviewer makes the final decision on a stage-1-approved case.
Only stage-2-approved cases are exported to the account-opening service.

Lifecycle:
    pending --ocr_succeed--> ocr_done --stage1_approve--> stage1_approved
        --stage2_approve--> stage2_approved --export--> exported
    pending --ocr_fail--> ocr_failed --ocr_retry--> pending
    ocr_done --stage1_reject--> stage1_rejected          (final)
    stage1_approved --stage2_reject--> stage2_rejected   (final)
"""
from enum import Enum


# Subclassing `str` makes each member a real string, so Status.PENDING == "pending",
# it is stored in SQLite as "pending", and FastAPI writes it to JSON as "pending".
class Status(str, Enum):
    PENDING = "pending"  # imported, waiting for OCR
    OCR_DONE = "ocr_done"  # OCR read the scan; waiting for stage 1 review
    OCR_FAILED = "ocr_failed"  # OCR could not read the scan or the service kept failing
    STAGE1_APPROVED = "stage1_approved"  # waiting for stage 2 review
    STAGE1_REJECTED = "stage1_rejected"  # final
    STAGE2_APPROVED = "stage2_approved"  # waiting to be exported
    STAGE2_REJECTED = "stage2_rejected"  # final
    EXPORTED = "exported"  # included in an export file; final


class Action(str, Enum):
    OCR_SUCCEED = "ocr_succeed"  # done by the OCR worker (ocr.py)
    OCR_FAIL = "ocr_fail"  # done by the OCR worker
    OCR_RETRY = "ocr_retry"  # done by POST /process?retry_failed=true
    STAGE1_APPROVE = "stage1_approve"  # done by a reviewer (POST /api/cases/{id}/review)
    STAGE1_REJECT = "stage1_reject"
    STAGE2_APPROVE = "stage2_approve"
    STAGE2_REJECT = "stage2_reject"
    EXPORT = "export"  # done by POST /api/batches/{id}/export (exports.py)


# (current status, action) -> new status. Any pair not listed is illegal.
# Keeping every rule in one table means all the rules can be read in one place,
# and the error messages below are worked out from this table, so they can never
# disagree with it.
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
# Statuses not listed (pending, ocr_done, ocr_failed) have decided no stage yet, i.e. 0.
_DECIDED_STAGE = {
    Status.STAGE1_APPROVED: 1,
    Status.STAGE1_REJECTED: 1,
    Status.STAGE2_APPROVED: 2,
    Status.STAGE2_REJECTED: 2,
    Status.EXPORTED: 2,
}


class InvalidTransition(Exception):
    """Raised when an action is not allowed from the case's current status.

    main.py turns it into an HTTP 409 Conflict response with `reason` as the detail.
    """

    def __init__(self, current: Status, action: Action, reason: str):
        super().__init__(reason)
        self.current = current
        self.action = action
        self.reason = reason


def review_action(stage: int, decision: str) -> Action:
    """Map an API review request, such as stage 1 + "approve", to its action."""
    # f"stage{1}_{'approve'}" is "stage1_approve"; Action("stage1_approve") looks up that member.
    return Action(f"stage{stage}_{decision}")


def next_status(current: Status, action: Action) -> Status:
    """Return the status after `action`, or raise InvalidTransition with a reason."""
    try:
        return TRANSITIONS[(current, action)]
    except KeyError:
        # `from None` hides the KeyError, so the error shown is only the clear reason.
        raise InvalidTransition(current, action, _explain(current, action)) from None


def _explain(current: Status, action: Action) -> str:
    """Build a human-readable reason why `action` is not allowed from `current`.

    Examples of the messages returned:
      stage 1 approve on stage1_approved:
        "stage 1 decision already recorded; case is 'stage1_approved'"
      stage 2 approve on ocr_done:
        "stage 2 review requires status 'stage1_approved'; case is 'ocr_done'"
      stage 2 approve on stage1_rejected:
        "stage 2 review requires status 'stage1_approved'; case is 'stage1_rejected'
         (no further changes are allowed)"
    """
    # Which review stage is this action? None for non-review actions such as export.
    stage = REVIEW_STAGE.get(action)

    # Case 1: this stage (or a later one) is already decided. The usual cause is two
    # reviewers deciding at the same time, or a double click, so say exactly that.
    if stage is not None and _DECIDED_STAGE.get(current, 0) >= stage:
        return f"stage {stage} decision already recorded; case is '{current.value}'"

    # Case 2: name the status(es) this action needs, found by scanning the table for
    # every rule that uses this action.
    required = " or ".join(f"'{s.value}'" for (s, a) in TRANSITIONS if a == action)
    # "stage 2 review" for review actions; otherwise the action name with spaces ("ocr succeed").
    what = f"stage {stage} review" if stage else action.value.replace("_", " ")
    reason = f"{what} requires status {required}; case is '{current.value}'"

    # Final statuses never appear as the starting status of a rule: nothing can happen to them.
    if not any(s == current for (s, _) in TRANSITIONS):
        reason += " (no further changes are allowed)"
    return reason
