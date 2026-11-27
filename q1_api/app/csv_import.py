"""Parse an uploaded application CSV and validate every row.

Problems with the whole file (encoding, missing columns) raise CsvFormatError.
Problems with a row never raise: the row goes into `rejected` with one message
per problem, so staff can fix the input and upload it again.

Row numbers are line numbers in the file, so the header is line 1 and the first
application is line 2, matching what a spreadsheet shows.
"""
import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date

COLUMNS = ("case_ref", "applicant_name", "id_number", "dob", "issue_date", "image_ref")
REQUIRED_TEXT = ("case_ref", "applicant_name", "id_number", "image_ref")
ID_PREFIX = "TEST-ID-"
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


class CsvFormatError(ValueError):
    """The file cannot be read as an application CSV at all."""


@dataclass
class ImportResult:
    accepted: list[dict] = field(default_factory=list)  # {"row", *COLUMNS}
    rejected: list[dict] = field(default_factory=list)  # {"row", "case_ref", "errors"}


def parse_applications(content: bytes, today: date | None = None) -> ImportResult:
    today = today or date.today()
    try:
        text = content.decode("utf-8-sig")  # "-sig" drops the BOM that Excel adds
    except UnicodeDecodeError:
        raise CsvFormatError("file is not UTF-8 text") from None

    reader = csv.DictReader(io.StringIO(text, newline=""))
    result = ImportResult()
    first_row_for_ref: dict[str, int] = {}
    try:
        header = [name.strip().lower() for name in reader.fieldnames or []]
        if not header:
            raise CsvFormatError("file is empty")
        missing = [c for c in COLUMNS if c not in header]
        if missing:
            raise CsvFormatError(f"header is missing column(s): {', '.join(missing)}")
        reader.fieldnames = header

        for record in reader:
            row = reader.line_num
            values = {c: (record.get(c) or "").strip() for c in COLUMNS}
            errors = _validate(values, today)
            if record.get(None):  # DictReader puts surplus values under the None key
                errors.append(_error("row", f"row has {len(record[None])} more value(s) than the header"))

            ref = values["case_ref"]
            if ref in first_row_for_ref:
                errors.append(_error(
                    "case_ref", f"duplicate case_ref '{ref}', first used on row {first_row_for_ref[ref]}"))
            elif ref:
                first_row_for_ref[ref] = row

            if errors:
                result.rejected.append({"row": row, "case_ref": ref, "errors": errors})
            else:
                result.accepted.append({"row": row, **values})
    except csv.Error as exc:
        raise CsvFormatError(f"line {max(reader.line_num, 1)}: {exc}") from None  # 0 while reading the header
    return result


def _validate(values: dict, today: date) -> list[dict]:
    errors = [_error(c, f"{c} is required") for c in REQUIRED_TEXT if not values[c]]
    id_number = values["id_number"]
    if id_number and not id_number.startswith(ID_PREFIX):
        errors.append(_error("id_number", f"id_number must start with '{ID_PREFIX}' (synthetic data only)"))

    dob = _parse_date(values, "dob", errors)
    issued = _parse_date(values, "issue_date", errors)
    for column, value in (("dob", dob), ("issue_date", issued)):
        if value and value > today:
            errors.append(_error(column, f"{column} {value} is in the future"))
    if dob and issued and issued < dob:
        errors.append(_error("issue_date", f"issue_date {issued} is before dob {dob}"))
    return errors


def _parse_date(values: dict, column: str, errors: list[dict]) -> date | None:
    raw = values[column]
    if not raw:
        errors.append(_error(column, f"{column} is required"))
    elif not _ISO_DATE.fullmatch(raw):
        errors.append(_error(column, f"{column} '{raw}' is not in YYYY-MM-DD format"))
    else:
        try:
            return date.fromisoformat(raw)
        except ValueError:
            errors.append(_error(column, f"{column} '{raw}' is not a real calendar date"))
    return None


def _error(field_name: str, message: str) -> dict:
    return {"field": field_name, "message": message}
