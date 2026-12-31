"""The promise under test: "done" always means "saved", whatever happens."""
import asyncio
import time

import pytest
from sqlalchemy import select

from backend.core import job_engine
from backend.core.job_control import request_cancel, request_pause, run_lock_key
from backend.core.job_engine import JobEngine
from backend.core.models import AgriProfile, CompanyResult, ResolvedProduct, SourcePage, UrlReadResult, UrlReadSource
from backend.db.database import SessionLocal
from backend.db.models import CompanyInput, Job
from backend.storage.duckdb_queries import export_project, get_products_for_company, saved_company_ids

READ = UrlReadResult(pages=[SourcePage(url="https://x.test", text="Soil testing")], source=UrlReadSource.DIRECT_FETCH, success=True)


def ok(cid, name, native, **kw):
    profile = AgriProfile(description=f"{name} is a firm.", confidence="Medium", roles=[], products=[
        ResolvedProduct(name="Soil testing", kind="service", source="website", proof_text="Soil testing", proof_url="https://x.test")])
    return CompanyResult(company_id=cid, native_id=native, company_name=name, url_read=READ, profile=profile, **kw)


@pytest.fixture
def engine(monkeypatch, redis):
    """`engine.behave(company_id, name, ...)` decides each company's result."""
    e = JobEngine(SessionLocal, redis)

    async def default(cid, native, name):
        await asyncio.sleep(0)
        return ok(cid, name, native)

    e.behave = default

    async def stub(router, redis_, cid, native, name, location, url, alt_url, **kw):
        return await e.behave(cid, native, name)

    async def keys(*a):
        return [{"id": "k", "provider": "groq", "api_key": "x"}]

    class Router:
        pass

    monkeypatch.setattr(job_engine, "process_company", stub)
    monkeypatch.setattr(job_engine, "load_user_keys", keys)
    monkeypatch.setattr(job_engine, "build_router", lambda *a, **k: Router())
    e.internet = True

    async def check(self):
        self._up = e.internet
        if not e.internet:
            self._last_down = time.monotonic()
        return e.internet

    monkeypatch.setattr(job_engine.Connection, "check", check)
    return e


async def statuses(project_id):
    async with SessionLocal() as s:
        return {c.id: c.status for c in (await s.execute(select(CompanyInput).where(CompanyInput.project_id == project_id))).scalars()}


async def job(job_id):
    async with SessionLocal() as s:
        return await s.get(Job, job_id)


def count(d, status):
    return sum(v == status for v in d.values())


async def test_everything_is_saved(engine, make_project):
    _, pid, jid = await make_project(450)
    await engine.run(jid)
    st, j = await statuses(pid), await job(jid)
    assert count(st, "done") == 450 == len(saved_company_ids(pid, False))
    assert (j.status, j.done, j.failed, j.needs_source, j.total) == ("COMPLETED", 450, 0, 0, 450)


async def test_disk_error_marks_nothing_as_done(engine, make_project, monkeypatch):
    _, pid, jid = await make_project(300)
    calls = {"n": 0}
    real = job_engine.ParquetBatchWriter.write

    def failing(self, results):
        calls["n"] += 1
        if calls["n"] >= 2:
            raise OSError("disk full")
        real(self, results)

    monkeypatch.setattr(job_engine.ParquetBatchWriter, "write", failing)

    async def steady(cid, native, name):
        await asyncio.sleep(0.03)  # slow enough for more than one batch
        return ok(cid, name, native)

    engine.behave = steady
    await engine.run(jid)
    st = await statuses(pid)
    assert (await job(jid)).status == "FAILED" and "disk full" in (await job(jid)).error_message
    assert {c for c, v in st.items() if v == "done"} == saved_company_ids(pid, False)
    # Resume finishes the rest.
    monkeypatch.setattr(job_engine.ParquetBatchWriter, "write", real)
    async with SessionLocal() as s:
        (await s.get(Job, jid)).status = "QUEUED"
        await s.commit()
    await engine.run(jid)
    assert count(await statuses(pid), "done") == 300 == len(saved_company_ids(pid, False))


