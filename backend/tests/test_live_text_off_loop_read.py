"""An off-loop read of an open document's text never touches the live CRDT doc.

The Activity list reads an open email draft's text from a database read-pool
thread (``tools.action_gate._read_bytes``). pycrdt transactions are bound to the
thread that opened them, so a read on another thread while the event loop is
merging a browser update fails, and a merge while that read holds the doc can
be dropped. The read must come from text the loop already settled.
"""
import threading

import pytest

from doceditor.live_text import create

pytestmark = pytest.mark.usefixtures("isolated_db")


def _browser_update(live, new_text: str) -> bytes:
    """One browser edit, made on a peer copy of the live doc."""
    peer = create("")
    peer.apply_update(live.doc.get_update())
    text = peer["text"]
    with peer.transaction():
        del text[0:len(str(text))]
        text += new_text
    return peer.get_update(live.doc.get_state())


@pytest.mark.asyncio
async def test_read_pool_read_during_a_browser_merge_lands_both(tmp_path, monkeypatch):
    from doceditor import live_tools
    from infra import config
    from tools import action_gate
    from tests.test_document_live_lane import open_lane

    live, _lane = await open_lane(tmp_path)
    entry = type("Entry", (), {"live": live})()
    monkeypatch.setattr(config, "WORKSPACE", tmp_path)
    monkeypatch.setattr(live_tools, "find_live", lambda path: entry if path == live.path.resolve() else None)

    seen: dict[str, object] = {}

    def read_on_pool_thread(_event) -> None:
        # Runs inside the loop thread's merge transaction, like a read-pool
        # thread that reaches the doc while a keystroke is being applied.
        if "read" in seen:
            return

        def reader() -> None:
            try:
                seen["read"] = action_gate._read_bytes("document.md")
            except BaseException as exc:  # pycrdt's PanicException is not an Exception
                seen["read"] = exc

        worker = threading.Thread(target=reader)
        worker.start()
        worker.join(5)

    subscription = live.doc.observe(read_on_pool_thread)
    try:
        live._apply(_browser_update(live, "hello quote typed"))
    finally:
        live.doc.unobserve(subscription)

    assert isinstance(seen.get("read"), bytes), f"off-loop read failed: {seen.get('read')!r}"
    assert seen["read"] in (b"hello quote", b"hello quote typed")
    assert live.text == "hello quote typed"
