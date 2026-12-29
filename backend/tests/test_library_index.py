from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import errno
import os
from threading import Barrier

import pytest

from library import index


def _index_payload(*, withdrawn: bool = False) -> dict:
    return {
        "skills": [{
            "name": "sample",
            "description": "A sample skill.",
            "version": "1.0.0",
            "license": "MIT",
            "source": {
                "repository": "cebertowicz/corsia-library",
                "path": "skills/sample",
                "commit": "0123456789abcdef" * 2 + "01234567",
            },
            "files": [{"path": "SKILL.md", "sha256": "sha256:" + "a" * 64}],
            "withdrawn": withdrawn,
            "withdrawn_reason": "Superseded by sample-v2" if withdrawn else None,
        }],
    }


def test_own_and_pinned_rows_validate_and_cache_offline(monkeypatch, tmp_path):
    _seams(monkeypatch, tmp_path)
    payload = _index_payload()
    own = deepcopy(payload["skills"][0])
    own.update(name="own", source="library", url="skills/own/SKILL.md")
    payload["skills"].append(own)
    monkeypatch.setattr(index, "_fetch_index", lambda: payload)
    result = index.load_index()
    assert result.items[1]["source"] == {
        "repository": "cebertowicz/corsia-library", "path": "skills/own", "commit": "main",
    }
    monkeypatch.setattr(index, "_fetch_index", lambda: (_ for _ in ()).throw(OSError("offline")))
    assert index.load_index().items == result.items


@pytest.mark.parametrize("source", ["other", {"repository": "example/other", "path": "skills/sample", "commit": "main"}])
def test_unrecognized_source_and_unpinned_external_source_are_rejected(source):
    payload = _index_payload()
    payload["skills"][0]["source"] = source
    with pytest.raises(index.LibraryIndexValidationError):
        index._validate_index(payload)


@pytest.mark.parametrize("url", ["skills/../SKILL.md", "skills/./SKILL.md", "skills/x/../../SKILL.md", "packs/x/"])
def test_own_skill_rejects_unsafe_or_wrong_urls(url):
    payload = _index_payload()
    payload["skills"][0].update(source="library", url=url)
    with pytest.raises(index.LibraryIndexValidationError):
        index._validate_index(payload)


def _seams(monkeypatch, tmp_path, *, now: float = 1_000.0) -> list[float]:
    clock = [now]
    monkeypatch.setattr(index, "_state_root", lambda: tmp_path / "state")
    monkeypatch.setattr(index.time, "time", lambda: clock[0])
    return clock


def test_first_raw_fetch_without_a_cache_is_refreshed(monkeypatch, tmp_path):
    _seams(monkeypatch, tmp_path)
    payload = _index_payload()
    monkeypatch.setattr(index, "_fetch_index", lambda: payload)

    result = index.load_index()

    assert result.items == (payload["skills"][0],)
    assert result.index_age == "just now"
    assert (tmp_path / "state" / "library" / "index.json").exists()
    assert result.refreshed is True
    assert result.generations == {"sample": 1}


def test_unchanged_second_raw_fetch_is_not_refreshed(monkeypatch, tmp_path):
    _seams(monkeypatch, tmp_path)
    payload = _index_payload()
    calls = []
    monkeypatch.setattr(index, "_fetch_index", lambda: calls.append(1) or payload)

    index.load_index()
    unchanged = index.load_index()

    assert calls == [1, 1]
    assert unchanged.refreshed is False
    assert unchanged.generations == {"sample": 1}


def test_changed_raw_fetch_is_refreshed(monkeypatch, tmp_path):
    _seams(monkeypatch, tmp_path)
    initial = _index_payload()
    changed = deepcopy(initial)
    changed["skills"][0]["version"] = "1.1.0"
    payloads = iter((initial, changed))
    monkeypatch.setattr(index, "_fetch_index", lambda: next(payloads))

    index.load_index()
    refreshed = index.load_index()

    assert refreshed.items == (changed["skills"][0],)
    assert refreshed.refreshed is True
    assert refreshed.generations == {"sample": 2}


def test_unrelated_index_changes_preserve_an_item_generation(monkeypatch, tmp_path):
    _seams(monkeypatch, tmp_path)
    initial = _index_payload()
    changed = deepcopy(initial)
    other = deepcopy(changed["skills"][0])
    other["name"] = "other"
    changed["skills"].append(other)
    payloads = iter((initial, changed))
    monkeypatch.setattr(index, "_fetch_index", lambda: next(payloads))

    index.load_index()
    refreshed = index.load_index()

    assert refreshed.generations == {"sample": 1, "other": 1}


def test_stale_cache_is_used_when_raw_fetch_fails(monkeypatch, tmp_path):
    clock = _seams(monkeypatch, tmp_path)
    payload = _index_payload()
    monkeypatch.setattr(index, "_fetch_index", lambda: payload)
    index.load_index()
    clock[0] += 7_200
    monkeypatch.setattr(index, "_fetch_index", lambda: (_ for _ in ()).throw(OSError("offline")))

    result = index.load_index()

    assert result.items == (payload["skills"][0],)
    assert result.index_age == "2 hours ago"


