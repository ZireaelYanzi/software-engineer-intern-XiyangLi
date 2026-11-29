"""Case endpoints: stage 1 and stage 2 review decisions."""
import sqlite3

from fastapi import APIRouter, Depends

from .. import repository
from ..db import get_db
from ..schemas import CaseOut, ReviewRequest
from ..state_machine import review_action

router = APIRouter(prefix="/api/cases", tags=["cases"])


@router.post(
    "/{case_id}/review",
    response_model=CaseOut,
    responses={409: {"description": "The case's status does not allow this review decision"}},
)
def review_case(case_id: int, body: ReviewRequest, conn: sqlite3.Connection = Depends(get_db)):
    """Record a review decision, for example {"stage": 1, "decision": "approve"}.

    The endpoint is short on purpose: FastAPI has already checked the body
    against ReviewRequest (422 if malformed), and every rule about which
    decision is allowed lives in the state machine (409 if not allowed).
    """
    action = review_action(body.stage, body.decision)  # e.g. Action.STAGE1_APPROVE
    return repository.transition_case(conn, case_id, action)
