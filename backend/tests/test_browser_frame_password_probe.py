"""Out-of-process frames in the password probe and read guard, over a fake CDP connection.

The real-Chrome case is tests/test_browser_frame_password_real.py; these cover the shapes it can't stage cheaply:
nested frames, a hidden frame element, an unreadable frame owner and a page with too many frames.
"""
import asyncio
import json

import pytest

from host_access import browser_cdp, browser_cdp_batch, browser_control, browser_cdp_frames, browser_steps, browser_step_lifecycle as lifecycle
from host_access.browser_cdp import PasswordProbe
from host_access.browser_session_state import BrowserSessionError
from tests.test_browser_password_guard import clean_password_guard  # noqa: F401 - autouse fixture

SHOWN, HIDDEN = [0, 0, 10, 0, 10, 10, 0, 10], [0] * 8


def key(*path) -> int:
    """The probe's key for a node reached through frames: key((element, session), ..., node).

    Each frame is its element's backendNodeId and the session of the document it shows, whose loader id is
    FramedPage's default for that session unless one is given: (element, session, loader).
    """
    document = None
    for element, session, *loader in path[:-1]:
        element_key = browser_cdp_frames.node_key(document, element)
        document = browser_cdp_frames.document_key(element_key, loader[0] if loader else f"loader-{session}")
    return browser_cdp_frames.node_key(document, path[-1])


class FramedPage:
    """One CDP connection over several documents, each a session: None is the top document.

    ``documents`` maps a session to its password inputs ({backendNodeId: shown}), other elements' boxes and its
    child frames [(session, frame element backendNodeId, element shown)]. Node ids restart in every document.
    """

    def __init__(self, documents):
        self.documents = documents
        self.session_id, self.parents, self.attached = None, {}, []
        self._session_parents = {}
        self.calls = []

    def __call__(self, _endpoint, **_options):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    def session_parents(self, session_id):
        return self._session_parents.setdefault(session_id, {})

    async def call(self, method, **params):
        return await self.call_in(None, method, **params)

    async def call_in(self, session_id, method, **params):
        self.calls.append((session_id, method))
        doc = self.documents[session_id]
        frames = doc.get("frames", [])
        if method == "Target.setAutoAttach":
            self.attached += [{"sessionId": child, "targetInfo": {"type": "iframe", "targetId": f"target-{child}"},
                               "parentSessionId": session_id} for child, _, _ in frames]
            return {}
        if method == "DOM.getFrameOwner":
            return {"backendNodeId": next(owner for child, owner, _ in frames if params["frameId"] == f"target-{child}")}
        if method == "DOM.getSearchResults":
            return {"nodeIds": list(doc.get("passwords", {}))}
        if method == "DOM.describeNode":
            return {"node": {"nodeName": "INPUT", "nodeId": params["nodeId"], "backendNodeId": params["nodeId"],
                             "attributes": ["type", "password"]}}
        if method == "DOM.getBoxModel":
            shown = {**doc.get("passwords", {}), **doc.get("boxes", {}), **{owner: up for _, owner, up in frames}}
            return {"model": {"border": SHOWN if shown.get(params["backendNodeId"]) else HIDDEN}}
        if method == "Page.getFrameTree":
            loader = doc.get("loader", "visit" if session_id is None else f"loader-{session_id}")
            return {"frameTree": {"frame": {"loaderId": loader, "url": "https://shop.example/"}}}
        return {
            "DOM.getDocument": {"root": {"nodeId": 1}},
            "DOM.performSearch": {"searchId": "search", "resultCount": len(doc.get("passwords", {}))},
            "DOM.discardSearchResults": {},
            "Inspector.enable": {},
        }[method]


async def _probe(monkeypatch, documents, known=None):
    page = FramedPage(documents)
    monkeypatch.setattr(browser_cdp, "CdpClient", page)
    return await browser_cdp.page_password_probe("ws://page.test", known or {}), page


@pytest.mark.asyncio
async def test_password_fields_in_cross_origin_and_nested_frames_are_found_under_their_frame_element(monkeypatch):
    # The same node id (5) in the page, a frame and the frame inside it names three different fields.
    probe, page = await _probe(monkeypatch, {
        None: {"passwords": {5: True}, "frames": [("outer", 10, True)]},
        "outer": {"passwords": {5: True}, "frames": [("inner", 11, True)]},
        "inner": {"passwords": {5: True}},
    })
    assert probe.visible_nodes == probe.present_nodes == frozenset({5, key((10, "outer"), 5), key((10, "outer"), (11, "inner"), 5)})
    assert {browser_cdp_frames.frame_owner(node) for node in probe.visible_nodes} == {5, 10}
    # Each document is searched on its own session, and the search is discarded there.
    for session in (None, "outer", "inner"):
        assert (session, "DOM.performSearch") in page.calls and (session, "DOM.discardSearchResults") in page.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("hidden", ["outer", "inner"])
