"""Durable snapshots of the SQLite database.

A container host (Streamlit Community Cloud included) rebuilds the app from the
Git repository, so a database file written next to the code disappears on the
next restart. This module keeps the data safe in two places:

* a local snapshot at ``data/backups/studioagent-latest.db.gz``, written after
  every autopilot step and every manual change, and
* an optional copy in the project's Git repository, pushed through the GitHub
  contents API with a token from ``GITHUB_TOKEN`` (environment variable or
  Streamlit secret).

On startup the saved copy is restored into an empty database, or merged into
an existing one. Merging is idempotent: businesses are matched by source
record and by normalised identity, manual lead data on the local row always
wins, child rows are matched on their own timestamp, and the discovery queue
keeps the schedule it already has. Running it twice therefore adds nothing and
never trips a unique constraint, which is what keeps a restarted autopilot from
re-adding businesses the database already had.
"""

from __future__ import annotations

import base64
import gzip
import logging
import os
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

import httpx

from database.connection import (
    PROJECT_ROOT,
    database_url,
    dispose_engine,
    init_db,
)
from database.models import utcnow

logger = logging.getLogger(__name__)

SQLITE_HEADER = b"SQLite format 3\x00"

DEFAULT_GITHUB_REPO = "malekdev0/studioagent"
DEFAULT_GITHUB_PATH = "data/backup/studioagent-latest.db.gz"
# The snapshot lives on its own branch: the host deploys from ``main``, and a
# commit there would restart the app on every save.
DEFAULT_GITHUB_BRANCH = "studioagent-data"
GITHUB_API = "https://api.github.com"

# Minimum seconds between two automatic snapshots, so a fast loop does not
# upload the database on every small write.
MIN_AUTOSAVE_INTERVAL_SECONDS = 20.0

# Columns copied onto an existing business only when the local value is empty.
_BUSINESS_FILL_COLUMNS = (
    "name",
    "name_normalized",
    "category",
    "country",
    "city",
    "address",
    "address_normalized",
    "phone",
    "website",
    "website_domain",
    "latitude",
    "longitude",
    "email",
    "instagram",
    "facebook",
    "contacted_at",
    "contacted_via",
)

# Child tables and the columns that identify one of their rows.
_CHILD_TABLES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("website_inspections", ("business_id", "inspected_at", "status")),
    ("opportunities", ("business_id", "category", "detected_at")),
    ("lead_scores", ("business_id", "calculated_at")),
    ("lead_activities", ("business_id", "activity_type", "created_at")),
    ("outreach_messages", ("business_id", "channel", "created_at")),
)

_lock = threading.RLock()
_upload_lock = threading.Lock()
_state: dict[str, Any] = {
    "bootstrapped": False,
    "last_attempt": 0.0,
    "local_saved_at": None,
    "local_size": 0,
    "last_sync": None,
    "last_error": None,
    "last_action": None,
}
_store_cache: dict[str, "GitHubStore"] = {}


# --------------------------------------------------------------- sqlite paths
def current_sqlite_path() -> Optional[Path]:
    """The database file behind the configured URL, or None for other engines."""
    url = database_url()
    if not url.startswith("sqlite:"):
        return None
    if url.startswith("sqlite:///"):
        value = url[len("sqlite:///") :]
    elif url.startswith("sqlite://"):
        value = url[len("sqlite://") :]
    else:
        return None
    value = value.split("?", 1)[0]
    if not value or value == ":memory:":
        return None
    return Path(value)


def local_backup_path() -> Path:
    """Where the local snapshot lives (overridable for tests)."""
    override = os.environ.get("STUDIOAGENT_BACKUP_PATH")
    if override:
        return Path(override)
    return PROJECT_ROOT / "data" / "backups" / "studioagent-latest.db.gz"


def snapshot_bytes(path: Optional[Path] = None) -> bytes:
    """A consistent, gzip-compressed copy of the database (WAL included)."""
    source = Path(path) if path is not None else current_sqlite_path()
    if source is None or not source.exists():
        raise FileNotFoundError("The database file does not exist yet")

    tmp = source.with_name(source.name + ".snapshot")
    try:
        with sqlite3.connect(f"file:{source}?mode=ro", uri=True, timeout=30) as src:
            with sqlite3.connect(tmp) as dst:
                src.backup(dst)
        return gzip.compress(tmp.read_bytes(), mtime=0)
    finally:
        tmp.unlink(missing_ok=True)


