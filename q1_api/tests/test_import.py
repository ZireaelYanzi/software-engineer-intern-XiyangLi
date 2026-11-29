"""Q1.1: batch import, validation, batch summary, and case listing."""
import pytest
from fastapi.testclient import TestClient

from app.main import app

HEADER = "case_ref,applicant_name,id_number,dob,issue_date,image_ref\n"


def test_sample_csv_counts_and_reasons(sample_batch):
    """The sample file gives 43 accepted and 7 rejected rows, each with its exact line number and reason."""
    assert sample_batch["total_rows"] == 50
    assert sample_batch["accepted_count"] == 43
    assert sample_batch["rejected_count"] == 7
    assert sample_batch["status_counts"]["pending"] == 43

    reasons = {r["row"]: [e["message"] for e in r["errors"]] for r in sample_batch["rejected_rows"]}
    assert reasons == {
        6: ["dob '1975-13-12' is not a real calendar date"],
        13: ["applicant_name is required"],
        18: ["duplicate case_ref 'APPL-2026-0007', first used on row 8"],
        19: ["dob '32/01/1980' is not in YYYY-MM-DD format"],
        28: ["dob 'unknown' is not in YYYY-MM-DD format"],
        41: ["applicant_name is required"],
        48: ["duplicate case_ref 'APPL-2026-0031', first used on row 32"],
    }


def test_each_row_rule_is_reported_with_row_and_field(upload):
    """Every validation rule fires, a row with two problems lists both, and a leading BOM is ignored."""
    csv_text = "﻿" + HEADER + (  # leading BOM, as Excel writes it
        "A-1,Alice,TEST-ID-1,1990-01-01,2020-01-01,a.jpg\n"         # row 2: valid
        "A-2,,TEST-ID-2,1990-02-30,2020-01-01,b.jpg\n"              # row 3: two problems
        "A-3,Carol,ID-3,1990-01-01,2020/01/01,c.jpg\n"              # row 4
        "A-4,Dan,TEST-ID-4,2000-01-01,1999-01-01,d.jpg\n"           # row 5
        "A-5,Eve,TEST-ID-5,2999-01-01,2999-06-01,e.jpg\n"           # row 6
        "A-1,Alice,TEST-ID-1,1990-01-01,2020-01-01,a2.jpg\n"        # row 7
        "A-6,Frank,TEST-ID-6,1990-01-01,2020-01-01\n"               # row 8: short row
        "A-7,Gina,TEST-ID-7,1990-01-01,2020-01-01,g.jpg,extra\n"    # row 9: long row
    )
    response = upload(csv_text.encode())
    assert response.status_code == 201, response.text
    body = response.json()
    assert (body["accepted_count"], body["rejected_count"]) == (1, 7)

    fields = {r["row"]: [e["field"] for e in r["errors"]] for r in body["rejected_rows"]}
    assert fields == {
        3: ["applicant_name", "dob"],
        4: ["id_number", "issue_date"],
        5: ["issue_date"],
        6: ["dob", "issue_date"],
        7: ["case_ref"],
        8: ["image_ref"],
        9: ["row"],
    }


@pytest.mark.parametrize(
    "content, message",
    [
        (b"", "file is empty"),
        (b"case_ref,applicant_name\nA-1,Alice\n", "missing column(s): id_number, dob, issue_date, image_ref"),
        (b"\xff\xfe\x00bad", "not UTF-8"),
        (HEADER.encode(), "no data rows"),
    ],
    ids=["empty", "missing-columns", "not-utf8", "header-only"],
)
def test_unreadable_file_returns_422_and_creates_no_batch(client, upload, content, message):
    """A file that cannot be read as an application CSV is refused with 422, and nothing is stored."""
    response = upload(content)
    assert response.status_code == 422
    assert message in response.json()["detail"]
    assert client.get("/api/batches/1").status_code == 404


def test_upload_without_file_returns_422(client):
    """A request with no 'file' field is refused by FastAPI's own validation."""
    assert client.post("/api/batches").status_code == 422


def test_upload_over_size_limit_returns_413(db_path, monkeypatch):
    """A file one byte over MAX_UPLOAD_BYTES is refused with 413 Payload Too Large."""
    monkeypatch.setenv("MAX_UPLOAD_BYTES", "100")
    with TestClient(app) as client:
        response = client.post("/api/batches", files={"file": ("big.csv", b"x" * 101, "text/csv")})
    assert response.status_code == 413


def test_get_batch_returns_counts_for_every_status(client, sample_batch, case_in):
    """status_counts always has all 8 statuses, including those with 0 cases."""
    case_in("ocr_done")
    case_in("ocr_failed")
    counts = client.get(f"/api/batches/{sample_batch['id']}").json()["status_counts"]
    assert counts == {
        "pending": 41, "ocr_done": 1, "ocr_failed": 1, "stage1_approved": 0, "stage1_rejected": 0,
        "stage2_approved": 0, "stage2_rejected": 0, "exported": 0,
    }


def test_list_cases_paginates_in_file_order(client, sample_batch):
    """Pages are in CSV order: 43 cases at 20 per page give 20, 20, 3, and an empty page 4."""
    url = f"/api/batches/{sample_batch['id']}/cases"
    first = client.get(url, params={"page": 1, "page_size": 20}).json()
    last = client.get(url, params={"page": 3, "page_size": 20}).json()

    assert first["total"] == 43 and len(first["items"]) == 20 and len(last["items"]) == 3
    assert first["items"][0]["case_ref"] == "APPL-2026-0001"
    rows = [c["row_number"] for c in first["items"]]
    assert rows == sorted(rows)
    assert client.get(url, params={"page": 4, "page_size": 20}).json()["items"] == []


def test_list_cases_filters_by_status(client, sample_batch, case_in):
    """?status=ocr_done returns only cases in that status, and total counts only those."""
    case_id = case_in("ocr_done")
    url = f"/api/batches/{sample_batch['id']}/cases"
    ocr_done = client.get(url, params={"status": "ocr_done"}).json()
    assert ocr_done["total"] == 1 and ocr_done["items"][0]["id"] == case_id
    assert client.get(url, params={"status": "pending"}).json()["total"] == 42


@pytest.mark.parametrize("params", [{"status": "approved"}, {"page": 0}, {"page_size": 101}])
def test_list_cases_rejects_bad_query_with_422(client, sample_batch, params):
    """An unknown status, page 0, or page_size over 100 is refused with 422."""
    response = client.get(f"/api/batches/{sample_batch['id']}/cases", params=params)
    assert response.status_code == 422


def test_unknown_batch_returns_404(client):
    """A batch id that does not exist gives 404 on both the summary and the case list."""
    assert client.get("/api/batches/999").status_code == 404
    assert client.get("/api/batches/999/cases").status_code == 404
