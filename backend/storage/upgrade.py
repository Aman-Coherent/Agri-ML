"""
One-time update of results stored before December 2026, so old projects
follow today's rules on screen without being processed again:

  - companies that were only ever guessed from name + location are shown as
    "Needs source" (they used to be marked done);
  - the number of products that really have a source is filled in.

Nothing is deleted: the stored texts and result files stay as they are, and
the database is copied to app.db.before-update first.
"""
from __future__ import annotations

import asyncio
import logging
import sqlite3
from pathlib import Path

from sqlalchemy import bindparam, func, or_, select, update

from backend.db.database import SessionLocal, engine
from backend.db.models import CompanyInput, Project
from backend.storage.duckdb_queries import proven_counts

logger = logging.getLogger("upgrade")
_GUESSED = ("name_location", "none")


def _backup_database() -> None:
    path = Path(engine.url.database or "")
    target = path.with_name(path.name + ".before-update")
    if not path.is_file() or target.exists():
        return
    partial = target.with_suffix(".partial")
    source, copy = sqlite3.connect(path), sqlite3.connect(partial)
    try:
        source.backup(copy)
    finally:
        copy.close()
        source.close()
    partial.replace(target)
    logger.info("Database copied to %s before the update", target.name)


async def upgrade_old_results() -> None:
    old = or_(
        (CompanyInput.status == "done") & CompanyInput.url_read_source.in_(_GUESSED),
        CompanyInput.status.in_(("done", "needs_source")) & CompanyInput.proven_count.is_(None),
    )
    async with SessionLocal() as session:
        projects = (
            await session.execute(
                select(Project.id, Project.mode).where(
                    select(CompanyInput.id).where(CompanyInput.project_id == Project.id, old).exists()
                )
            )
        ).all()
    if not projects:
        return
    await asyncio.to_thread(_backup_database)
    for project_id, _mode in projects:
        counts = await asyncio.to_thread(proven_counts, project_id)
        async with SessionLocal() as session:
            await session.execute(
                update(CompanyInput)
                .where(
                    CompanyInput.project_id == project_id, CompanyInput.status == "done",
                    CompanyInput.url_read_source.in_(_GUESSED),
                )
                .values(status="needs_source")
            )
            await session.execute(
                update(CompanyInput)
                .where(CompanyInput.project_id == project_id, CompanyInput.status.in_(("done", "needs_source")),
                       CompanyInput.proven_count.is_(None))
                .values(proven_count=0)
            )
            if counts:
                table = CompanyInput.__table__
                await session.execute(
                    update(table).where(table.c.id == bindparam("company_id")),
                    [{"company_id": cid, "proven_count": n} for cid, n in counts.items()],
                )
            await session.commit()
            total = (
                await session.execute(select(func.count()).where(CompanyInput.project_id == project_id))
            ).scalar_one()
        logger.info("Updated project %s (%d companies) to the new rules", project_id, total)