def _unwrap(payload: bytes) -> bytes:
    if payload[:2] == b"\x1f\x8b":
        payload = gzip.decompress(payload)
    if not payload.startswith(SQLITE_HEADER):
        raise ValueError("That file is not a StudioAgent database backup")
    return payload


def _read_local_backup() -> Optional[bytes]:
    try:
        path = local_backup_path()
        if path.exists():
            return path.read_bytes()
    except OSError:
        logger.warning("Could not read the local database backup", exc_info=True)
    return None


def _write_local_backup(payload: bytes) -> None:
    try:
        target = local_backup_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_bytes(payload)
        os.replace(tmp, target)
        _state["local_saved_at"] = utcnow()
        _state["local_size"] = len(payload)
    except OSError:
        logger.warning("Could not write the local database backup", exc_info=True)


def restore_bytes(payload: bytes, path: Optional[Path] = None) -> None:
    """Replace the database file with a backup, keeping the schema current."""
    live = path is None
    target = Path(path) if path is not None else current_sqlite_path()
    if target is None:
        raise ValueError("This database is not a SQLite file, so it cannot be restored")
    raw = _unwrap(payload)

    target.parent.mkdir(parents=True, exist_ok=True)
    if live:
        dispose_engine()
    tmp = target.with_name(target.name + ".restore")
    try:
        tmp.write_bytes(raw)
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    for suffix in ("-wal", "-shm"):
        Path(str(target) + suffix).unlink(missing_ok=True)
    if live:
        init_db()
    logger.info("Database restored from a snapshot (%s bytes)", len(raw))


