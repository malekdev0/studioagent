"""Snapshot, restore and merge tests for the durable database copy.

The rule under test: a restart restores the data, a merge never duplicates a
business or overwrites manual lead data, and merging twice changes nothing.
"""

from __future__ import annotations

import base64
import json
from datetime import datetime

import httpx
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from database.connection import dispose_engine
from database.migrations import ensure_schema
from database.models import (
    Business,
    DiscoveryJob,
    JobStatus,
    OutreachMessage,
    WebsiteInspection,
)
from leads.manager import LeadManager
from services import persistence
from tests.conftest import make_business


def _seed(path, populate) -> None:
    engine = create_engine(f"sqlite:///{path.as_posix()}", future=True)
    ensure_schema(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False, future=True)
    with factory() as session:
        populate(session)
        session.commit()
    engine.dispose()


def _count(path, model) -> int:
    engine = create_engine(f"sqlite:///{path.as_posix()}", future=True)
    factory = sessionmaker(bind=engine, expire_on_commit=False, future=True)
    with factory() as session:
        total = int(session.scalar(select(func.count(model.id))) or 0)
    engine.dispose()
    return total


def _first(path, model):
    engine = create_engine(f"sqlite:///{path.as_posix()}", future=True)
    factory = sessionmaker(bind=engine, expire_on_commit=False, future=True)
    with factory() as session:
        row = session.scalar(select(model))
    engine.dispose()
    return row


def test_snapshot_restore_roundtrip(tmp_path):
    source = tmp_path / "source.db"
    _seed(source, lambda session: LeadManager(session).upsert(make_business("Cafe Eins")))
    payload = persistence.snapshot_bytes(source)

    target = tmp_path / "target.db"
    persistence.restore_bytes(payload, target)

    assert _count(target, Business) == 1


def test_merge_adds_new_businesses_and_keeps_manual_lead_data(tmp_path):
    local = tmp_path / "local.db"

    def populate_local(session):
        result = LeadManager(session).upsert(
            make_business("Cafe Eins", source_id="node/1", city="Berlin")
        )
        result.business.status = "contacted"
        result.business.notes = "Called on Monday"
        result.business.tags = "vip"

    _seed(local, populate_local)

    incoming = tmp_path / "incoming.db"

    def populate_incoming(session):
        LeadManager(session).upsert(
            make_business(
                "Cafe Eins",
                source_id="node/1",
                city="Berlin",
                phone="+49 30 999",
                website="cafe-eins.de",
            )
        )
        LeadManager(session).upsert(
            make_business("Cafe Zwei", source_id="node/2", city="Berlin")
        )

    _seed(incoming, populate_incoming)

    counts = persistence.merge_bytes(persistence.snapshot_bytes(incoming), local)

    assert counts["businesses_added"] == 1
    assert counts["businesses_known"] == 1
    assert counts["businesses_updated"] == 1
    assert _count(local, Business) == 2

    business = _first(local, Business)
    assert business.status == "contacted"
    assert business.notes == "Called on Monday"
    assert business.tags == "vip"
    assert business.phone == "+49 30 999"
    assert business.website == "https://cafe-eins.de"


def test_merge_twice_adds_nothing(tmp_path):
    local = tmp_path / "local.db"
    _seed(local, lambda session: LeadManager(session).upsert(make_business("Cafe Eins")))

    incoming = tmp_path / "incoming.db"
    _seed(
        incoming,
        lambda session: LeadManager(session).upsert(
            make_business("Cafe Zwei", source_id="node/2")
        ),
    )
    payload = persistence.snapshot_bytes(incoming)

    first = persistence.merge_bytes(payload, local)
    second = persistence.merge_bytes(payload, local)

    assert first["businesses_added"] == 1
    assert not persistence.merge_changed(second)
    assert _count(local, Business) == 2


def test_merge_restores_inspections_and_scores_without_duplicating(tmp_path):
    local = tmp_path / "local.db"
    _seed(local, lambda session: LeadManager(session).upsert(make_business("Cafe Eins")))

    incoming = tmp_path / "incoming.db"

    def populate(session):
        result = LeadManager(session).upsert(make_business("Cafe Eins"))
        session.add(
            WebsiteInspection(
                business_id=result.business.id,
                status="ok",
                https_enabled=True,
                inspected_at=datetime(2026, 1, 2, 3, 4, 5),
            )
        )

    _seed(incoming, populate)
    payload = persistence.snapshot_bytes(incoming)

    assert persistence.merge_bytes(payload, local)["inspections_added"] == 1
    assert persistence.merge_bytes(payload, local)["inspections_added"] == 0
    assert _count(local, WebsiteInspection) == 1


def test_merge_keeps_the_local_discovery_schedule(tmp_path):
    local = tmp_path / "local.db"

    def populate_local(session):
        session.add(
            DiscoveryJob(
                source="openstreetmap",
                country="DE",
                region_key="DE-BE",
                area_field="ISO3166-2",
                area_code="DE-BE",
                category="cafes",
                status=JobStatus.DONE,
                next_run=datetime(2026, 2, 1, 0, 0),
            )
        )

    _seed(local, populate_local)

    incoming = tmp_path / "incoming.db"

    def populate_incoming(session):
        session.add(
            DiscoveryJob(
                source="openstreetmap",
                country="DE",
                region_key="DE-BE",
                area_field="ISO3166-2",
                area_code="DE-BE",
                category="cafes",
                status=JobStatus.PENDING,
                next_run=datetime(2030, 1, 1, 0, 0),
            )
        )

    _seed(incoming, populate_incoming)

    counts = persistence.merge_bytes(persistence.snapshot_bytes(incoming), local)

    assert counts["jobs_added"] == 0
    assert _count(local, DiscoveryJob) == 1
    job = _first(local, DiscoveryJob)
    assert job.status == JobStatus.DONE
    assert job.next_run == datetime(2026, 2, 1, 0, 0)


