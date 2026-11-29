"""Q1.2: review state machine, through the API and directly."""
import itertools

import pytest

from app import db, repository
from app.state_machine import TRANSITIONS, Action, InvalidTransition, Status, next_status

APPROVE_1 = {"stage": 1, "decision": "approve"}
REJECT_1 = {"stage": 1, "decision": "reject"}
APPROVE_2 = {"stage": 2, "decision": "approve"}
REJECT_2 = {"stage": 2, "decision": "reject"}


def review(client, case_id, body):
    return client.post(f"/api/cases/{case_id}/review", json=body)


def status_of(client, batch_id, case_id):
    items = client.get(f"/api/batches/{batch_id}/cases", params={"page_size": 100}).json()["items"]
    return next(c["status"] for c in items if c["id"] == case_id)


def test_successful_lifecycle(client, sample_batch, case_in):
    """The approval path through the API: ocr_done -> stage1_approved -> stage2_approved."""
    case_id = case_in("ocr_done")  # uploaded, then OCR succeeded

    first = review(client, case_id, APPROVE_1)
    assert first.status_code == 200 and first.json()["status"] == "stage1_approved"

    second = review(client, case_id, APPROVE_2)
    assert second.status_code == 200 and second.json()["status"] == "stage2_approved"

    counts = client.get(f"/api/batches/{sample_batch['id']}").json()["status_counts"]
    assert counts["stage2_approved"] == 1 and counts["pending"] == 42


@pytest.mark.parametrize(
    "start, body, expected",
    [("ocr_done", REJECT_1, "stage1_rejected"), ("stage1_approved", REJECT_2, "stage2_rejected")],
    ids=["stage1-reject", "stage2-reject"],
)
def test_rejection(client, case_in, start, body, expected):
    """A reviewer can reject at stage 1 and at stage 2."""
    response = review(client, case_in(start), body)
    assert response.status_code == 200 and response.json()["status"] == expected


@pytest.mark.parametrize(
    "start, body, reason",
    [
        ("pending", APPROVE_1, "stage 1 review requires status 'ocr_done'; case is 'pending'"),
        ("ocr_failed", APPROVE_1, "stage 1 review requires status 'ocr_done'; case is 'ocr_failed'"),
        ("ocr_done", APPROVE_2, "stage 2 review requires status 'stage1_approved'; case is 'ocr_done'"),
        ("stage1_approved", APPROVE_1, "stage 1 decision already recorded"),
        ("stage1_approved", REJECT_1, "stage 1 decision already recorded"),
        ("stage1_rejected", APPROVE_2, "case is 'stage1_rejected' (no further changes are allowed)"),
        ("stage2_approved", REJECT_2, "stage 2 decision already recorded"),
        ("stage2_rejected", APPROVE_2, "stage 2 decision already recorded"),
        ("exported", APPROVE_2, "stage 2 decision already recorded"),
    ],
    ids=[
        "review-before-ocr", "review-ocr-failed", "stage2-before-stage1", "repeat-stage1",
        "change-stage1", "stage2-after-stage1-reject", "change-stage2", "repeat-stage2-reject",
        "review-exported",
    ],
)
def test_invalid_transition_returns_409_and_keeps_status(client, sample_batch, case_in, start, body, reason):
    """Each illegal decision gets 409 with a reason naming the problem, and the case's status does not change."""
    case_id = case_in(start)
    response = review(client, case_id, body)

    assert response.status_code == 409
    assert reason in response.json()["detail"]
    assert response.json()["current_status"] == start
    assert status_of(client, sample_batch["id"], case_id) == start


def test_review_unknown_case_returns_404(client):
    """Reviewing a case id that does not exist gives 404."""
    assert review(client, 999, APPROVE_1).status_code == 404


@pytest.mark.parametrize(
    "body",
    [{"stage": 3, "decision": "approve"}, {"stage": 1, "decision": "maybe"}, {"stage": 1}, {**APPROVE_1, "x": 1}],
    ids=["bad-stage", "bad-decision", "missing-decision", "extra-field"],
)
def test_review_rejects_malformed_body_with_422(client, case_in, body):
    """A bad stage, a bad decision, a missing field, or an extra field is refused by ReviewRequest."""
    assert review(client, case_in("ocr_done"), body).status_code == 422


def test_concurrent_decision_is_applied_once(db_path, case_in, monkeypatch):
    """Two reviewers read the same ocr_done case; only the first write may succeed."""
    case_id = case_in("ocr_done")
    conn = db.connect(db_path)
    stale = repository.get_case(conn, case_id)
    repository.transition_case(conn, case_id, Action.STAGE1_APPROVE)  # the other reviewer wins

    # Recreate the race deterministically: make transition_case's first read return the
    # stale copy (still ocr_done), as if it had read just before the other reviewer wrote.
    # Later reads fall through to the real function and see stage1_approved.
    real_get_case = repository.get_case
    reads = iter([stale])  # our request's first read still sees ocr_done
    monkeypatch.setattr(repository, "get_case", lambda c, i: next(reads, None) or real_get_case(c, i))

    with pytest.raises(InvalidTransition, match="stage 1 decision already recorded"):
        repository.transition_case(conn, case_id, Action.STAGE1_REJECT)
    assert real_get_case(conn, case_id)["status"] == "stage1_approved"
    conn.close()


def test_approval_path_order():
    """Directly on the state machine: the four actions in order lead from pending to exported."""
    status = Status.PENDING
    for action in (Action.OCR_SUCCEED, Action.STAGE1_APPROVE, Action.STAGE2_APPROVE, Action.EXPORT):
        status = next_status(status, action)
    assert status == Status.EXPORTED


def test_every_unlisted_pair_is_rejected():
    """Every (status, action) pair missing from TRANSITIONS raises InvalidTransition: 64 pairs, 8 allowed."""
    for status, action in itertools.product(Status, Action):
        if (status, action) in TRANSITIONS:
            continue
        with pytest.raises(InvalidTransition):
            next_status(status, action)


def test_rejected_and_exported_cases_are_final():
    """No rule starts from stage1_rejected, stage2_rejected, or exported."""
    final = {Status.STAGE1_REJECTED, Status.STAGE2_REJECTED, Status.EXPORTED}
    assert not [pair for pair in TRANSITIONS if pair[0] in final]
