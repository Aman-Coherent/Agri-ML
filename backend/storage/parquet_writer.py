"""
Appends finished companies to per-project Parquet part files using Polars:

  roles_part_*.parquet         one row per (company, role) - or one row with
                               an empty role when no listed role fits or no
                               source was found, so every processed company
                               is in here exactly once per result.
  products_part_*.parquet      one row per (company, product/service), with
                               the sentence and page that prove it.

Description Finder projects write a third series instead:

  descriptions_part_*.parquet  one row per company: its description.

Every row of one company result shares the same `created_at`, which is how
queries pick each company's LATEST result when it was processed again (see
duckdb_queries.py).

Files are written under a temporary name and renamed when complete, and the
job id is part of the name - a crash can't leave a half-written file behind,
and two jobs can't overwrite each other's results.
"""
from __future__ import annotations

import shutil
from datetime import datetime, timezone
from pathlib import Path

import polars as pl

from backend.config import DATA_DIR
from backend.core.models import CompanyResult

PROJECTS_DIR = DATA_DIR / "projects"
PROJECTS_DIR.mkdir(parents=True, exist_ok=True)

ROLE_PREFIX = "roles_part_"
PRODUCT_PREFIX = "products_part_"
DESCRIPTION_PREFIX = "descriptions_part_"
_ALL_PREFIXES = (ROLE_PREFIX, PRODUCT_PREFIX, DESCRIPTION_PREFIX)

_COMPANY_SCHEMA = {
    "job_id": pl.Utf8,
    "project_id": pl.Utf8,
    "company_id": pl.Utf8,
    "native_id": pl.Utf8,
    "company_name": pl.Utf8,
    "location": pl.Utf8,
    "url": pl.Utf8,
    "url_read_source": pl.Utf8,
    "created_at": pl.Utf8,
}
_ROLE_SCHEMA = {
    "group": pl.Utf8,
    "entity": pl.Utf8,
    "role": pl.Utf8,
    "business_types": pl.Utf8,  # ", "-joined
    # Only True in results from before roles were limited to the user's list.
    "is_new_role": pl.Boolean,
    "is_new_entity": pl.Boolean,
}
ROLE_ROWS_SCHEMA = {
    **_COMPANY_SCHEMA,
    "description": pl.Utf8,
    "is_agriculture": pl.Boolean,
    "confidence": pl.Float64,
    "role_ref": pl.Utf8,
    "role_id": pl.Int64,
    **_ROLE_SCHEMA,
    "note": pl.Utf8,
    # Not in files written before December 2026 (see duckdb_queries._rows_cte).
    "confidence_level": pl.Utf8,
    "source_url": pl.Utf8,
}
PRODUCT_ROWS_SCHEMA = {
    **_COMPANY_SCHEMA,
    "product_name": pl.Utf8,
    "product_kind": pl.Utf8,
    "product_source": pl.Utf8,
    "role_id": pl.Int64,
    **_ROLE_SCHEMA,
    "proof_text": pl.Utf8,
    "proof_url": pl.Utf8,
}
DESCRIPTION_ROWS_SCHEMA = {
    **_COMPANY_SCHEMA,
    "description": pl.Utf8,
    "source_url": pl.Utf8,
}


def project_dir(project_id: str) -> Path:
    d = PROJECTS_DIR / project_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def role_parquet_glob(project_id: str) -> str:
    """DuckDB/Polars glob pattern matching every role part file for a project."""
    return (project_dir(project_id) / f"{ROLE_PREFIX}*.parquet").as_posix()


def product_parquet_glob(project_id: str) -> str:
    return (project_dir(project_id) / f"{PRODUCT_PREFIX}*.parquet").as_posix()


def description_parquet_glob(project_id: str) -> str:
    return (project_dir(project_id) / f"{DESCRIPTION_PREFIX}*.parquet").as_posix()


