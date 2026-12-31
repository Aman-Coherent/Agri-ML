import os
import sqlite3
import subprocess
import sys

START = "import asyncio; from backend.db.database import init_db; input(); asyncio.run(init_db())"


def _start_together(folder, n=4):
    env = {**os.environ, "AGRI_DATA_DIR": str(folder), "DATABASE_URL": f"sqlite+aiosqlite:///{(folder / 'app.db').as_posix()}"}
    running = [
        subprocess.Popen([sys.executable, "-c", START], env=env, stdin=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        for _ in range(n)
    ]
    for p in running:  # everything is loaded before the start signal
        p.stdin.write("\n")
    for p in running:
        p.stdin.flush()
    errors = [p.communicate(timeout=120)[1] for p in running]
    assert [p.returncode for p in running] == [0] * n, next(e for e, p in zip(errors, running) if p.returncode)[-600:]


def test_backend_and_worker_can_start_at_the_same_moment(tmp_path):
    """Found in a full test: one of them crashed on "table users already exists"."""
    _start_together(tmp_path)
    # An older database that still misses columns.
    con = sqlite3.connect(tmp_path / "app.db")
    for table, column in (("user_api_keys", "problem"), ("user_api_keys", "checked_at"), ("company_inputs", "proven_count")):
        con.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
    con.commit()
    con.close()
    _start_together(tmp_path)
    con = sqlite3.connect(tmp_path / "app.db")
    assert "problem" in {row[1] for row in con.execute("PRAGMA table_info(user_api_keys)")}
    con.close()


def test_the_website_works_on_both_names_of_this_pc():
    """Found live: the start window links to 127.0.0.1:3001, the backend only
    accepted localhost:3001, and the dashboard said "Failed to fetch"."""
    from backend.config import Settings
    assert Settings(CORS_ORIGINS="http://localhost:3001").cors_origins_list == ["http://localhost:3001", "http://127.0.0.1:3001"]
    assert Settings(CORS_ORIGINS="http://127.0.0.1:3001").cors_origins_list == ["http://127.0.0.1:3001", "http://localhost:3001"]
    assert Settings(CORS_ORIGINS="https://agri.example.com").cors_origins_list == ["https://agri.example.com"]