async def test_a_field_counts_as_visible_only_while_every_frame_element_above_it_shows(monkeypatch, hidden):
    probe, _ = await _probe(monkeypatch, {
        None: {"frames": [("outer", 10, hidden != "outer")]},
        "outer": {"passwords": {5: True}, "frames": [("inner", 11, hidden != "inner")]},
        "inner": {"passwords": {5: True}},
    })
    assert probe.present_nodes == frozenset({key((10, "outer"), 5), key((10, "outer"), (11, "inner"), 5)})
    assert probe.visible_nodes == (frozenset() if hidden == "outer" else frozenset({key((10, "outer"), 5)}))


@pytest.mark.asyncio
async def test_a_known_frame_field_stays_guarded_on_its_visit_after_it_stops_matching(monkeypatch):
    """A reveal toggle can turn the frame's field into a text input; the visit still counts it while it shows."""
    probe, _ = await _probe(monkeypatch, {None: {"frames": [("outer", 10, True)]}, "outer": {"boxes": {5: True}}},
                            known={"visit": frozenset({key((10, "outer"), 5)}), "other-visit": frozenset({key((10, "outer"), 6)})})
    assert probe.visible_nodes == frozenset({key((10, "outer"), 5)}) and probe.present_nodes == frozenset()


@pytest.mark.asyncio
async def test_a_known_field_in_a_frame_that_went_away_is_not_reported(monkeypatch):
    probe, _ = await _probe(monkeypatch, {None: {}}, known={"visit": frozenset({key((10, "outer"), 5)})})
    assert probe.visible_nodes == frozenset()


@pytest.mark.asyncio
@pytest.mark.parametrize("owner", [None, 0, -3, 1 << 32, "10", True])
async def test_a_frame_whose_element_cant_be_read_fails_the_page_check(monkeypatch, owner):
    with pytest.raises(BrowserSessionError, match="couldn't be checked"):
        await _probe(monkeypatch, {None: {"frames": [("outer", owner, True)]}, "outer": {}})


@pytest.mark.asyncio
async def test_a_page_with_more_frames_than_the_limit_fails_the_page_check(monkeypatch):
    frames = [(f"frame-{n}", n + 1, True) for n in range(browser_cdp_frames.FRAME_LIMIT)]
    documents = {None: {"frames": frames}, **{session: {} for session, _, _ in frames}}
    with pytest.raises(BrowserSessionError, match="couldn't be checked"):
        await _probe(monkeypatch, documents)
    # At the limit itself the page is checked.
    documents[None]["frames"] = frames[:-1]
    probe, _ = await _probe(monkeypatch, documents)
    assert probe.visible_nodes == frozenset()


@pytest.mark.asyncio
async def test_a_frame_attached_under_another_session_is_not_taken_for_a_child(monkeypatch):
    page = FramedPage({None: {}})
    monkeypatch.setattr(browser_cdp, "CdpClient", page)
    page.attached.append({"sessionId": "stray", "targetInfo": {"type": "iframe", "targetId": "target-stray"},
                          "parentSessionId": "elsewhere"})
    assert await browser_cdp_frames.child_frames(page, page) == []


@pytest.mark.asyncio
async def test_a_known_frame_field_is_dropped_once_its_frame_navigates_to_a_new_document(monkeypatch):
    """A new document in the frame restarts its node ids, so the left document's field must not match one of them.

    Node 5 was the password field of the frame's earlier document; in the document it shows now, 5 is a shown
    element that is not a password field. Matching it would keep the step open until the top page navigates.
    """
    left = key((10, "outer", "earlier-document"), 5)
    probe, _ = await _probe(monkeypatch, {None: {"frames": [("outer", 10, True)]}, "outer": {"boxes": {5: True}}},
                            known={"visit": frozenset({left})})
    assert probe.visible_nodes == frozenset() and probe.present_nodes == frozenset()
    # The same frame, still on the document the field was seen in, keeps it guarded.
    probe, _ = await _probe(monkeypatch, {None: {"frames": [("outer", 10, True)]},
                                          "outer": {"boxes": {5: True}, "loader": "earlier-document"}},
                            known={"visit": frozenset({left})})
    assert probe.visible_nodes == frozenset({left})


