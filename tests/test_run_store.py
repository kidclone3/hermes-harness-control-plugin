from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from harness_control.store import RunStore


def _metadata(run_id: str, *, state: str = "running") -> dict[str, object]:
    return {
        "run_id": run_id,
        "harness": "codex",
        "session": "backend",
        "cwd": "/tmp/repo",
        "state": state,
        "returncode": None,
        "stderr": "",
        "error": None,
    }


def test_run_store_uses_delete_journal_for_sqlite_wal_reset_safety(tmp_path: Path) -> None:
    store = RunStore(tmp_path, max_events=10, max_event_bytes=10_000, max_runs=4)

    with sqlite3.connect(store.path) as connection:
        mode = connection.execute("PRAGMA journal_mode").fetchone()[0]

    assert mode == "delete"


def test_run_store_persists_events_and_terminal_state_across_instances(
    tmp_path: Path,
) -> None:
    store = RunStore(tmp_path, max_events=10, max_event_bytes=10_000, max_runs=4)
    store.create(_metadata("run-1"))
    store.append("run-1", {"jsonrpc": "2.0", "method": "session/update"})
    store.update("run-1", state="completed", returncode=0)

    reopened = RunStore(tmp_path, max_events=10, max_event_bytes=10_000, max_runs=4)
    result = reopened.events("run-1", cursor=0, limit=10)

    assert result["state"] == "completed"
    assert result["returncode"] == 0
    assert result["event_count"] == 1
    assert result["events"] == [{"jsonrpc": "2.0", "method": "session/update"}]
    assert result["next_cursor"] == 1


def test_run_store_bounds_events_and_preserves_absolute_cursor(tmp_path: Path) -> None:
    store = RunStore(tmp_path, max_events=2, max_event_bytes=10_000, max_runs=4)
    store.create(_metadata("run-1"))
    store.append("run-1", {"n": 0})
    store.append("run-1", {"n": 1})
    store.append("run-1", {"n": 2})

    with pytest.raises(ValueError, match="cursor 0 expired"):
        store.events("run-1", cursor=0, limit=10)

    result = store.events("run-1", cursor=1, limit=10)
    assert result["oldest_cursor"] == 1
    assert result["event_count"] == 3
    assert result["events"] == [{"n": 1}, {"n": 2}]
    assert result["next_cursor"] == 3


_CHILD = """
import sys
from harness_control.store import RunStore

data_dir, run_id = sys.argv[1], sys.argv[2]
store = RunStore(data_dir, max_events=10, max_event_bytes=10_000, max_runs=4)
store.create({"run_id": run_id, "harness": "codex", "session": "backend", "cwd": "/tmp/repo",
              "state": "running", "returncode": None, "stderr": "", "error": None})
if len(sys.argv) > 3:
    print("ready", flush=True)
    sys.stdin.readline()
"""


def _open_store(tmp_path: Path) -> RunStore:
    return RunStore(tmp_path, max_events=10, max_event_bytes=10_000, max_runs=4)


@pytest.mark.skipif(os.name == "nt", reason="POSIX process liveness")
def test_run_store_marks_records_of_exited_owner_interrupted(tmp_path: Path) -> None:
    subprocess.run(
        [sys.executable, "-c", _CHILD, str(tmp_path), "run-1"],
        cwd=Path(__file__).resolve().parents[1],
        check=True,
        capture_output=True,
        text=True,
    )

    result = _open_store(tmp_path).events("run-1", cursor=0, limit=10)

    assert result["state"] == "interrupted"
    assert result["error"] == "Hermes stopped before this harness run completed"


@pytest.mark.skipif(os.name == "nt", reason="POSIX process liveness")
def test_run_store_keeps_running_record_of_live_parallel_process(tmp_path: Path) -> None:
    child = subprocess.Popen(
        [sys.executable, "-c", _CHILD, str(tmp_path), "run-1", "wait"],
        cwd=Path(__file__).resolve().parents[1],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        assert child.stdout.readline().strip() == "ready"

        result = _open_store(tmp_path).events("run-1", cursor=0, limit=10)

        assert result["state"] == "running"
        assert result["error"] is None
    finally:
        child.stdin.close()
        child.wait(timeout=10)

    result = _open_store(tmp_path).events("run-1", cursor=0, limit=10)

    assert result["state"] == "interrupted"


def test_run_store_migrates_legacy_schema_and_interrupts_unowned_rows(
    tmp_path: Path,
) -> None:
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / "runs.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute(
            """
            CREATE TABLE runs (
                run_id TEXT PRIMARY KEY, harness TEXT NOT NULL, session TEXT NOT NULL,
                cwd TEXT NOT NULL, state TEXT NOT NULL,
                total_events INTEGER NOT NULL DEFAULT 0,
                oldest_cursor INTEGER NOT NULL DEFAULT 0,
                event_bytes INTEGER NOT NULL DEFAULT 0, returncode INTEGER,
                stderr TEXT NOT NULL DEFAULT '', error TEXT,
                created_at REAL NOT NULL, updated_at REAL NOT NULL
            )
            """
        )
        connection.execute(
            "INSERT INTO runs VALUES ('legacy', 'codex', 's', '/tmp', 'running', 0, 0, 0,"
            " NULL, '', NULL, 0, 0)"
        )

    result = _open_store(tmp_path).events("legacy", cursor=0, limit=10)

    assert result["state"] == "interrupted"
    with sqlite3.connect(path) as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(runs)")}
    assert "owner_pid" in columns


@pytest.mark.skipif(os.name == "nt", reason="POSIX process liveness")
def test_run_store_preserves_running_record_when_owner_liveness_is_uncertain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _open_store(tmp_path)
    store.create(_metadata("run-1"))
    child = subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.stdin.readline()"], stdin=subprocess.PIPE
    )
    try:
        with sqlite3.connect(store.path) as connection:
            connection.execute("UPDATE runs SET owner_pid = ?", (child.pid,))
        monkeypatch.setattr(
            "harness_control.store.os.kill",
            lambda pid, sig: (_ for _ in ()).throw(PermissionError()),
        )

        result = _open_store(tmp_path).events("run-1", cursor=0, limit=10)
    finally:
        child.stdin.close()
        child.wait(timeout=10)

    assert result["state"] == "running"


def test_run_store_create_records_owning_pid(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    store.create(_metadata("run-1"))

    with sqlite3.connect(store.path) as connection:
        owner = connection.execute("SELECT owner_pid FROM runs").fetchone()[0]

    assert owner == os.getpid()


def test_run_store_prunes_oldest_terminal_run_before_capacity(tmp_path: Path) -> None:
    store = RunStore(tmp_path, max_events=10, max_event_bytes=10_000, max_runs=2)
    store.create(_metadata("run-1", state="completed"))
    store.create(_metadata("run-2", state="running"))
    store.create(_metadata("run-3", state="running"))

    with pytest.raises(ValueError, match="unknown run_id"):
        store.events("run-1", cursor=0, limit=10)
    assert store.events("run-2", cursor=0, limit=10)["state"] == "running"
    assert store.events("run-3", cursor=0, limit=10)["state"] == "running"


def test_run_store_refuses_capacity_eviction_when_all_runs_are_active(
    tmp_path: Path,
) -> None:
    store = RunStore(tmp_path, max_events=10, max_event_bytes=10_000, max_runs=1)
    store.create(_metadata("run-1", state="running"))

    with pytest.raises(ValueError, match="maximum active harness runs"):
        store.create(_metadata("run-2", state="running"))
