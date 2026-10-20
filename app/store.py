"""Small SQLite persistence layer for jobs, destinations and simulated posts."""
from __future__ import annotations
import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from .settings import DATABASE_PATH

_lock = threading.RLock()


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _connect() -> sqlite3.Connection:
    DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DATABASE_PATH), timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    with _lock, _connect() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS jobs (
          job_id TEXT PRIMARY KEY, idempotency_key TEXT NOT NULL UNIQUE,
          request_hash TEXT NOT NULL, status TEXT NOT NULL, progress INTEGER NOT NULL,
          request_json TEXT NOT NULL, result_json TEXT, error_json TEXT,
          created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS destinations (
          destination_id TEXT PRIMARY KEY, record_json TEXT NOT NULL,
          created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
          url TEXT NOT NULL DEFAULT '', platform_key TEXT NOT NULL DEFAULT '',
          UNIQUE(url, platform_key)
        );
        CREATE TABLE IF NOT EXISTS mock_provider_posts (
          platform_post_id TEXT PRIMARY KEY,
          connector_key TEXT NOT NULL,
          idempotency_key TEXT NOT NULL UNIQUE,
          request_hash TEXT NOT NULL,
          provider_url TEXT NOT NULL,
          response_json TEXT NOT NULL,
          status TEXT NOT NULL,
          created_at TEXT NOT NULL,
          updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS simulated_posts (
          platform_post_id TEXT PRIMARY KEY, connector_key TEXT NOT NULL,
          idempotency_key TEXT NOT NULL UNIQUE, post_json TEXT NOT NULL,
          status TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """)
        # For existing databases created before URL/platform columns, add them safely.
        cols = {row[1] for row in conn.execute("PRAGMA table_info(destinations)").fetchall()}
        if "url" not in cols:
            conn.execute("ALTER TABLE destinations ADD COLUMN url TEXT NOT NULL DEFAULT ''")
        if "platform_key" not in cols:
            conn.execute("ALTER TABLE destinations ADD COLUMN platform_key TEXT NOT NULL DEFAULT ''")


def create_job(idempotency_key: str, request_payload: dict[str, Any], request_hash: str) -> tuple[dict[str, Any], bool]:
    now = utc_now()
    with _lock, _connect() as conn:
        existing = conn.execute("SELECT * FROM jobs WHERE idempotency_key=?", (idempotency_key,)).fetchone()
        if existing:
            if existing["request_hash"] != request_hash:
                raise ValueError("IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST")
            return _job_row(existing), False
        job_id = str(uuid.uuid4())
        conn.execute("INSERT INTO jobs(job_id,idempotency_key,request_hash,status,progress,request_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                     (job_id, idempotency_key, request_hash, "queued", 0, json.dumps(request_payload), now, now))
        row = conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
        return _job_row(row), True


def _job_row(row: sqlite3.Row) -> dict[str, Any]:
    out = dict(row)
    out["request"] = json.loads(out.pop("request_json"))
    out["result"] = json.loads(out.pop("result_json")) if out.get("result_json") else None
    out["error"] = json.loads(out.pop("error_json")) if out.get("error_json") else None
    return out


def get_job(job_id: str) -> dict[str, Any] | None:
    with _lock, _connect() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
        return _job_row(row) if row else None


def update_job(job_id: str, status: str, progress: int, result: dict[str, Any] | None = None,
               error: dict[str, Any] | None = None) -> None:
    with _lock, _connect() as conn:
        conn.execute("UPDATE jobs SET status=?,progress=?,result_json=?,error_json=?,updated_at=? WHERE job_id=?",
                     (status, progress, json.dumps(result) if result is not None else None,
                      json.dumps(error) if error is not None else None, utc_now(), job_id))


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def get_post_by_idempotency_key(idempotency_key: str) -> dict[str, Any] | None:
    """Return an existing simulated post for safe retry handling."""
    with _lock, _connect() as conn:
        row = conn.execute(
            "SELECT * FROM simulated_posts WHERE idempotency_key=?", (idempotency_key,)
        ).fetchone()
        return _post_row(row) if row else None


def count_recent_posts(destination_url: str, platform_key: str, since_iso: str) -> int:
    """Count non-deleted simulated posts for one normalised destination since a UTC cutoff."""
    wanted_url = str(destination_url).strip().rstrip("/").lower()
    wanted_platform = str(platform_key).strip().lower()
    if not wanted_url:
        return 0
    with _lock, _connect() as conn:
        rows = conn.execute(
            "SELECT post_json FROM simulated_posts WHERE status='published' AND created_at>=?",
            (since_iso,),
        ).fetchall()
    count = 0
    for row in rows:
        try:
            payload = json.loads(row[0])
            destination = payload.get("destination", {})
            got_url = str(destination.get("url", "")).strip().rstrip("/").lower()
            got_platform = str(destination.get("platform_key", destination.get("connector_key", ""))).strip().lower()
            if got_url == wanted_url and got_platform == wanted_platform:
                count += 1
        except (TypeError, ValueError, AttributeError):
            continue
    return count


def create_post(connector_key: str, idempotency_key: str, post_payload: dict[str, Any]) -> dict[str, Any]:
    """Create exactly one simulated post per key; reject reuse with different input."""
    with _lock, _connect() as conn:
        row = conn.execute("SELECT * FROM simulated_posts WHERE idempotency_key=?", (idempotency_key,)).fetchone()
        if row:
            existing = _post_row(row)
            if _canonical_json(existing["post"]) != _canonical_json(post_payload):
                raise ValueError("IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST")
            return existing
        post_id = "sim_" + uuid.uuid4().hex[:16]
        now = utc_now()
        conn.execute("INSERT INTO simulated_posts VALUES(?,?,?,?,?,?,?)",
                     (post_id, connector_key, idempotency_key, json.dumps(post_payload), "published", now, now))
        return _post_row(conn.execute("SELECT * FROM simulated_posts WHERE platform_post_id=?", (post_id,)).fetchone())


def _post_row(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["post"] = json.loads(d.pop("post_json"))
    return d


def get_post(platform_post_id: str) -> dict[str, Any] | None:
    with _lock, _connect() as conn:
        row = conn.execute("SELECT * FROM simulated_posts WHERE platform_post_id=?", (platform_post_id,)).fetchone()
        return _post_row(row) if row else None


def set_post_status(platform_post_id: str, status: str) -> bool:
    with _lock, _connect() as conn:
        cur = conn.execute("UPDATE simulated_posts SET status=?,updated_at=? WHERE platform_post_id=?",
                           (status, utc_now(), platform_post_id))
        return cur.rowcount > 0


def upsert_destination(record: dict[str, Any]) -> dict[str, Any]:
    url = str(record.get("url", "")).strip().rstrip("/").lower()
    platform = str(record.get("platform_key", "")).strip().lower()
    record = {**record, "url": url, "platform_key": platform}
    now = utc_now()
    with _lock, _connect() as conn:
        existing = conn.execute("SELECT destination_id FROM destinations WHERE url=? AND platform_key=?", (url, platform)).fetchone()
        destination_id = existing[0] if existing else str(uuid.uuid4())
        conn.execute("INSERT INTO destinations(destination_id,record_json,created_at,updated_at,url,platform_key) VALUES(?,?,?,?,?,?) "
                     "ON CONFLICT(destination_id) DO UPDATE SET record_json=excluded.record_json,updated_at=excluded.updated_at,url=excluded.url,platform_key=excluded.platform_key",
                     (destination_id, json.dumps({**record, "destination_id": destination_id}), now, now, url, platform))
        return {**record, "destination_id": destination_id}


def list_destinations() -> list[dict[str, Any]]:
    with _lock, _connect() as conn:
        rows = conn.execute("SELECT record_json FROM destinations ORDER BY created_at DESC").fetchall()
        return [json.loads(row[0]) for row in rows]


def _mock_provider_row(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    out = dict(row)
    out["response"] = json.loads(out.pop("response_json"))
    return out


def get_mock_provider_post_by_key(idempotency_key: str) -> dict[str, Any] | None:
    with _lock, _connect() as conn:
        row = conn.execute(
            "SELECT * FROM mock_provider_posts WHERE idempotency_key=?",
            (idempotency_key,),
        ).fetchone()
        return _mock_provider_row(row)


def get_mock_provider_post_by_id(platform_post_id: str) -> dict[str, Any] | None:
    with _lock, _connect() as conn:
        row = conn.execute(
            "SELECT * FROM mock_provider_posts WHERE platform_post_id=?",
            (platform_post_id,),
        ).fetchone()
        return _mock_provider_row(row)


def save_mock_provider_post(
    connector_key: str,
    idempotency_key: str,
    request_hash: str,
    provider_url: str,
    response: dict[str, Any],
) -> dict[str, Any]:
    now = utc_now()
    with _lock, _connect() as conn:
        conn.execute(
            """INSERT OR IGNORE INTO mock_provider_posts
               (platform_post_id, connector_key, idempotency_key, request_hash,
                provider_url, response_json, status, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                str(response["platform_post_id"]),
                connector_key,
                idempotency_key,
                request_hash,
                provider_url,
                json.dumps(response),
                str(response["status"]),
                now,
                now,
            ),
        )
        row = conn.execute(
            "SELECT * FROM mock_provider_posts WHERE idempotency_key=?",
            (idempotency_key,),
        ).fetchone()
        if row is None:
            raise RuntimeError("Provider post could not be persisted.")
        if row["request_hash"] != request_hash:
            raise ValueError("Idempotency key belongs to a different request.")
        return _mock_provider_row(row)


def update_mock_provider_post_status(platform_post_id: str, status: str) -> bool:
    with _lock, _connect() as conn:
        cur = conn.execute(
            "UPDATE mock_provider_posts SET status=?, updated_at=? "
            "WHERE platform_post_id=?",
            (status, utc_now(), platform_post_id),
        )
        return cur.rowcount > 0
