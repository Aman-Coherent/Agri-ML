"""
Analytical queries over a project's Parquet part-files using DuckDB: the
per-company product list, the exports (entities, products - or, for
Description Finder projects, descriptions) and the statistics box.

Everything here BLOCKS (seconds, on a big project): call it through
asyncio.to_thread from request handlers.

One rule for every query: only what has a source is shown.
  - products the AI made up ("inferred") and companies that were never
    really looked up (name + location only) are left out;
  - roles and entities outside the user's list are left blank.
Results from before December 2026 contain both. They stay on disk untouched;
they are just not shown.
"""
from __future__ import annotations

import shutil
import threading
from pathlib import Path
from typing import Literal

import duckdb
import pyarrow as pa

from backend.core.description_writer import neutral_text, tidy_description
from backend.storage.parquet_writer import (
    DESCRIPTION_PREFIX,
    DESCRIPTION_ROWS_SCHEMA,
    PRODUCT_PREFIX,
    PRODUCT_ROWS_SCHEMA,
    ROLE_PREFIX,
    ROLE_ROWS_SCHEMA,
    description_parquet_glob,
    product_parquet_glob,
    project_dir,
    role_parquet_glob,
)

ExportKind = Literal["entities", "products", "descriptions"]

_NO_SOURCE = "url_read_source IN ('name_location', 'none')"
_PROVEN = f"product_source <> 'inferred' AND NOT ({_NO_SOURCE})"
_LISTED = f"role_id IS NOT NULL AND NOT coalesce(is_new_role, false) AND NOT ({_NO_SOURCE})"

_SOURCE_LABEL_SQL = """CASE url_read_source
    WHEN 'web_search' THEN 'Web search'
    WHEN 'compound_beta' THEN 'Web search'
    WHEN 'name_location' THEN 'Needs source'
    WHEN 'none' THEN 'Needs source'
    ELSE 'Website' END"""
# Same as description_writer.clean_location: no e-mail addresses (some uploads
# have them in the location column), no part twice.
_LOCATION_PARTS_SQL = r"""list_filter(list_transform(string_split_regex(
    regexp_replace(coalesce(location, ''), '[^\s,;|]*@[^\s,;|]*', '', 'g'), '[,;|]'), x -> trim(x)), x -> x <> '')"""
_LOCATION_SQL = f"""nullif(array_to_string(list_filter({_LOCATION_PARTS_SQL},
    (x, i) -> NOT list_contains(list_transform(({_LOCATION_PARTS_SQL})[1:i - 1], y -> lower(y)), lower(x))), ', '), '')"""
_BASIC_DESCRIPTION_SQL = (
    f"rtrim(company_name, '. ') || ' is a company' || coalesce(CASE WHEN regexp_matches({_LOCATION_SQL}, '[0-9]') "
    f"THEN ' located at ' ELSE ' based in ' END || rtrim({_LOCATION_SQL}, '.'), '') || '.'"
)
# Excel only reads accents and non-English names correctly with this marker.
_EXCEL_UTF8_MARK = b"\xef\xbb\xbf"


def _connect() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(":memory:")
    con.execute("SET enable_progress_bar = false")
    return con


def _has_files(project_id: str, prefix: str) -> bool:
    return any(project_dir(project_id).glob(f"{prefix}*.parquet"))


_SQL_TYPES = {"String": "VARCHAR", "Boolean": "BOOLEAN", "Float64": "DOUBLE", "Int64": "BIGINT"}


def _all_rows(glob: str, schema: dict) -> str:
    """Every row of a file series. Older files lack the newest columns, so an
    empty, fully typed row set is added to make them read as NULL."""
    columns = ", ".join(f'NULL::{_SQL_TYPES[str(t())]} AS "{name}"' for name, t in schema.items())
    return (
        f"(SELECT * FROM read_parquet('{glob}', union_by_name = true) "
        f"UNION ALL BY NAME SELECT {columns} WHERE false)"
    )


def _latest_cte(glob: str, schema: dict, rows_name: str) -> str:
    """The newest result of every company (it may have been processed again)."""
    return f"""{rows_name} AS (
        SELECT a.* FROM {_all_rows(glob, schema)} a
        JOIN (SELECT company_id, max(created_at) AS created_at FROM read_parquet('{glob}') GROUP BY company_id) l
        USING (company_id, created_at))"""