# --------------------------------------------------------------------- merging
def merge_databases(source_path: Path, target_path: Path) -> dict[str, int]:
    """Merge another StudioAgent database into this one without conflicts.

    Businesses keep their local manual data; only fields the local row is
    missing are filled in. Everything already present is skipped, so merging
    the same snapshot twice changes nothing.
    """
    _unwrap(source_path.read_bytes())
    counts = {
        "businesses_added": 0,
        "businesses_known": 0,
        "businesses_updated": 0,
        "inspections_added": 0,
        "opportunities_added": 0,
        "scores_added": 0,
        "activities_added": 0,
        "messages_added": 0,
        "jobs_added": 0,
        "runs_added": 0,
        "settings_added": 0,
    }

    conn = sqlite3.connect(target_path, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("ATTACH DATABASE ? AS snap", (str(source_path),))
        conn.execute("BEGIN IMMEDIATE")

        if _has_table(conn, "snap", "user_settings"):
            for row in conn.execute('SELECT * FROM snap."user_settings"'):
                exists = conn.execute(
                    "SELECT 1 FROM user_settings WHERE key = ?", (row["key"],)
                ).fetchone()
                if exists is None:
                    _insert_row(conn, "user_settings", row)
                    counts["settings_added"] += 1

        id_map: dict[int, int] = {}
        if _has_table(conn, "snap", "businesses"):
            for row in conn.execute('SELECT * FROM snap."businesses" ORDER BY id'):
                local = _find_business(conn, row)
                if local is None:
                    new_id = _insert_row(conn, "businesses", row)
                    id_map[int(row["id"])] = int(new_id)
                    counts["businesses_added"] += 1
                else:
                    id_map[int(row["id"])] = int(local["id"])
                    counts["businesses_known"] += 1
                    if _fill_business(conn, local, row):
                        counts["businesses_updated"] += 1

        for table, key_columns in _CHILD_TABLES:
            if not _has_table(conn, "snap", table):
                continue
            added = 0
            for row in conn.execute(f'SELECT * FROM snap."{table}" ORDER BY id'):
                business_id = id_map.get(int(row["business_id"]))
                if business_id is None:
                    continue
                where = " AND ".join(f'"{column}" = ?' for column in key_columns)
                params = [business_id if column == "business_id" else row[column]
                          for column in key_columns]
                if conn.execute(
                    f'SELECT 1 FROM "{table}" WHERE {where} LIMIT 1', params
                ).fetchone():
                    continue
                _insert_row(conn, table, row, {"business_id": business_id})
                added += 1
            counts[
                {
                    "website_inspections": "inspections_added",
                    "opportunities": "opportunities_added",
                    "lead_scores": "scores_added",
                    "lead_activities": "activities_added",
                    "outreach_messages": "messages_added",
                }[table]
            ] = added

        # The queue is scheduling state, not data: a job that already exists
        # keeps its local next_run, attempts and status.
        if _has_table(conn, "snap", "discovery_jobs"):
            for row in conn.execute('SELECT * FROM snap."discovery_jobs" ORDER BY id'):
                exists = conn.execute(
                    "SELECT 1 FROM discovery_jobs "
                    "WHERE source = ? AND region_key = ? AND category = ?",
                    (row["source"], row["region_key"], row["category"]),
                ).fetchone()
                if exists is None:
                    _insert_row(conn, "discovery_jobs", row)
                    counts["jobs_added"] += 1

        if _has_table(conn, "snap", "scheduler_runs"):
            for row in conn.execute('SELECT * FROM snap."scheduler_runs" ORDER BY id'):
                exists = conn.execute(
                    "SELECT 1 FROM scheduler_runs WHERE task = ? AND started_at = ?",
                    (row["task"], row["started_at"]),
                ).fetchone()
                if exists is None:
                    _insert_row(conn, "scheduler_runs", row)
                    counts["runs_added"] += 1

        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        try:
            conn.execute("DETACH DATABASE snap")
        except sqlite3.Error:
            pass
        conn.close()
    return counts


def merge_bytes(payload: bytes, path: Optional[Path] = None) -> dict[str, int]:
    """Merge a (possibly compressed) backup file into the live database."""
    target = Path(path) if path is not None else current_sqlite_path()
    if target is None:
        raise ValueError("This database is not a SQLite file, so it cannot be merged")
    raw = _unwrap(payload)
    tmp = target.with_name(target.name + ".incoming")
    try:
        tmp.write_bytes(raw)
        return merge_databases(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def merge_changed(counts: dict[str, int]) -> bool:
    """True when the merge added or updated something worth saving again."""
    return any(
        value
        for key, value in counts.items()
        if key not in {"businesses_known"}
    )


def _has_table(conn: sqlite3.Connection, schema: str, table: str) -> bool:
    row = conn.execute(
        f"SELECT 1 FROM {schema}.sqlite_master WHERE type = 'table' AND name = ?",
        (table,),
    ).fetchone()
    return row is not None


def _table_columns(conn: sqlite3.Connection, schema: str, table: str) -> list[str]:
    return [
        row[1] for row in conn.execute(f'PRAGMA {schema}.table_info("{table}")')
    ]


def _insert_row(
    conn: sqlite3.Connection,
    table: str,
    row: sqlite3.Row,
    overrides: Optional[dict[str, Any]] = None,
) -> int:
    values = dict(row)
    values.pop("id", None)
    if overrides:
        values.update(overrides)
    columns = _table_columns(conn, "main", table)
    use = [column for column in values if column in columns]
    placeholders = ", ".join("?" for _ in use)
    quoted = ", ".join('"' + column.replace('"', '\"\"') + '"' for column in use)
    cursor = conn.execute(
        f'INSERT INTO "{table}" ({quoted}) VALUES ({placeholders})',
        [values[column] for column in use],
    )
    return int(cursor.lastrowid or 0)


def _find_business(conn: sqlite3.Connection, row: sqlite3.Row) -> Optional[sqlite3.Row]:
    found = conn.execute(
        "SELECT * FROM businesses WHERE source = ? AND source_id = ?",
        (row["source"], row["source_id"]),
    ).fetchone()
    if found is not None:
        return found
    return conn.execute(
        "SELECT * FROM businesses "
        "WHERE name_normalized = ? "
        "AND IFNULL(country, '') = IFNULL(?, '') "
        "AND lower(trim(IFNULL(city, ''))) = lower(trim(IFNULL(?, ''))) "
        "AND lower(trim(IFNULL(address_normalized, ''))) "
        "= lower(trim(IFNULL(?, ''))) "
        "LIMIT 1",
        (
            row["name_normalized"],
            row["country"],
            row["city"],
            row["address_normalized"],
        ),
    ).fetchone()


def _fill_business(
    conn: sqlite3.Connection, local: sqlite3.Row, incoming: sqlite3.Row
) -> bool:
    """Fill empty source fields; never touch status, notes, tags or favourites."""
    updates: dict[str, Any] = {}
    for column in _BUSINESS_FILL_COLUMNS:
        if column not in incoming.keys():
            continue
        local_value = local[column]
        incoming_value = incoming[column]
        if (local_value is None or local_value == "") and incoming_value not in (None, ""):
            updates[column] = incoming_value
    if updates:
        assignments = ", ".join(f'"{column}" = ?' for column in updates)
        conn.execute(
            f"UPDATE businesses SET {assignments} WHERE id = ?",
            [*updates.values(), local["id"]],
        )
    return bool(updates)


# ------------------------------------------------------------------- db state
def _db_is_empty(path: Path) -> bool:
    """True when nothing worth keeping is stored yet."""
    if not path.exists():
        return True
    try:
        conn = sqlite3.connect(path, timeout=30)
    except sqlite3.Error:
        return True
    try:
        for table in ("businesses", "discovery_jobs", "user_settings", "scheduler_runs"):
            if not _has_table(conn, "main", table):
                continue
            if int(conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]) > 0:
                return False
        return True
    except sqlite3.Error:
        return True
    finally:
        conn.close()


def _business_count(path: Path) -> int:
    try:
        with sqlite3.connect(path, timeout=30) as conn:
            if not _has_table(conn, "main", "businesses"):
                return 0
            return int(conn.execute("SELECT COUNT(*) FROM businesses").fetchone()[0])
    except sqlite3.Error:
        return 0


# ------------------------------------------------------------------ remote copy
@dataclass(frozen=True)
class RemoteConfig:
    token: str
    repo: str
    path: str
    branch: str


def _setting(name: str) -> Optional[str]:
    """Read a setting from Streamlit secrets first, then the environment."""
    try:
        import streamlit as st

        try:
            value = st.secrets[name]
        except Exception:  # noqa: BLE001 - no secrets file, or not running in Streamlit
            value = None
        if value:
            return str(value).strip()
    except Exception:  # noqa: BLE001 - Streamlit is not importable in a plain script
        pass
    value = os.environ.get(name)
    return value.strip() if value else None


def remote_config() -> Optional[RemoteConfig]:
    token = _setting("GITHUB_TOKEN")
    if not token:
        return None
    return RemoteConfig(
        token=token,
        repo=_setting("GITHUB_REPO") or DEFAULT_GITHUB_REPO,
        path=_setting("GITHUB_BACKUP_PATH") or DEFAULT_GITHUB_PATH,
        branch=_setting("GITHUB_BRANCH") or DEFAULT_GITHUB_BRANCH,
    )


class GitHubStore:
    """Read and write the snapshot file in the project's Git repository."""

    def __init__(
        self,
        config: RemoteConfig,
        client: Optional[httpx.Client] = None,
    ) -> None:
        self.config = config
        self._sha: Optional[str] = None
        self._client = client or httpx.Client(
            timeout=30.0,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {config.token}",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "StudioAgent/0.2 (database backup)",
            },
        )
        self._owns_client = client is None

    @property
    def _url(self) -> str:
        return (
            f"{GITHUB_API}/repos/{self.config.repo}/contents/"
            f"{quote(self.config.path)}"
        )

    def download(self) -> Optional[bytes]:
        response = self._client.get(self._url, params={"ref": self.config.branch})
        if response.status_code == 404:
            self._sha = None
            return None
        response.raise_for_status()
        payload = response.json()
        self._sha = payload.get("sha")
        content = payload.get("content") or ""
        if content:
            return base64.b64decode(content)
        # GitHub leaves the body out of files above ~1 MB. Ask for the raw
        # media type on the same API URL: it keeps the token, so it also works
        # for a private repository (the plain download_url does not).
        raw = self._client.get(
            self._url,
            params={"ref": self.config.branch},
            headers={"Accept": "application/vnd.github.raw"},
        )
        raw.raise_for_status()
        return raw.content

    def _branch_exists(self) -> bool:
        response = self._client.get(
            f"{GITHUB_API}/repos/{self.config.repo}/git/ref/"
            f"{quote(f'heads/{self.config.branch}')}"
        )
        if response.status_code == 200:
            return True
        if response.status_code in (404, 409):
            return False
        response.raise_for_status()
        return False

    def _ensure_branch(self) -> None:
        """Create the backup branch from the repository head when it is missing."""
        if self._branch_exists():
            return
        repo = self._client.get(f"{GITHUB_API}/repos/{self.config.repo}")
        repo.raise_for_status()
        head_branch = repo.json().get("default_branch") or "main"
        head = self._client.get(
            f"{GITHUB_API}/repos/{self.config.repo}/git/ref/heads/{head_branch}"
        )
        head.raise_for_status()
        sha = (head.json().get("object") or {}).get("sha")
        if not sha:
            raise RuntimeError("The repository has no commit to branch the backup from")
        created = self._client.post(
            f"{GITHUB_API}/repos/{self.config.repo}/git/refs",
            json={"ref": f"refs/heads/{self.config.branch}", "sha": sha},
        )
        if created.status_code not in (201, 422):
            raise RuntimeError(
                "GitHub could not create the backup branch "
                f"(HTTP {created.status_code}): {created.text[:200]}"
            )

    def upload(self, data: bytes, message: str) -> None:
        self._ensure_branch()
        body: dict[str, Any] = {
            "message": message,
            "content": base64.b64encode(data).decode("ascii"),
            "branch": self.config.branch,
        }
        if self._sha is None:
            self._refresh_sha()
        if self._sha:
            body["sha"] = self._sha

        response = self._client.put(self._url, json=body)
        if response.status_code in (409, 422):
            # Another container saved a newer copy; retry once on top of it.
            self._refresh_sha()
            if self._sha:
                body["sha"] = self._sha
            response = self._client.put(self._url, json=body)
        if response.status_code not in (200, 201):
            raise RuntimeError(
                f"GitHub refused the backup (HTTP {response.status_code}): "
                f"{response.text[:200]}"
            )
        self._sha = (response.json().get("content") or {}).get("sha") or self._sha

    def _refresh_sha(self) -> None:
        response = self._client.get(self._url, params={"ref": self.config.branch})
        if response.status_code == 404:
            self._sha = None
            return
        response.raise_for_status()
        self._sha = response.json().get("sha")

    def close(self) -> None:
        if self._owns_client:
            self._client.close()


