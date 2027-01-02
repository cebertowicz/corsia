"""Startup repair groups sibling paths and keeps reversible archives recoverable."""

import json
from pathlib import Path

from loguru import logger


def test_repair_lists_once_per_owner_and_includes_archived(isolated_db, monkeypatch, tmp_path):
    from automation.worker_start_repair import repair_worker_start_dirs
    from infra import config
    from infra.database import get_db

    monkeypatch.setattr(config, "WORKSPACE", tmp_path)
    folder = tmp_path / ".threads" / "owner" / "workers"
    folder.mkdir(parents=True)
    (folder / "1").mkdir()
    db = get_db()
    try:
        db.execute("INSERT INTO threads (id,user_id,created_at,updated_at) VALUES ('owner','user','t','t')")
        for number, state in ((1, "active"), (2, "dormant"), (3, "archived"), (4, "purged")):
            db.execute(
                "INSERT INTO threads (id,user_id,spawned_by,lifecycle_state,confinement,"
                "confined_read_dirs,created_at,updated_at) VALUES (?, 'user', 'owner', ?, 'untrusted', ?, 't', 't')",
                (f"child{number}", state, json.dumps([str(folder / str(number))])),
            )
        db.commit()
    finally:
        db.close()

    listed = []
    real_iterdir = Path.iterdir

    def track(path):
        if path == folder:
            listed.append(path)
        return real_iterdir(path)

    warnings = []
    sink = logger.add(lambda message: warnings.append(message.record["message"]), level="WARNING")
    monkeypatch.setattr(Path, "iterdir", track)
    try:
        repair_worker_start_dirs()
    finally:
        logger.remove(sink)
    assert listed == [folder]
    assert all((folder / str(n)).is_dir() for n in (1, 2, 3))
    assert not (folder / "4").exists()
    assert "repaired 2 worker start directories" in warnings