def _products_cte(project_id: str) -> str:
    """Proven products of each company's newest result. "Newest" is decided
    by the role rows (every result has one), so a newer result without
    products correctly replaces an older one that had some."""
    return f"""newest AS (
            SELECT company_id, max(created_at) AS created_at
            FROM read_parquet('{role_parquet_glob(project_id)}') GROUP BY company_id),
        products AS (
            SELECT p.* FROM {_all_rows(product_parquet_glob(project_id), PRODUCT_ROWS_SCHEMA)} p
            JOIN newest USING (company_id, created_at)
            WHERE {_PROVEN})"""


# ─────────── Cleaning text stored before today's rules ───────────
#
# Older descriptions contain guesses and "no agriculture involvement", older
# product names "for non-agricultural use". Each DISTINCT value is cleaned in
# plain Python and joined back in as a lookup table (orig -> clean).
# Deliberately not a Python UDF inside DuckDB: DuckDB 1.1.3's arrow UDFs wrote
# freed memory (garbage bytes) into the CSV once several were combined.


def _register_lookup(con: duckdb.DuckDBPyConnection, name: str, values_sql: str, clean) -> pa.Table:
    """Registers table `name(orig, clean)` for every distinct value of
    `values_sql` that `clean` changes. The caller must keep the returned
    table referenced until its query has run."""
    orig, cleaned = [], []
    for (value,) in con.execute(values_sql).fetchall():
        if value is not None and (new := clean(value)) != value:
            orig.append(value)
            cleaned.append(new)
    table = pa.table({"orig": pa.array(orig, pa.string()), "clean": pa.array(cleaned, pa.string())})
    con.register(name, table)
    return table


def _description_lookup(con: duckdb.DuckDBPyConnection, glob: str) -> pa.Table:
    return _register_lookup(
        con, "descs", f"SELECT DISTINCT description FROM read_parquet('{glob}') WHERE NOT ({_NO_SOURCE})", tidy_description
    )


def get_products_for_company(project_id: str, company_id: str) -> list[dict]:
    if not _has_files(project_id, PRODUCT_PREFIX) or not _has_files(project_id, ROLE_PREFIX):
        return []
    query = f"""
        SELECT product_name, product_kind, product_source, proof_text, proof_url,
               CASE WHEN {_LISTED} THEN role ELSE '' END AS role,
               CASE WHEN {_LISTED} THEN entity ELSE '' END AS entity,
               CASE WHEN {_LISTED} THEN business_types ELSE '' END AS business_types
        FROM {_all_rows(product_parquet_glob(project_id), PRODUCT_ROWS_SCHEMA)}
        WHERE company_id = ? AND {_PROVEN}
          AND created_at = (SELECT max(created_at) FROM read_parquet('{role_parquet_glob(project_id)}') WHERE company_id = ?)
        ORDER BY entity = '', entity, role, product_name
    """
    return [
        {
            "name": neutral_text(name) or name, "kind": kind, "source": source,
            "proof_text": proof_text or None, "proof_url": proof_url,
            "role": role, "entity": entity, "business_types": business_types,
        }
        for name, kind, source, proof_text, proof_url, role, entity, business_types in _connect().execute(
            query, [company_id, company_id]
        ).fetchall()
    ]