async def test_killed_in_the_middle_loses_nothing(engine, make_project, redis):
    """Like a power cut: the task disappears without any clean-up of its own."""
    _, pid, jid = await make_project(400)
    n = {"v": 0}

    async def slow(cid, native, name):
        n["v"] += 1
        await asyncio.sleep(0.01 if n["v"] < 250 else 60)
        return ok(cid, name, native)

    engine.behave = slow
    task = asyncio.create_task(engine.run(jid))
    while n["v"] < 250:
        await asyncio.sleep(0.02)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    done = {c for c, v in (await statuses(pid)).items() if v == "done"}
    assert done and done <= saved_company_ids(pid, False)

    async def fast(cid, native, name):
        return ok(cid, name, native)

    engine.behave = fast
    await engine.run(jid)  # status is still RUNNING, as after a real crash
    assert count(await statuses(pid), "done") == 400 == len(saved_company_ids(pid, False))


async def test_stop_during_a_save_lets_it_finish_first(engine, make_project, monkeypatch):
    """Two writes at once would use the same file name."""
    _, pid, jid = await make_project(150)
    writing, both = [0], [False]
    real_write = job_engine.ParquetBatchWriter.write

    def slow_write(self, results):
        writing[0] += 1
        both[0] |= writing[0] > 1
        time.sleep(0.6)
        real_write(self, results)
        writing[0] -= 1

    monkeypatch.setattr(job_engine.ParquetBatchWriter, "write", slow_write)
    n = {"v": 0}

    async def behave(cid, native, name):
        n["v"] += 1
        await asyncio.sleep(0 if n["v"] <= 120 else 60)
        return ok(cid, name, native)

    engine.behave = behave
    task = asyncio.create_task(engine.run(jid))
    while not writing[0]:
        await asyncio.sleep(0.01)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert not both[0]
    done = {c for c, v in (await statuses(pid)).items() if v == "done"}
    assert len(done) >= 100 and done == saved_company_ids(pid, False)


async def test_two_starts_at_once_process_everything_once(engine, make_project):
    user, pid, jid = await make_project(200)
    async with SessionLocal() as s:
        second = Job(project_id=pid, user_id=user, status="QUEUED", mode="both", concurrency=10, total=200)
        s.add(second)
        await s.commit()
    seen = []

    async def track(cid, native, name):
        seen.append(cid)
        await asyncio.sleep(0.002)
        return ok(cid, name, native)

    engine.behave = track
    await asyncio.gather(engine.run(jid), engine.run(second.id), engine.run(jid))
    assert len(seen) == len(set(seen)) == 200 == len(saved_company_ids(pid, False))


@pytest.mark.parametrize("ask,status", [(request_cancel, "CANCELLED"), (request_pause, "PAUSED")])
async def test_stop_and_pause_keep_finished_work(engine, make_project, redis, ask, status):
    _, pid, jid = await make_project(200)

    async def slow(cid, native, name):
        await asyncio.sleep(0.2)
        return ok(cid, name, native)

    engine.behave = slow
    task = asyncio.create_task(engine.run(jid))
    await asyncio.sleep(1.5)
    await ask(redis, jid)
    await asyncio.wait_for(task, 5)
    st = await statuses(pid)
    assert (await job(jid)).status == status and count(st, "done") > 0 and count(st, "pending") > 0
    assert {c for c, v in st.items() if v == "done"} == saved_company_ids(pid, False)
    assert not await redis.exists(run_lock_key(jid))


async def test_finished_or_stopped_job_is_never_brought_back(engine, make_project):
    for status in ("COMPLETED", "CANCELLED", "PAUSED"):
        _, pid, jid = await make_project(3, job_status=status)
        await engine.run(jid)
        assert (await job(jid)).status == status and count(await statuses(pid), "pending") == 3


async def test_lost_results_are_processed_again(engine, make_project):
    _, pid, jid = await make_project(5, status="done")  # marked done, nothing on disk
    await engine.run(jid)
    assert len(saved_company_ids(pid, False)) == 5