def get_store() -> Optional[GitHubStore]:
    config = remote_config()
    if config is None:
        return None
    key = f"{config.repo}|{config.path}|{config.branch}"
    store = _store_cache.get(key)
    if store is None:
        store = GitHubStore(config)
        _store_cache[key] = store
    return store


# -------------------------------------------------------------------- lifecycle
def prepare_database() -> dict[str, Any]:
    """Create the schema, then restore or merge the saved copy once per process."""
    with _lock:
        if _state["bootstrapped"]:
            return status()
        _state["bootstrapped"] = True

    try:
        init_db()
        path = current_sqlite_path()
        if path is None:
            return status()

        store = get_store()
        restored = False
        if store is not None:
            try:
                payload = store.download()
            except Exception as exc:  # noqa: BLE001 - the app must still start
                _record_error("Could not read the saved copy from GitHub", exc)
                payload = None
            if payload:
                try:
                    if _db_is_empty(path):
                        restore_bytes(payload, path)
                        _state["last_action"] = (
                            "Restored the saved database from the project repository."
                        )
                        restored = True
                    else:
                        counts = merge_bytes(payload, path)
                        _state["last_action"] = merge_summary(counts)
                        if merge_changed(counts):
                            autosave(force=True, reason="startup merge")
                except Exception as exc:  # noqa: BLE001 - never block the dashboard
                    _record_error("Could not restore the saved database", exc)

        if not restored and _db_is_empty(path):
            local = _read_local_backup()
            if local:
                try:
                    restore_bytes(local, path)
                    _state["last_action"] = (
                        "Restored the database from the local backup file."
                    )
                except Exception as exc:  # noqa: BLE001
                    _record_error("Could not restore the local backup", exc)

        if not _db_is_empty(path):
            _write_local_backup(snapshot_bytes(path))
    except Exception as exc:  # noqa: BLE001 - a broken backup must not hide the app
        _record_error("Database startup failed", exc)
        logger.exception("Database startup failed")
    return status()