def _export_query(con: duckdb.DuckDBPyConnection, project_id: str, kind: ExportKind) -> tuple[str, list[pa.Table]] | None:
    """(query, lookup tables to keep alive while it runs), or None when the
    project has nothing of this kind."""
    if kind == "descriptions":
        if not _has_files(project_id, DESCRIPTION_PREFIX):
            return None
        glob = description_parquet_glob(project_id)
        keep = [_description_lookup(con, glob)]
        return (
            f"""WITH {_latest_cte(glob, DESCRIPTION_ROWS_SCHEMA, "rows")}
            SELECT native_id AS "Lead ID", company_name AS "Company Name", {_LOCATION_SQL} AS "Location",
                   url AS "Website",
                   CASE WHEN {_NO_SOURCE} THEN {_BASIC_DESCRIPTION_SQL}
                        ELSE coalesce(nullif(coalesce(d.clean, description), ''), {_BASIC_DESCRIPTION_SQL}) END AS "Description",
                   {_SOURCE_LABEL_SQL} AS "Data Source", source_url AS "Source Page"
            FROM rows LEFT JOIN descs d ON d.orig = description
            ORDER BY company_name, native_id""",
            keep,
        )

    if not _has_files(project_id, ROLE_PREFIX):
        return None

    if kind == "products":
        if not _has_files(project_id, PRODUCT_PREFIX):
            return None
        keep = [_register_lookup(
            con, "names",
            f"SELECT DISTINCT product_name FROM read_parquet('{product_parquet_glob(project_id)}') WHERE product_name ILIKE '%agri%'",
            neutral_text,
        )]
        return (
            f"""WITH {_products_cte(project_id)}
            SELECT native_id AS "Lead ID", company_name AS "Company Name",
                   coalesce(nullif(n.clean, ''), product_name) AS "Product Name",
                   CASE WHEN {_LISTED} THEN role ELSE '' END AS "Role",
                   CASE WHEN {_LISTED} THEN entity ELSE '' END AS "Entity",
                   CASE WHEN {_LISTED} THEN "group" ELSE '' END AS "Group",
                   CASE WHEN {_LISTED} THEN business_types ELSE '' END AS "Business Type",
                   CASE product_kind WHEN 'service' THEN 'Service' ELSE 'Product' END AS "Product / Service",
                   CASE WHEN product_source = 'website' AND url_read_source <> 'compound_beta'
                        THEN 'Website' ELSE 'Web search' END AS "Found On",
                   coalesce(nullif(proof_text, ''), 'Not checked (old result)') AS "Proof",
                   proof_url AS "Proof Page"
            FROM products LEFT JOIN names n ON n.orig = product_name
            ORDER BY company_name, native_id, "Entity" = '', "Entity", "Role", "Product Name" """,
            keep,
        )

    # entities: one row per company per entity. A company none of the listed
    # roles fits, or with no source, still gets one row (with the role columns
    # empty), so no Lead ID is ever missing from the file.
    glob = role_parquet_glob(project_id)
    keep = [_description_lookup(con, glob)]
    return (
        f"""WITH {_latest_cte(glob, ROLE_ROWS_SCHEMA, "rows")},
        companies AS (
            SELECT company_id, any_value(native_id) AS native_id, any_value(company_name) AS company_name,
                   any_value(location) AS location, any_value(url) AS url, any_value(description) AS description,
                   any_value(url_read_source) AS url_read_source, any_value(confidence_level) AS confidence_level,
                   any_value(source_url) AS source_url
            FROM rows GROUP BY company_id),
        listed AS (
            SELECT company_id, "group", entity, string_agg(role, ', ' ORDER BY role_id) AS roles,
                   array_to_string(list_filter(list_distinct(flatten(list(string_split(business_types, ', ')
                       ORDER BY role_id))), x -> x <> ''), ', ') AS business_types,
                   min(role_id) AS first_role_id
            FROM rows WHERE {_LISTED} GROUP BY company_id, "group", entity)
        SELECT native_id AS "Lead ID", company_name AS "Company Name", {_LOCATION_SQL} AS "Location", url AS "Website",
               CASE WHEN {_NO_SOURCE} THEN {_BASIC_DESCRIPTION_SQL}
                    ELSE coalesce(nullif(coalesce(d.clean, description), ''), {_BASIC_DESCRIPTION_SQL}) END AS "Description",
               coalesce("group", '') AS "Group", coalesce(entity, '') AS "Entity", coalesce(roles, '') AS "Roles",
               coalesce(business_types, '') AS "Business Types", {_SOURCE_LABEL_SQL} AS "Data Source",
               source_url AS "Source Page", coalesce(confidence_level, '') AS "Confidence"
        FROM companies c LEFT JOIN listed l USING (company_id) LEFT JOIN descs d ON d.orig = c.description
        ORDER BY company_name, native_id, first_role_id""",
        keep,
    )