@pytest.mark.asyncio
@pytest.mark.parametrize("loader", ["", None, 7])
async def test_a_frame_whose_document_cant_be_named_fails_the_page_check(monkeypatch, loader):
    with pytest.raises(BrowserSessionError, match="couldn't be checked"):
        await _probe(monkeypatch, {None: {"frames": [("outer", 10, True)]}, "outer": {"loader": loader}})


def test_node_keys_round_trip_and_reject_ids_out_of_range():
    nested = key((10, "outer"), (11, "inner"), 5)
    outer = browser_cdp_frames.document_key(10, "loader-outer")
    inner = browser_cdp_frames.document_key(browser_cdp_frames.node_key(outer, 11), "loader-inner")
    assert browser_cdp_frames.split_key(nested) == (inner, 5)
    assert browser_cdp_frames.split_key(key((10, "outer"), 5)) == (outer, 5)
    assert browser_cdp_frames.split_key(5) == (None, 5)
    assert browser_cdp_frames.frame_owner(nested) == 10 and browser_cdp_frames.frame_owner(5) == 5
    assert browser_cdp_frames.frame_owner(key((10, "outer"), 5)) == 10
    assert key((10, "outer"), 5) != key((5, "outer"), 10) != 5
    assert key((10, "outer"), 5) != key((10, "outer", "another-document"), 5)
    for node in (0, -1, 1 << 32, True, "5", None, 5.0):
        with pytest.raises(BrowserSessionError, match="couldn't be checked"):
            browser_cdp_frames.node_key(None, node)


@pytest.mark.asyncio
async def test_a_read_that_lands_on_a_guarded_fields_frame_element_is_refused(monkeypatch):
    """The hit test can only reach a cross-origin field through its frame element in the page, so that is refused."""
    field = key((10, "outer"), 5)
    shown = PasswordProbe("visit", "shop.example", frozenset({field}), present_nodes=frozenset({field}), shown_nodes=frozenset({field}))
    hidden = PasswordProbe("visit", "shop.example", frozenset(), present_nodes=frozenset({field}), shown_nodes=frozenset())
    responses = iter((shown,))

    async def probe(_known):
        return next(responses, hidden)

    async def open_step(thread_id, step):
        lifecycle._steps[thread_id] = step
        lifecycle._start_reprobe(thread_id, step)
        step.node_id = "password-step"

    async def settle_step(_thread_id, _step):
        pass

    monkeypatch.setattr(lifecycle, "_open_step", open_step)
    monkeypatch.setattr(lifecycle, "_settle_step", settle_step)
    monkeypatch.setattr(browser_steps, "publish_password_page", lambda *_args: None)
    with pytest.raises(BrowserSessionError, match="asks for a password"):
        await browser_control.require_page_access("thread", probe, ("snapshot",))
    await browser_control.require_page_access("thread", probe, ("snapshot",))

    # 10 is the frame's element; 5 is a different element in the page that shares the field's node id.
    located = {"@frame": 10, "@page-field": 5, "@link": 7}

    async def resolve(ref):
        return located[ref]

    for args in (("get", "value", "@frame"), ("get", "attr", "@frame", "value")):
        with pytest.raises(BrowserSessionError, match="has shown a password field"):
            await browser_control.require_page_access("thread", probe, args, resolve=resolve)
    # Other elements pass the frame read guard. The step ended on this visit, so the visit's own restriction
    # still holds every value read until the page changes.
    for ref in ("@page-field", "@link"):
        with pytest.raises(BrowserSessionError, match="filled in a password field"):
            await browser_control.require_page_access("thread", probe, ("get", "value", ref), resolve=resolve)


class GoingFrames:
    """A socket whose page holds two frames, "one" and "other". It says only what it is given to say."""

    def __init__(self, *said):
        self.said, self.sent = list(said), []

    async def send(self, message):
        self.sent.append(json.loads(message))

    async def recv(self):
        if not self.said:
            await asyncio.Event().wait()
        return json.dumps(self.said.pop(0))


def _attached(child):
    return {"method": "Target.attachedToTarget", "params": {"sessionId": child, "targetInfo": {"type": "iframe", "targetId": child}}}


def _detached(session):
    return {"method": "Target.detachedFromTarget", "params": {"sessionId": session}}


