"""
Reads an uploaded company list: works out the file's encoding and separator,
applies the column choice and cleans every row. Plain blocking code - callers
run it in a thread.
"""
from __future__ import annotations

import csv
import io
from collections import Counter
from dataclasses import dataclass, field

from backend.core.csv_columns import email_columns, resolve_columns
from backend.core.description_writer import clean_location
from backend.core.url_reader import email_website, normalize_url

MAX_ROWS = 1_000_000
PROBLEMS_SHOWN = 20


class CsvProblem(ValueError):
    """Message is shown to the user as is."""


@dataclass
class ColumnChoice:
    native_id: str | None
    company_name: str | None
    url: str | None
    location: list[str]


@dataclass
class ImportResult:
    columns: list[str]
    chosen: ColumnChoice
    rows: list[dict] = field(default_factory=list)
    skipped: int = 0
    problems: list[dict] = field(default_factory=list)  # first PROBLEMS_SHOWN of them
    duplicate_ids: int = 0
    unusable_websites: int = 0
    emails_removed: int = 0


def decode(raw: bytes) -> str:
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):  # Excel "Unicode text"
        return raw.decode("utf-16")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        # Excel's plain "CSV" on Windows.
        return raw.decode("cp1252", errors="replace")


def separator(text: str) -> str:
    """Excel writes ";" in many countries. The separator is whatever splits
    the header line into the most columns."""
    header = next((line for line in text.splitlines()[:5] if line.strip()), "")
    counts = {sep: len(next(csv.reader([header], delimiter=sep), [])) for sep in (",", ";", "\t", "|")}
    best = max(counts, key=counts.get)
    return best if counts[best] > 1 else ","


def read_companies(raw: bytes, choice: ColumnChoice | None = None) -> ImportResult:
    """With `choice` None the columns are detected from their names."""
    if raw[:4] == b"PK\x03\x04" or raw[:4] == b"\xd0\xcf\x11\xe0":
        raise CsvProblem("This is an Excel file. In Excel choose File > Save As > CSV UTF-8, then upload that file.")
    text = decode(raw)
    csv.field_size_limit(10_000_000)
    reader = csv.DictReader(io.StringIO(text, newline=""), delimiter=separator(text))
    columns = [c for c in (reader.fieldnames or []) if c and c.strip()]
    if not columns:
        raise CsvProblem("The file is empty.")

    if choice is None:
        company, url, location, native_id = resolve_columns(columns)
        choice = ColumnChoice(native_id, company, url, location)
    else:
        for name in (choice.native_id, choice.company_name, choice.url, *choice.location):
            if name and name not in columns:
                raise CsvProblem(f"The file has no column named '{name}'.")
    result = ImportResult(columns=columns, chosen=choice)
    if not choice.company_name or not choice.native_id:
        return result  # the user has to pick them first

    emails = [c for c in email_columns(columns) if c not in (choice.company_name, choice.native_id)]
    ids: Counter[str] = Counter()

    def skip(line: int, message: str) -> None:
        result.skipped += 1
        if len(result.problems) < PROBLEMS_SHOWN:
            result.problems.append({"row": line, "message": message})

    try:
        for line, row in enumerate(reader, start=2):
            def value(column: str | None) -> str:
                return " ".join((row.get(column) or "").split()) if column else ""

            if not any(isinstance(v, str) and v.strip() for v in row.values()):
                continue  # blank line at the end of the file
            name, native_id = value(choice.company_name), value(choice.native_id)
            if not name:
                skip(line, f"No company name ('{choice.company_name}' is empty)")
                continue
            if not native_id:
                skip(line, f"No Lead ID ('{choice.native_id}' is empty)")
                continue
            ids[native_id] += 1
            place = ", ".join(v for c in choice.location if (v := value(c)))
            if "@" in place:
                result.emails_removed += 1
            website = value(choice.url)
            url = normalize_url(website)
            if website and not url:
                result.unusable_websites += 1
            alt_url = next((u for text in (*map(value, emails), website, place) if (u := email_website(text))), None)
            result.rows.append({
                "native_id": native_id[:255],
                "company_name": name[:255],
                "location": (clean_location(place) or "")[:255] or None,
                "url": url[:500] if url else None,
                "alt_url": alt_url[:500] if alt_url and alt_url != url else None,
            })
            if len(result.rows) > MAX_ROWS:
                raise CsvProblem(f"The file has more than {MAX_ROWS:,} companies. Please split it.")
    except csv.Error as exc:
        raise CsvProblem(f"The file could not be read as CSV ({exc}).") from exc
    result.duplicate_ids = sum(n - 1 for n in ids.values() if n > 1)
    return result