def export_project(project_id: str, out_path: str, fmt: Literal["csv", "json"] = "csv", kind: ExportKind = "products") -> Path:
    """Streams one export out to disk using DuckDB's native COPY, which never
    materializes the whole result set in Python memory."""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    con = _connect()
    built = _export_query(con, project_id, kind)
    if built is None:
        out.write_text("" if fmt == "csv" else "[]")
        return out
    query, _lookups = built  # _lookups: kept referenced until COPY is done
    if fmt == "json":
        con.execute(f"COPY ({query}) TO '{out.as_posix()}' (FORMAT JSON, ARRAY true)")
        return out
    body = out.with_suffix(".body")
    try:
        con.execute(f"COPY ({query}) TO '{body.as_posix()}' (HEADER, DELIMITER ',')")
        with body.open("rb") as src, out.open("wb") as dst:
            dst.write(_EXCEL_UTF8_MARK)
            shutil.copyfileobj(src, dst, 4 * 1024 * 1024)
    finally:
        body.unlink(missing_ok=True)
    return out


def saved_company_ids(project_id: str, descriptions: bool) -> set[str]:
    """Companies that really have a saved result on disk."""
    prefix, glob = (
        (DESCRIPTION_PREFIX, description_parquet_glob(project_id))
        if descriptions
        else (ROLE_PREFIX, role_parquet_glob(project_id))
    )
    if not _has_files(project_id, prefix):
        return set()
    return {r[0] for r in _connect().execute(f"SELECT DISTINCT company_id FROM read_parquet('{glob}')").fetchall()}


def proven_counts(project_id: str) -> dict[str, int]:
    """Number of products with a source, per company."""
    if not _has_files(project_id, PRODUCT_PREFIX) or not _has_files(project_id, ROLE_PREFIX):
        return {}
    return dict(
        _connect().execute(f"WITH {_products_cte(project_id)} SELECT company_id, count(*) FROM products GROUP BY 1").fetchall()
    )


_stats_cache: dict[str, tuple[tuple, dict]] = {}
_stats_lock = threading.Lock()


def get_stats(project_id: str) -> dict:
    """Recomputed only when a new part file has appeared."""
    files = sorted(p.name for p in project_dir(project_id).glob("*.parquet"))
    signature = (len(files), files[-1] if files else "", sum(hash(f) for f in files))
    cached = _stats_cache.get(project_id)
    if cached and cached[0] == signature:
        return cached[1]
    with _stats_lock:
        stats = _compute_stats(project_id)
        _stats_cache[project_id] = (signature, stats)
    return stats


def _compute_stats(project_id: str) -> dict:
    stats = {
        "total_companies": 0, "with_products": 0, "needs_source": 0, "no_listed_role": 0,
        "total_products": 0, "quoted_products": 0, "hidden_products": 0, "by_category": {},
    }
    if not _has_files(project_id, ROLE_PREFIX):
        return stats
    con = _connect()
    con.execute(
        f"CREATE TEMP TABLE r AS WITH {_latest_cte(role_parquet_glob(project_id), ROLE_ROWS_SCHEMA, 'rows')} "
        f"SELECT company_id, entity, ({_NO_SOURCE}) AS no_source, ({_LISTED}) AS listed FROM rows"
    )
    stats["total_companies"], stats["needs_source"], stats["no_listed_role"] = con.execute(
        """SELECT count(*), count(*) FILTER (WHERE no_source), count(*) FILTER (WHERE NOT no_source AND NOT listed)
           FROM (SELECT company_id, bool_or(no_source) AS no_source, bool_or(listed) AS listed FROM r GROUP BY 1)"""
    ).fetchone()
    stats["by_category"] = dict(
        con.execute("SELECT entity, count(DISTINCT company_id) FROM r WHERE listed GROUP BY 1 ORDER BY 2 DESC").fetchall()
    )
    if _has_files(project_id, PRODUCT_PREFIX):
        # Quoted = the sentence that proves it was saved; older runs didn't save any.
        stats["total_products"], stats["with_products"], stats["quoted_products"] = con.execute(
            f"WITH {_products_cte(project_id)} SELECT count(*), count(DISTINCT company_id), "
            "count(*) FILTER (WHERE coalesce(proof_text, '') <> '') FROM products"
        ).fetchone()
        stats["hidden_products"] = con.execute(
            f"SELECT count(*) FROM read_parquet('{product_parquet_glob(project_id)}') WHERE NOT ({_PROVEN})"
        ).fetchone()[0]
    return stats