def autosave(reason: str = "", force: bool = False) -> bool:
    """Write and upload a snapshot of the current database.

    Cheap to call from write paths: repeated calls within
    ``MIN_AUTOSAVE_INTERVAL_SECONDS`` are skipped unless ``force`` is set, and
    a second thread never starts an overlapping upload.
    """
    path = current_sqlite_path()
    if path is None or not path.exists():
        return False

    now = time.monotonic()
    with _lock:
        if not force and now - float(_state["last_attempt"]) < MIN_AUTOSAVE_INTERVAL_SECONDS:
            return False
        _state["last_attempt"] = now

    if _db_is_empty(path):
        return False

    try:
        payload = snapshot_bytes(path)
    except Exception as exc:  # noqa: BLE001 - saving must never break the app
        _record_error("Could not snapshot the database", exc)
        return False

    _write_local_backup(payload)

    store = get_store()
    if store is None:
        return True
    if not _upload_lock.acquire(blocking=False):
        return False
    try:
        message = f"StudioAgent database checkpoint ({reason})" if reason else (
            "StudioAgent database checkpoint"
        )
        store.upload(payload, message)
    except Exception as exc:  # noqa: BLE001 - report in the UI, keep running
        _record_error("Could not upload the database copy to GitHub", exc)
        return False
    finally:
        _upload_lock.release()

    _state["last_sync"] = utcnow()
    _state["last_error"] = None
    _state["last_action"] = f"Saved to GitHub ({_business_count(path):,} businesses)."
    return True


