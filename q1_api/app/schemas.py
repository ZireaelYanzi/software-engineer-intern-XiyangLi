"""Request and response models (also drive the OpenAPI docs at /docs)."""
from typing import Literal

from pydantic import BaseModel, ConfigDict

from .state_machine import Status


class RowError(BaseModel):
    field: str
    message: str


class RejectedRow(BaseModel):
    row: int
    case_ref: str
    errors: list[RowError]


class BatchOut(BaseModel):
    id: int
    filename: str
    created_at: str
    total_rows: int
    accepted_count: int
    rejected_count: int
    status_counts: dict[str, int]
    processing: bool = False  # an OCR run for this batch is in progress
    rejected_rows: list[RejectedRow]


class CaseOut(BaseModel):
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
    ocr_fields: dict | None
    ocr_error: str | None
    ocr_retryable: bool | None
    ocr_attempts: int
    export_id: int | None
    created_at: str
    updated_at: str


class ExportOut(BaseModel):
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


class CasePage(BaseModel):
    batch_id: int
    page: int
    page_size: int
    total: int
    items: list[CaseOut]


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stage: Literal[1, 2]
    decision: Literal["approve", "reject"]