def test_restore_rejects_a_file_that_is_not_a_database(tmp_path):
    target = tmp_path / "target.db"

    try:
        persistence.restore_bytes(b"not a database", target)
    except ValueError as exc:
        assert "not a StudioAgent database" in str(exc)
    else:  # pragma: no cover - the guard must fire
        raise AssertionError("a non-SQLite payload must be rejected")


def test_startup_restores_the_saved_copy_into_an_empty_database(tmp_path, monkeypatch):
    source = tmp_path / "source.db"
    _seed(source, lambda session: LeadManager(session).upsert(make_business("Cafe Eins")))
    payload = persistence.snapshot_bytes(source)

    class FakeStore:
        def __init__(self) -> None:
            self.uploads: list[bytes] = []

        def download(self):
            return payload

        def upload(self, data, message):
            self.uploads.append(data)

    live = tmp_path / "live.db"
    monkeypatch.setenv("STUDIOAGENT_DATABASE_URL", f"sqlite:///{live.as_posix()}")
    monkeypatch.setenv("STUDIOAGENT_BACKUP_PATH", str(tmp_path / "backup.db.gz"))
    fake = FakeStore()
    monkeypatch.setattr(persistence, "get_store", lambda: fake)
    persistence.reset_state_for_tests()

    try:
        persistence.prepare_database()
        assert _count(live, Business) == 1
        assert persistence.status()["remote_configured"] is False
    finally:
        dispose_engine()
        persistence.reset_state_for_tests()


def test_github_store_uploads_then_downloads():
    stored: dict[str, bytes] = {}
    created_refs: list[str] = []
    branch_exists = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal branch_exists
        path = request.url.path
        if path.endswith("/git/refs") and request.method == "POST":
            created_refs.append(json.loads(request.content)["ref"])
            branch_exists = True
            return httpx.Response(201, json={})
        if path.endswith("/git/ref/heads/main"):
            return httpx.Response(200, json={"object": {"sha": "base-sha"}})
        if "/git/ref/" in path:
            if branch_exists:
                return httpx.Response(200, json={"object": {"sha": "base-sha"}})
            return httpx.Response(404)
        if "/contents/" in path:
            if request.method == "GET":
                if not stored:
                    return httpx.Response(404)
                return httpx.Response(
                    200,
                    json={
                        "sha": "sha-1",
                        "content": base64.b64encode(stored["data"]).decode("ascii"),
                    },
                )
            body = json.loads(request.content)
            stored["data"] = base64.b64decode(body["content"])
            assert body["branch"] == persistence.DEFAULT_GITHUB_BRANCH
            return httpx.Response(200, json={"content": {"sha": "sha-2"}})
        if path == "/repos/owner/repo":
            return httpx.Response(200, json={"default_branch": "main"})
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    config = persistence.RemoteConfig(
        token="test-token",
        repo="owner/repo",
        path="data/backup/studioagent-latest.db.gz",
        branch=persistence.DEFAULT_GITHUB_BRANCH,
    )
    store = persistence.GitHubStore(config, client=client)

    assert store.download() is None
    store.upload(b"snapshot-bytes", "checkpoint")
    # The snapshot never lands on the branch the host deploys from.
    assert persistence.DEFAULT_GITHUB_BRANCH != "main"
    assert created_refs == [f"refs/heads/{persistence.DEFAULT_GITHUB_BRANCH}"]
    assert stored["data"] == b"snapshot-bytes"
    assert store.download() == b"snapshot-bytes"


def test_github_store_reads_large_files_through_the_raw_media_type():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        accept = request.headers.get("Accept", "")
        seen.append(accept)
        if accept == "application/vnd.github.raw":
            return httpx.Response(200, content=b"large-payload")
        return httpx.Response(
            200, json={"sha": "sha-large", "content": "", "encoding": "none"}
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    config = persistence.RemoteConfig(
        token="test-token",
        repo="owner/private-repo",
        path="data/backup/studioagent-latest.db.gz",
        branch=persistence.DEFAULT_GITHUB_BRANCH,
    )
    store = persistence.GitHubStore(config, client=client)

    assert store.download() == b"large-payload"
    assert seen[-1] == "application/vnd.github.raw"


def test_merge_restores_contacts_and_outreach_log(tmp_path):
    incoming = tmp_path / "incoming.db"

    def populate(session):
        business = LeadManager(session).upsert(
            make_business("Cafe Kontakt", source_id="node/9")
        ).business
        business.email = "hello@cafe.de"
        business.instagram = "cafekontakt"
        business.contacted_at = datetime(2026, 1, 2, 10, 0)
        business.contacted_via = "email"
        session.add(
            OutreachMessage(
                business_id=business.id,
                channel="email",
                contact="hello@cafe.de",
                status="sent",
                created_at=datetime(2026, 1, 2, 10, 0),
            )
        )

    _seed(incoming, populate)

    local = tmp_path / "local.db"
    _seed(
        local,
        lambda session: LeadManager(session).upsert(
            make_business("Cafe Kontakt", source_id="node/9")
        ),
    )

    counts = persistence.merge_databases(incoming, local)
    assert counts["businesses_known"] == 1

    restored = _first(local, Business)
    assert restored.email == "hello@cafe.de"
    assert restored.instagram == "cafekontakt"
    assert restored.contacted_via == "email"
    assert _count(local, OutreachMessage) == 1

    # Merging the same snapshot again never duplicates the message log.
    persistence.merge_databases(incoming, local)
    assert _count(local, OutreachMessage) == 1