def merge_summary(counts: dict[str, int]) -> str:
    added = counts["businesses_added"]
    if not merge_changed(counts):
        return "The saved copy already matches this database; nothing to merge."
    return (
        f"Merged the saved copy: {added:,} new business(es), "
        f"{counts['businesses_known']:,} already known, "
        f"{counts['inspections_added']:,} check(s) restored."
    )


def _record_error(prefix: str, exc: BaseException) -> None:
    message = f"{prefix}: {exc}"
    _state["last_error"] = message
    logger.warning(message)


def status() -> dict[str, Any]:
    """What the dashboard shows about backup and sync."""
    config = remote_config()
    path = local_backup_path()
    size = 0
    saved_at = _state["local_saved_at"]
    if path.exists():
        try:
            size = path.stat().st_size
            if saved_at is None:
                saved_at = datetime.fromtimestamp(path.stat().st_mtime).replace(
                    tzinfo=None
                )
        except OSError:
            size = 0
    return {
        "local_path": str(path),
        "local_size": int(size),
        "local_saved_at": saved_at,
        "remote_configured": config is not None,
        "repo": config.repo if config else (_setting("GITHUB_REPO") or DEFAULT_GITHUB_REPO),
        "branch": config.branch if config else DEFAULT_GITHUB_BRANCH,
        "remote_path": config.path if config else DEFAULT_GITHUB_PATH,
        "last_sync": _state["last_sync"],
        "last_error": _state["last_error"],
        "last_action": _state["last_action"],
        "businesses": _business_count(current_sqlite_path() or Path("/nonexistent")),
    }


def reset_state_for_tests() -> None:
    """Forget the process-level startup flag (used by tests)."""
    with _lock:
        _state.update(
            bootstrapped=False,
            last_attempt=0.0,
            last_sync=None,
            last_error=None,
            last_action=None,
        )
        _store_cache.clear()
