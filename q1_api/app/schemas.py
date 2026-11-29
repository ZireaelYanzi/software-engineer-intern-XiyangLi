"""Request and response models (also drive the OpenAPI docs at /docs).

These are pydantic models. FastAPI uses them in two directions:
- Requests: the JSON body is checked against the model. A missing field, a
  wrong type, or a value outside a Literal gives HTTP 422 before our code runs.
- Responses: `response_model=...` on an endpoint shapes the returned dict into
  exactly these fields and types.
"""
from typing import Literal

from pydantic import BaseModel, ConfigDict

from .state_machine import Status


class RowError(BaseModel):
    """One problem with one CSV row."""

    field: str  # column name, or "row" for a row-level problem
    message: str


class RejectedRow(BaseModel):
    row: int  # line number in the CSV file
    case_ref: str
    errors: list[RowError]


class BatchOut(BaseModel):
    """Response of POST /api/batches, GET /api/batches/{id} and POST /api/batches/{id}/process."""

    id: int
    filename: str
    created_at: str
    total_rows: int
    accepted_count: int
    rejected_count: int
    status_counts: dict[str, int]  # every status name -> number of cases in it
    processing: bool = False  # an OCR run for this batch is in progress
    rejected_rows: list[RejectedRow]


class CaseOut(BaseModel):
    """One applicant's case: CSV data, OCR result, and review status."""

    id: int
    batch_id: int
    row_number: int
    case_ref: str
    applicant_name: str
    id_number: str
    dob: str
    issue_date: str
    image_ref: str
    status: Status
    ocr_fields: dict | None  # None until OCR succeeds
    ocr_error: str | None  # set when status is ocr_failed
    ocr_retryable: bool | None  # stored as 1/0 in SQLite; pydantic turns it into true/false
    ocr_attempts: int
    export_id: int | None
    created_at: str
    updated_at: str


class ExportOut(BaseModel):
    """An export file and the state of its delivery to the account-opening service."""

    id: int
    batch_id: int
    file_name: str
    idempotency_key: str
    sha256: str
    case_count: int
    created_at: str
    delivery_status: Literal["pending", "delivered", "failed"]
    delivery_attempts: int
    last_error: str | None
    receipt: dict | None
    delivered_at: str | None
    # `content` (the file bytes) is deliberately not listed: it is downloaded from
    # GET /api/exports/{id}/file instead, so pydantic leaves it out of the JSON.


class CasePage(BaseModel):
    """One page of GET /api/batches/{id}/cases."""

    batch_id: int
    page: int
    page_size: int
    total: int  # matching cases across all pages
    items: list[CaseOut]


class ReviewRequest(BaseModel):
    """Body of POST /api/cases/{id}/review, for example {"stage": 1, "decision": "approve"}."""

    # Reject unknown fields, so a typo such as "decison" is an error instead of being ignored.
    model_config = ConfigDict(extra="forbid")

    stage: Literal[1, 2]  # any other number gives HTTP 422
    decision: Literal["approve", "reject"]