def test_unsupported_rows_are_skipped_from_remote_and_existing_cache(monkeypatch, tmp_path):
    import json

    _seams(monkeypatch, tmp_path)
    payload = _index_payload()
    from tests.test_library_pack_index import pack_row

    blueprint = pack_row()
    payload["skills"] += [blueprint, {"kind": "pack", "pack_kind": "connector"},
                          {"kind": "pack", "pack_kind": "workflow"}, {"kind": "future"}]
    monkeypatch.setattr(index, "_fetch_index", lambda: payload)
    assert index.load_index().items == (payload["skills"][0], blueprint)
    cache = tmp_path / "state" / "library" / "index.json"
    cache.write_text(json.dumps({"fetched_at": 1000, "index": payload, "generations": {"sample": 1}}))
    monkeypatch.setattr(index, "_fetch_index", lambda: (_ for _ in ()).throw(OSError("offline")))
    assert index.load_index().items == (payload["skills"][0], blueprint)
    blueprint.pop("digest")
    cache.write_text(json.dumps({"fetched_at": 1000, "index": payload}))
    with pytest.raises(index.LibraryUnreachableError):
        index.load_index()
    monkeypatch.setattr(index, "_fetch_index", lambda: payload)
    with pytest.raises(index.LibraryIndexValidationError, match="digest"):
        index.load_index()


def test_no_cache_failure_is_loud_and_machine_readable(monkeypatch, tmp_path):
    _seams(monkeypatch, tmp_path)
    monkeypatch.setattr(index, "_fetch_index", lambda: (_ for _ in ()).throw(OSError("offline")))

    with pytest.raises(index.LibraryUnreachableError, match="library_unreachable"):
        index.load_index()


def test_withdrawn_row_is_valid_and_preserved(monkeypatch, tmp_path):
    _seams(monkeypatch, tmp_path)
    payload = _index_payload(withdrawn=True)
    monkeypatch.setattr(index, "_fetch_index", lambda: payload)

    result = index.load_index()

    assert result.items[0]["withdrawn"] is True
    assert result.items[0]["withdrawn_reason"] == "Superseded by sample-v2"


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda payload: payload["skills"][0]["files"][0].update(path="../escape"), "unsafe relative path"),
        (lambda payload: payload["skills"][0]["source"].update(path="/absolute"), "unsafe relative path"),
        (lambda payload: payload["skills"][0]["files"][0].update(sha256="not-a-hash"), "sha256"),
        (lambda payload: payload["skills"][0]["source"].update(commit="short"), "40-character SHA"),
        (lambda payload: payload["skills"][0].update(files=[]), "include SKILL.md"),
        (lambda payload: payload["skills"][0]["files"].append({"path": "skill.md", "sha256": "a" * 64}), "unique, ignoring case"),
        (lambda payload: payload["skills"].append(deepcopy(payload["skills"][0])), "item names must be unique"),
    ],
)
def test_rejects_unsafe_paths_and_hashes(monkeypatch, tmp_path, mutate, message):
    _seams(monkeypatch, tmp_path)
    payload = deepcopy(_index_payload())
    mutate(payload)
    monkeypatch.setattr(index, "_fetch_index", lambda: payload)

    with pytest.raises(index.LibraryIndexValidationError, match=message):
        index.load_index()


def test_a_library_search_answers_when_the_offline_copy_cannot_be_saved(monkeypatch, tmp_path, caplog):
    from library import producer
    from tools import skill_library_common

    _seams(monkeypatch, tmp_path)
    payload = _index_payload()
    monkeypatch.setattr(index, "_fetch_index", lambda: payload)
    monkeypatch.setattr(producer, "request_refresh", lambda: None)
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "library").write_text("a file where the folder belongs")

    with caplog.at_level("WARNING", logger="library.index"):
        result = skill_library_common.index()

    assert result.items == (payload["skills"][0],)
    assert result.index_age == "just now"
    assert [record.levelname for record in caplog.records if record.name == "library.index"] == ["WARNING"]


def test_a_failed_save_keeps_the_earlier_copy_and_leaves_no_temporary_file(monkeypatch, tmp_path):
    _seams(monkeypatch, tmp_path)
    earlier = _index_payload()
    monkeypatch.setattr(index, "_fetch_index", lambda: earlier)
    index.load_index()
    newer = deepcopy(earlier)
    newer["skills"][0]["version"] = "1.1.0"
    monkeypatch.setattr(index, "_fetch_index", lambda: newer)

    def full_disk(*_args, **_kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", full_disk)
        assert index.load_index().items[0]["version"] == "1.1.0"

    assert [path.name for path in (tmp_path / "state" / "library").iterdir()] == ["index.json"]
    monkeypatch.setattr(index, "_fetch_index", lambda: (_ for _ in ()).throw(OSError("offline")))
    assert index.load_index().items[0]["version"] == "1.0.0"


def test_two_saves_at_once_both_succeed_and_leave_a_readable_copy(monkeypatch, tmp_path):
    _seams(monkeypatch, tmp_path)
    items = index._validate_index(_index_payload())
    both_staged = Barrier(2)
    replace = os.replace

    def replace_once_both_are_staged(*args, **kwargs):
        both_staged.wait(timeout=10)
        return replace(*args, **kwargs)

    monkeypatch.setattr(os, "replace", replace_once_both_are_staged)
    with ThreadPoolExecutor(max_workers=2) as pool:
        saves = [pool.submit(index._write_cache, items, 1_000.0, {"sample": 1}) for _ in range(2)]
    for save in saves:
        save.result()

    assert index._read_cache() == (items, 1_000.0, {"sample": 1})
    assert [path.name for path in (tmp_path / "state" / "library").iterdir()] == ["index.json"]
