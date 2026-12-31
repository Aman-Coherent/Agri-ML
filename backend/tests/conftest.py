"""Every test run works on its own empty data folder and an in-memory Redis -
never on the real database, results or API keys."""
import os
import tempfile

_TMP = tempfile.mkdtemp(prefix="agri_tests_")
os.environ["AGRI_DATA_DIR"] = _TMP
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_TMP.replace(os.sep, '/')}/app.db"
os.environ.setdefault("NEXTAUTH_SECRET", "test-secret-that-is-long-enough-for-hs256")
os.environ["REDIS_URL"] = "redis://127.0.0.1:1/1"  # must never be reached

import fakeredis  # noqa: E402
import pytest  # noqa: E402

from backend.db.database import SessionLocal, init_db  # noqa: E402
from backend.db.models import CompanyInput, Job, Project, User  # noqa: E402


@pytest.fixture
async def redis():
    client = fakeredis.FakeAsyncRedis()
    yield client
    await client.aclose()


@pytest.fixture
async def make_project():
    await init_db()
    counter = {"n": 0}

    async def make(companies: int, mode: str = "both", job_status: str = "QUEUED", concurrency: int = 10, **fields):
        counter["n"] += 1
        async with SessionLocal() as s:
            user = User(email=f"{os.urandom(6).hex()}@test.local", id=os.urandom(8).hex())
            s.add(user)
            await s.flush()
            project = Project(user_id=user.id, name="Test", mode=mode, total_companies=companies)
            s.add(project)
            await s.flush()
            s.add_all(
                CompanyInput(project_id=project.id, row_index=i, native_id=str(i), company_name=f"Company {i}",
                             location="Leeds", url=f"https://c{i}.example.com", **fields)
                for i in range(companies)
            )
            job = Job(project_id=project.id, user_id=user.id, status=job_status, mode=mode, concurrency=concurrency, total=companies)
            s.add(job)
            await s.commit()
            return user.id, project.id, job.id

    return make
