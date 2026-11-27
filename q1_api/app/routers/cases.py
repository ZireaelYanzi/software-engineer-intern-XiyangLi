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
    action = review_action(body.stage, body.decision)
    return repository.transition_case(conn, case_id, action)
