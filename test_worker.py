"""The inbox scheduler creates real events and shuts down without orphaned work."""
import asyncio
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading

import pytest


def test_periodic_worker_generates_real_inbox_event(client, auth_headers, add_notice, monkeypatch):
    from api import notifications, worker

    add_notice(days_until=7)
    assert client.put("/me/notification-preferences", headers=auth_headers, json={"enabled": True}).status_code == 200
    real_generate = notifications.generate_due_notifications

    async def run():
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()

        def generate_then_stop():
            count = real_generate()
            loop.call_soon_threadsafe(stop.set)
            return count

        monkeypatch.setattr(notifications, "generate_due_notifications", generate_then_stop)
        await asyncio.wait_for(worker.run_periodically(stop, 60), timeout=2)

    asyncio.run(run())
    result = client.get("/me/notifications", headers=auth_headers).json()
    assert result["total"] == 1
    assert result["items"][0]["days_before"] == 7


def test_worker_retries_database_error_without_logging_sensitive_details(client, auth_headers, add_notice, monkeypatch, caplog):
    from api import notifications, worker

    add_notice(days_until=1)
    assert client.put("/me/notification-preferences", headers=auth_headers, json={"enabled": True}).status_code == 200
    real_generate = notifications.generate_due_notifications

    async def run():
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        first = True

        def transient_failure_then_generate():
            nonlocal first
            if first:
                first = False
                raise sqlite3.OperationalError("password=do-not-log-this")
            count = real_generate()
            loop.call_soon_threadsafe(stop.set)
            return count

        monkeypatch.setattr(notifications, "generate_due_notifications", transient_failure_then_generate)
        await asyncio.wait_for(worker.run_periodically(stop, 0.01), timeout=2)

    asyncio.run(run())
    assert client.get("/me/notifications", headers=auth_headers).json()["total"] == 1
    assert "OperationalError" in caplog.text
    assert "do-not-log-this" not in caplog.text


def test_stop_wakes_interval_wait_without_another_tick(monkeypatch):
    from api import notifications, worker

    async def run():
        stop, started = asyncio.Event(), asyncio.Event()
        loop = asyncio.get_running_loop()
        ticks = []

        def tick():
            ticks.append(1)
            loop.call_soon_threadsafe(started.set)
            return 0

        monkeypatch.setattr(notifications, "generate_due_notifications", tick)
        task = asyncio.create_task(worker.run_periodically(stop, 3600))
        await asyncio.wait_for(started.wait(), timeout=2)
        await asyncio.sleep(0)
        stop.set()
        await asyncio.wait_for(task, timeout=0.5)
        assert len(ticks) == 1

    asyncio.run(run())


@pytest.mark.parametrize("cancel", [False, True])
def test_shutdown_waits_for_in_progress_thread(monkeypatch, cancel):
    from api import notifications, worker

    async def run():
        stop, started = asyncio.Event(), asyncio.Event()
        release, finished = threading.Event(), threading.Event()
        loop = asyncio.get_running_loop()

        def blocked_tick():
            loop.call_soon_threadsafe(started.set)
            release.wait(timeout=2)
            finished.set()
            return 0

        monkeypatch.setattr(notifications, "generate_due_notifications", blocked_tick)
        task = asyncio.create_task(worker.run_periodically(stop, 60))
        try:
            await asyncio.wait_for(started.wait(), timeout=2)
            if cancel:
                task.cancel()
            else:
                stop.set()
            await asyncio.sleep(0.01)
            assert not task.done(), "Shutdown must wait before disposing the database"
        finally:
            release.set()
            if cancel:
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                await task
        assert finished.is_set()

    asyncio.run(run())


def test_once_cli_initializes_database_and_prints_generated_count(tmp_path, scholarship_db):
    target = tmp_path / "worker-accounts.db"
    environ = dict(os.environ, DATABASE_URL="sqlite:///" + target.as_posix(),
                   APP_ENV="test", KOSAF_DB=str(scholarship_db))
    environ["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
    result = subprocess.run([sys.executable, "-m", "api.worker", "--once"], cwd=tmp_path,
                            env=environ, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "0"
    with sqlite3.connect(target) as connection:
        assert connection.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
        assert connection.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 5
