"""Parse an uploaded application CSV and validate every row.

Problems with the whole file (encoding, missing columns) raise CsvFormatError.
Problems with a row never raise: the row goes into `rejected` with one message
per problem, so staff can fix the input and upload it again.

Row numbers are line numbers in the file, so the header is line 1 and the first
application is line 2, matching what a spreadsheet shows.

Example: for the sample data/account_applications.csv (50 rows) this returns
43 accepted rows and 7 rejected rows with their reasons.
"""
import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date

COLUMNS = ("case_ref", "applicant_name", "id_number", "dob", "issue_date", "image_ref")
REQUIRED_TEXT = ("case_ref", "applicant_name", "id_number", "image_ref")  # must not be empty
ID_PREFIX = "TEST-ID-"  # the exercise allows synthetic ID numbers only
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")  # shape check only: 4 digits, dash, 2 digits, dash, 2 digits


class CsvFormatError(ValueError):
    """The file cannot be read as an application CSV at all."""


@dataclass
class ImportResult:
    # default_factory=list gives each ImportResult its own new list
    # (a plain `= []` default would be shared between instances).
    accepted: list[dict] = field(default_factory=list)  # {"row", *COLUMNS}
    rejected: list[dict] = field(default_factory=list)  # {"row", "case_ref", "errors"}


def parse_applications(content: bytes, today: date | None = None) -> ImportResult:
    """Split the uploaded bytes into accepted and rejected rows.

    `today` is a parameter so tests can fix the date used by the "not in the future" rule.
    """
    today = today or date.today()
    try:
        text = content.decode("utf-8-sig")  # "-sig" drops the BOM that Excel adds
        # (The BOM is an invisible character at the start of the file. Without
        # "-sig" the first column would be read as "﻿case_ref" and look missing.)
    except UnicodeDecodeError:
        raise CsvFormatError("file is not UTF-8 text") from None

    # DictReader turns each line into a dict keyed by the header's column names.
    # newline="" lets the csv module handle line endings inside quoted values itself.
    reader = csv.DictReader(io.StringIO(text, newline=""))
    result = ImportResult()
    first_row_for_ref: dict[str, int] = {}  # case_ref -> row where it first appeared
    try:
        # Accept " Case_Ref " as well as "case_ref": trim spaces and lowercase each name.
        header = [name.strip().lower() for name in reader.fieldnames or []]
        if not header:
            raise CsvFormatError("file is empty")
        missing = [c for c in COLUMNS if c not in header]
        if missing:
            raise CsvFormatError(f"header is missing column(s): {', '.join(missing)}")
        reader.fieldnames = header  # use the cleaned names as dict keys for every row

        for record in reader:
            # line_num is the line just read, so the first data row is 2 (the header is 1).
            row = reader.line_num
            # A short row has missing values (None); treat them as empty strings and trim spaces.
            values = {c: (record.get(c) or "").strip() for c in COLUMNS}
            errors = _validate(values, today)
            if record.get(None):  # DictReader puts surplus values under the None key
                errors.append(_error("row", f"row has {len(record[None])} more value(s) than the header"))

            # Duplicates: keep the first row with a case_ref and reject later ones,
            # naming the first row so staff know which two rows to compare.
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
        # csv.Error means the file itself is malformed (for example a quote that never closes).
        raise CsvFormatError(f"line {max(reader.line_num, 1)}: {exc}") from None  # 0 while reading the header
    return result


def _validate(values: dict, today: date) -> list[dict]:
    """Return every problem with one row. An empty list means the row is valid."""
    errors = [_error(c, f"{c} is required") for c in REQUIRED_TEXT if not values[c]]
    id_number = values["id_number"]
    if id_number and not id_number.startswith(ID_PREFIX):
        errors.append(_error("id_number", f"id_number must start with '{ID_PREFIX}' (synthetic data only)"))

    dob = _parse_date(values, "dob", errors)
    issued = _parse_date(values, "issue_date", errors)
    for column, value in (("dob", dob), ("issue_date", issued)):
        if value and value > today:
            errors.append(_error(column, f"{column} {value} is in the future"))
    # An ID document cannot be issued before its holder was born.
    if dob and issued and issued < dob:
        errors.append(_error("issue_date", f"issue_date {issued} is before dob {dob}"))
    return errors


def _parse_date(values: dict, column: str, errors: list[dict]) -> date | None:
    """Parse a YYYY-MM-DD date. On failure, add the reason to `errors` and return None."""
    raw = values[column]
    if not raw:
        errors.append(_error(column, f"{column} is required"))
    elif not _ISO_DATE.fullmatch(raw):
        # Wrong shape, such as "32/01/1980" or "unknown".
        errors.append(_error(column, f"{column} '{raw}' is not in YYYY-MM-DD format"))
    else:
        try:
            return date.fromisoformat(raw)
        except ValueError:
            # Right shape but impossible, such as "1975-13-12" (month 13) or "1990-02-30".
            errors.append(_error(column, f"{column} '{raw}' is not a real calendar date"))
    return None


def _error(field_name: str, message: str) -> dict:
    """One problem: which column it is in, and a message staff can act on."""
    return {"field": field_name, "message": message}