def clear_project_products(project_id: str) -> int:
    """Deletes every existing result part-file for a project.

    Must be called whenever a project's CompanyInput rows are replaced
    (re-upload CSV, which assigns brand new company_id values - see
    routers/projects.py upload_csv). Without this, previously-written Parquet
    rows keep referencing company_ids that no longer exist anywhere in the
    DB, permanently inflating every future stats/export query for this
    project with orphaned "ghost" companies and products.
    """
    deleted = 0
    for prefix in _ALL_PREFIXES:
        for path in project_dir(project_id).glob(f"{prefix}*.parquet"):
            path.unlink(missing_ok=True)
            deleted += 1
    return deleted


def delete_project_files(project_id: str) -> None:
    shutil.rmtree(PROJECTS_DIR / project_id, ignore_errors=True)


def _company_cols(job_id: str, project_id: str, result: CompanyResult) -> dict:
    return {
        "job_id": job_id,
        "project_id": project_id,
        "company_id": result.company_id,
        "native_id": result.native_id,
        "company_name": result.company_name,
        "location": result.location,
        "url": result.url,
        "url_read_source": result.url_read.source.value,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }


_NO_ROLE = {
    "role_id": None, "group": "", "entity": "", "role": "", "business_types": "",
    "is_new_role": False, "is_new_entity": False,
}


def _rows_for_result(job_id: str, project_id: str, result: CompanyResult) -> tuple[list[dict], list[dict]]:
    profile = result.profile
    if profile is None:
        return [], []
    base = _company_cols(job_id, project_id, result)
    role_cols = {
        r.role_id: {
            **_NO_ROLE, "role_id": r.role_id, "group": r.group, "entity": r.entity, "role": r.role,
            "business_types": ", ".join(r.business_types),
        }
        for r in profile.roles
    }
    company = {
        **base,
        "description": profile.description,
        "is_agriculture": None,  # no longer decided; kept so all files share one layout
        "confidence": None,  # was the AI's opinion of itself; see confidence_level
        "confidence_level": profile.confidence,
        "source_url": result.url_read.url,
    }
    role_rows = [
        {**company, "role_ref": str(r.role_id), **role_cols[r.role_id], "note": r.note} for r in profile.roles
    ] or [{**company, "role_ref": "", **_NO_ROLE, "note": ""}]
    product_rows = [
        {
            **base,
            "product_name": p.name,
            "product_kind": p.kind,
            "product_source": p.source,
            **role_cols.get(p.role_id, _NO_ROLE),
            "proof_text": p.proof_text,
            "proof_url": p.proof_url,
        }
        for p in profile.products
    ]
    return role_rows, product_rows


class ParquetBatchWriter:
    """Writes one batch of finished companies as NEW part files. Appending
    files avoids rewriting one growing file; DuckDB reads them all through a
    glob pattern."""

    def __init__(self, job_id: str, project_id: str):
        self.job_id = job_id
        self.project_id = project_id
        self._dir = project_dir(project_id)
        existing = [p for prefix in _ALL_PREFIXES for p in self._dir.glob(f"{prefix}*.parquet")]
        self._part_index = max((int(p.stem.split("_")[-1]) for p in existing), default=-1) + 1

    def write(self, results: list[CompanyResult]) -> None:
        """Blocking; returns only when everything is safely on disk."""
        roles: list[dict] = []
        products: list[dict] = []
        descriptions: list[dict] = []
        for result in results:
            if not result.success:
                continue
            if result.profile is not None:
                r, p = _rows_for_result(self.job_id, self.project_id, result)
                roles += r
                products += p
            elif result.description:
                descriptions.append({
                    **_company_cols(self.job_id, self.project_id, result),
                    "description": result.description, "source_url": result.url_read.url,
                })
        # Products first: queries treat a company as saved once its role row
        # exists, so by then its products must be there too.
        for prefix, rows, schema in (
            (PRODUCT_PREFIX, products, PRODUCT_ROWS_SCHEMA),
            (ROLE_PREFIX, roles, ROLE_ROWS_SCHEMA),
            (DESCRIPTION_PREFIX, descriptions, DESCRIPTION_ROWS_SCHEMA),
        ):
            if rows:
                final = self._dir / f"{prefix}{self.job_id[:12]}_{self._part_index:06d}.parquet"
                partial = final.with_suffix(".partial")
                pl.DataFrame(rows, schema=schema).write_parquet(partial)
                partial.replace(final)
        self._part_index += 1