async def _going(client_type, *said):
    client = client_type("ws://page")
    client.socket = GoingFrames(_attached("one"), _attached("other"), {"id": 1, "result": {}}, *said)
    await client.call("Target.setAutoAttach")
    return client


@pytest.mark.asyncio
async def test_a_frame_that_goes_while_it_is_asked_fails_the_check():
    """Chrome sends no answer for it, only the event that it went."""
    client = await _going(browser_cdp.CdpClient, _detached("one"))
    frame = browser_cdp_frames.FrameSession(client, "one")
    with pytest.raises(BrowserSessionError, match=browser_cdp_frames.PAGE_CHECK_FAILED):
        await asyncio.wait_for(frame.call("Page.getFrameTree"), 1)


@pytest.mark.asyncio
async def test_a_batch_asked_of_a_frame_that_goes_fails_too():
    client = await _going(browser_cdp_batch.BatchingCdpClient, {"id": 2, "result": {}}, _detached("one"))
    frame = browser_cdp_frames.FrameSession(client, "one")
    with pytest.raises(BrowserSessionError, match=browser_cdp_frames.PAGE_CHECK_FAILED):
        await asyncio.wait_for(client.call_many(frame.session_id, "DOM.getBoxModel", [{"nodeId": 1}, {"nodeId": 2}]), 1)


@pytest.mark.asyncio
async def test_a_frame_that_went_during_another_question_fails_the_next_one():
    client = await _going(browser_cdp.CdpClient, _detached("one"), {"id": 2, "result": {}})
    await client.call("DOM.getDocument")
    frame = browser_cdp_frames.FrameSession(client, "one")
    with pytest.raises(BrowserSessionError, match=browser_cdp_frames.PAGE_CHECK_FAILED):
        await asyncio.wait_for(frame.call("Page.getFrameTree"), 1)


@pytest.mark.asyncio
async def test_another_frame_going_leaves_the_question_waiting_for_its_answer():
    client = await _going(browser_cdp.CdpClient, _detached("other"), {"id": 2, "result": {"here": True}})
    frame, _other = (browser_cdp_frames.FrameSession(client, name) for name in ("one", "other"))
    assert await frame.call("Page.getFrameTree") == {"here": True}


@pytest.mark.asyncio
async def test_a_session_no_frame_search_reads_still_waits_for_its_callers_own_limit():
    """A caller that asks a session directly tells an unanswered question from a refused one."""
    client = await _going(browser_cdp.CdpClient, _detached("one"))
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.05):
            await client.call_in("one", "Page.getFrameTree")


def _crashed(session):
    return {"method": "Inspector.targetCrashed", "params": {}, "sessionId": session}


@pytest.mark.asyncio
async def test_a_frame_that_stops_while_it_is_asked_fails_the_check():
    """Its process ended. Chrome keeps the frame attached, sends no answer for it, and says only that it stopped."""
    client = await _going(browser_cdp.CdpClient, {"id": 2, "result": {}}, _crashed("one"))
    frame = browser_cdp_frames.FrameSession(client, "one")
    await browser_cdp_frames.hear_crash(frame)
    with pytest.raises(BrowserSessionError, match=browser_cdp_frames.PAGE_CHECK_FAILED):
        await asyncio.wait_for(frame.call("Page.getFrameTree"), 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("answer_first", [False, True])
async def test_a_frame_that_had_stopped_before_the_check_fails_it(answer_first):
    """Chrome tells a new connection of an earlier stop only once it asks for the frame's Inspector events."""
    client = browser_cdp.CdpClient("ws://page")

    class StoppedFrame(GoingFrames):
        async def send(self, message):
            await super().send(message)
            sent = self.sent[-1]
            answer = {"id": sent["id"], "result": {}}
            if sent["method"] == "Target.setAutoAttach":
                self.said += [_attached("one"), answer]
            elif sent["method"] == "DOM.getFrameOwner":
                self.said.append({"id": sent["id"], "result": {"backendNodeId": 10}})
            elif sent["method"] == "Inspector.enable" and sent.get("sessionId") == "one":
                self.said += [answer, _crashed("one")] if answer_first else [_crashed("one"), answer]

    client.socket = StoppedFrame()
    with pytest.raises(BrowserSessionError, match=browser_cdp_frames.PAGE_CHECK_FAILED):
        await asyncio.wait_for(browser_cdp_frames.child_frames(client, client), 1)