async def test_busy_search_is_tried_again_then_needs_source(engine, make_project, monkeypatch):
    _, pid, jid = await make_project(6)
    tries: dict[str, int] = {}
    none = UrlReadResult(source=UrlReadSource.NAME_LOCATION, error="web_search_busy", search_busy=True)

    async def search(cid, native, name):
        tries[cid] = tries.get(cid, 0) + 1
        if int(native) < 3 and tries[cid] == 2:
            return ok(cid, name, native)
        return CompanyResult(company_id=cid, native_id=native, company_name=name, url_read=none, needs_source=True,
                             profile=AgriProfile(description=f"{name} is a company.", confidence="", roles=[], products=[]))

    engine.behave = search
    real_sleep = asyncio.sleep
    monkeypatch.setattr(job_engine.GroqSearchPool, "next_free_in", lambda self: 0.0 if max(tries.values(), default=0) < 3 else 9999.0)
    monkeypatch.setattr(job_engine.asyncio, "sleep", lambda s: real_sleep(min(s, 0.01)))
    await engine.run(jid)
    st = await statuses(pid)
    assert count(st, "done") == 3 and count(st, "needs_source") == 3
    assert (await job(jid)).needs_source == 3


async def test_export_has_every_company_and_only_proven_products(engine, make_project, tmp_path):
    _, pid, jid = await make_project(3)
    none = UrlReadResult(source=UrlReadSource.NAME_LOCATION, error="website_unreachable")

    async def mixed(cid, native, name):
        if native == "2":
            return CompanyResult(company_id=cid, native_id=native, company_name=name, url_read=none, needs_source=True,
                                 profile=AgriProfile(description=f"{name} is a company.", confidence="", roles=[], products=[]))
        return ok(cid, name, native)

    engine.behave = mixed
    await engine.run(jid)
    import csv
    raw = export_project(pid, str(tmp_path / "e.csv"), "csv", "entities").read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    rows = list(csv.DictReader(raw.decode("utf-8-sig").splitlines()))
    assert sorted((r["Lead ID"], r["Data Source"]) for r in rows) == [("0", "Website"), ("1", "Website"), ("2", "Needs source")]
    rows = list(csv.DictReader(export_project(pid, str(tmp_path / "p.csv"), "csv", "products").read_text("utf-8-sig").splitlines()))
    assert {r["Lead ID"] for r in rows} == {"0", "1"} and all(r["Proof"] and r["Proof Page"] for r in rows)
    cid = next(c for c, v in (await statuses(pid)).items() if v == "done")
    assert get_products_for_company(pid, cid)[0]["proof_text"] == "Soil testing"


async def test_internet_outage_does_not_mark_companies_as_without_source(engine, make_project, monkeypatch):
    _, pid, jid = await make_project(20)
    engine.internet = False
    real_sleep = asyncio.sleep
    monkeypatch.setattr(job_engine.asyncio, "sleep", lambda s: real_sleep(min(s, 0.02)))

    async def behave(cid, native, name):
        await real_sleep(0.01)
        if engine.internet:
            return ok(cid, name, native)
        return CompanyResult(company_id=cid, native_id=native, company_name=name, needs_source=True,
                             profile=AgriProfile(description="x", confidence="", roles=[], products=[]), url_read=UrlReadResult())

    engine.behave = behave
    run = asyncio.create_task(engine.run(jid))
    await real_sleep(0.5)
    assert count(await statuses(pid), "pending") == 20
    engine.internet = True
    await run
    assert count(await statuses(pid), "done") == 20


async def test_no_usable_key_stops_the_job_and_keeps_companies(engine, make_project, monkeypatch):
    from backend.core.ai_capacity import NoUsableKeys
    _, pid, jid = await make_project(30)
    n = {"n": 0}

    async def behave(cid, native, name):
        await asyncio.sleep(0.01)
        n["n"] += 1
        if n["n"] > 12:
            raise NoUsableKeys("Mistral refuses this key.")
        return ok(cid, name, native)

    engine.behave = behave
    await engine.run(jid)
    j, st = await job(jid), await statuses(pid)
    assert j.status == "FAILED" and "Mistral refuses" in j.error_message and "Resume" in j.error_message
    assert count(st, "failed") == 0 and count(st, "done") >= 10 and count(st, "done") + count(st, "pending") == 30


def test_times_are_sent_as_utc():
    """Found on the screen: a key added a minute ago said "6 hours ago"."""
    from datetime import datetime

    from pydantic import TypeAdapter

    from backend.routers.utc_time import UtcTime
    assert TypeAdapter(UtcTime).dump_python(TypeAdapter(UtcTime).validate_python(datetime(2026, 1, 1, 10)), mode="json") == "2026-01-01T10:00:00Z"
