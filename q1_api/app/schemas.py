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
    created_at: str
    updated_at: str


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
