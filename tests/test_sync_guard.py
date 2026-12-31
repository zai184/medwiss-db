"""Reconcile must not lose entries, overlap with itself, or miss restored files.

Real files under tmp_path, stubbed DB session; no live Postgres.
"""

from unittest.mock import MagicMock

import pytest
from watchdog.events import FileCreatedEvent, FileDeletedEvent

from api.routers import files as files_router
from api.services import file_sync as fs
from api.services import source_watcher as sw
from api.services.sync_state import sync_state
from database.models import KnowledgeEntry
from pipeline.batch_processor import calculate_file_hash


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDWISS_CONTENT_ROOT", str(tmp_path))
    monkeypatch.setattr(fs, "apply_hierarchy_labels", lambda *a, **k: None)
    return tmp_path


def _db(*entries):
    db = MagicMock()
    db.query.return_value.filter.return_value.all.return_value = list(entries)
    return db


def _lightweight_db(*entries):
    """The lightweight sync first reads the known paths, then the entries."""
    db = _db()
    db.query.return_value.filter.return_value.all.side_effect = [
        [(e.source_path,) for e in entries],
        list(entries),
    ]
    return db


def _entry(path, id=1, file_hash="gone"):
    return KnowledgeEntry(id=id, titel="Titel", source_path=str(path), file_hash=file_hash)


def _file(path, content="x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path


def _known(path, id):
    """Entry for a file that is on disk and unchanged."""
    return _entry(path, id=id, file_hash=calculate_file_hash(path))


@pytest.mark.parametrize("state", ["empty_root", "folder_missing", "only_dot_files"])
def test_unavailable_source_folder_keeps_entries(root, state):
    entries = [_entry(root / "1_SOPs" / "a.pdf")]
    if state != "empty_root":
        other = _file(root / "2_Notfall" / "b.pdf")
        entries.append(_known(other, id=2))
    if state == "only_dot_files":
        _file(root / "1_SOPs" / ".a.pdf")
    db = _db(*entries)

    result = fs.FileSyncService(db).run_sync()

    db.delete.assert_not_called()
    assert result.deleted == 0
    assert result.changes.deleted_entries == []
    assert result.errors == ["1 Einträge behalten: Quellordner 1_SOPs fehlt oder ist leer"]


def test_deleted_file_in_available_folder_is_removed(root):
    kept = _known(_file(root / "1_SOPs" / "b.pdf"), id=2)
    gone = _entry(root / "1_SOPs" / "a.pdf")
    db = _db(gone, kept)

    result = fs.FileSyncService(db).run_sync()

    db.delete.assert_called_once_with(gone)
    assert (result.deleted, result.errors) == (1, [])


def test_renamed_source_folder_moves_entry(root):
    new = _file(root / "1_SOP" / "a.pdf")
    entry = _entry(root / "1_SOPs" / "a.pdf", id=7, file_hash=calculate_file_hash(new))
    db = _db(entry)

    result = fs.FileSyncService(db).run_sync()

    db.delete.assert_not_called()
    assert (entry.id, entry.source_path) == (7, str(new))
    assert result.errors == []


def test_manual_sync_message_names_the_folder(root):
    response = files_router.trigger_manual_sync(db=_db(_entry(root / "1_SOPs" / "a.pdf")))

    assert response.success is False
    assert "1_SOPs" in response.message


def test_lightweight_sync_keeps_entries_of_missing_folder(root):
    db = _lightweight_db(_entry(root / "1_SOPs" / "a.pdf"))

    response = files_router.trigger_lightweight_sync(db=db)

    db.delete.assert_not_called()
    assert response.success is False
    assert "1_SOPs" in response.message


def test_second_sync_changes_nothing_while_one_runs(root):
    _file(root / "1_SOPs" / "b.pdf")
    db = _db(_entry(root / "1_SOPs" / "a.pdf"))
    sync_state.set_running(True)
    try:
        with fs.exclusive_sync():
            manual = files_router.trigger_manual_sync(db=db)
            light = files_router.trigger_lightweight_sync(db=db)
        assert sync_state.is_running() is True
    finally:
        sync_state.set_running(False)

    for response in (manual, light):
        assert response.success is False
        assert "läuft bereits" in response.message
    assert db.method_calls == []


def test_failed_sync_releases_the_lock(root):
    _file(root / "1_SOPs" / "b.pdf")
    db = _lightweight_db(_entry(root / "1_SOPs" / "a.pdf"))
    db.commit.side_effect = RuntimeError("commit kaputt")
    assert "commit kaputt" in files_router.trigger_lightweight_sync(db=db).message

    broken = MagicMock()
    broken.query.side_effect = RuntimeError("db weg")
    assert files_router.trigger_manual_sync(db=broken).success is False

    with fs.exclusive_sync():
        pass


def test_sync_new_file_updates_entry_the_watcher_created(root, monkeypatch):
    path = _file(root / "1_SOPs" / "a.pdf")
    existing = _entry(path)
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = existing
    db.query.return_value.filter.return_value.all.return_value = []
    service = fs.FileSyncService(db)
    calls = []
    monkeypatch.setattr(
        service, "ingest_file", lambda p, entry=None: calls.append(entry) or entry
    )

    assert service.sync_new_file(path) is existing
    assert calls == [existing]


def test_watcher_ingests_a_restored_file(root, monkeypatch):
    monkeypatch.setattr(sw, "SETTLE_SECONDS", 0)
    monkeypatch.setattr(sw, "DELETE_GRACE_SECONDS", 0)
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = None
    monkeypatch.setattr(sw, "SessionLocal", lambda: db)
    service = MagicMock()
    monkeypatch.setattr(sw, "FileSyncService", lambda _db: service)
    handler = sw.SourceFolderEventHandler()
    path = _file(root / "1_SOPs" / "a.pdf")

    handler.on_created(FileCreatedEvent(str(path)))
    path.unlink()
    handler.on_deleted(FileDeletedEvent(str(path)))
    _file(path)
    handler.on_created(FileCreatedEvent(str(path)))

    assert service.sync_new_file.call_count == 2
