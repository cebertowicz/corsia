"""Out-of-process frames in the password probe and read guard, over a fake CDP connection.

The real-Chrome case is tests/test_browser_frame_password_real.py; these cover the shapes it can't stage cheaply:
nested frames, a hidden frame element, an unreadable frame owner and a page with too many frames.
"""
import asyncio
import json

import pytest

from host_access import browser_cdp, browser_cdp_batch, browser_control, browser_cdp_frames, browser_steps, browser_step_lifecycle as lifecycle
from host_access.browser_cdp import PasswordProbe
from host_access.browser_pane_state import PageProbe
from host_access.browser_session_state import BrowserSessionError, CdpCallError
from tests.test_browser_password_guard import clean_password_guard  # noqa: F401 - autouse fixture

SHOWN, HIDDEN = [0, 0, 10, 0, 10, 10, 0, 10], [0] * 8
NODE_ID = 1000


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
    child frames [(session, frame element backendNodeId, element shown)]. Node ids restart in every document. As in Chrome,
    a node's nodeId is not its backendNodeId (here it is NODE_ID more), and stops naming it once the node leaves the page.
    ``no_box`` holds the (session, backendNodeId) that render no box, and ``gone`` those that left after they were found.
    ``reloaded`` holds those in a same-site frame that has loaded another document since: their nodeId can still be
    described, but not resolved.
    ``late`` holds those that left between the search and its results: their nodeId still answers, and Chrome names parent 0
    for the topmost node that left with them, the field itself or, here for a field in a shadow root, only its host.
    """

    def __init__(self, documents, *, no_box=(), gone=(), reloaded=(), late=(), late_host=()):
        self.documents, self.no_box = documents, {*no_box, *gone, *reloaded, *late, *late_host}
        self.gone, self.reloaded = set(gone), set(reloaded)
        self.late = [(session, node + NODE_ID) for session, node in late] + [(session, 1) for session, _ in late_host]
        self.session_id, self.parents, self.attached, self.found = None, {}, [], {}
        self.boxes_read = set()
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
            owner = next(owner for child, owner, _ in frames if params["frameId"] == f"target-{child}")
            return {"backendNodeId": owner, "nodeId": owner + NODE_ID if type(owner) is int else owner}
        if method == "DOM.getSearchResults":
            for session, node_id in self.late:
                if session == session_id:
                    (self.parents if session is None else self.session_parents(session))[node_id] = 0
            return {"nodeIds": [node + NODE_ID for node in doc.get("passwords", {})]}
        if method in {"DOM.describeNode", "DOM.resolveNode"}:
            node = params["nodeId"] - NODE_ID
            if params["nodeId"] == 0 or (session_id, node) in self.gone & self.boxes_read:
                raise CdpCallError(browser_cdp_frames.PAGE_CHECK_FAILED, "Could not find node with given id")
            if method == "DOM.resolveNode":
                if (session_id, node) in self.reloaded:
                    raise CdpCallError(browser_cdp_frames.PAGE_CHECK_FAILED, "Node with given id does not belong to the document")
                return {"object": {"type": "object", "subtype": "node"}}
            return {"node": {"nodeName": "INPUT", "nodeId": params["nodeId"], "backendNodeId": node,
                             "attributes": ["type", "password"]}}
        if method == "DOM.getBoxModel":
            self.boxes_read.add((session_id, params["backendNodeId"]))
            if (session_id, params["backendNodeId"]) in self.no_box:
                raise CdpCallError(browser_cdp_frames.PAGE_CHECK_FAILED, "Could not compute box model.")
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


async def _probe(monkeypatch, documents, known=None, **boxes):
    page = FramedPage(documents, **boxes)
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


IN_FRAME = {None: {"passwords": {5: True}, "frames": [("outer", 10, True)]}, "outer": {"passwords": {6: True}}}


@pytest.mark.asyncio
@pytest.mark.parametrize("left", [(None, 5), ("outer", 6), (None, 10)], ids=["field", "field in a frame", "frame element"])
async def test_a_node_that_leaves_the_page_during_the_check_fails_it(monkeypatch, left):
    """It has no box because it isn't in the page, which isn't the same as hidden."""
    with pytest.raises(BrowserSessionError, match="couldn't be checked"):
        await _probe(monkeypatch, IN_FRAME, gone=[left])


@pytest.mark.asyncio
@pytest.mark.parametrize("left", [(None, 5), ("outer", 6)], ids=["field", "field in a frame"])
async def test_a_field_whose_same_site_frame_loads_another_document_during_the_check_fails_it(monkeypatch, left):
    """The frame has no session of its own, and Chrome goes on describing the field of the document it showed before."""
    with pytest.raises(BrowserSessionError, match="couldn't be checked"):
        await _probe(monkeypatch, IN_FRAME, reloaded=[left])


@pytest.mark.asyncio
@pytest.mark.parametrize("left", [{"late": [(None, 5)]}, {"late": [("outer", 6)]}, {"late_host": [(None, 5)]}],
                         ids=["field", "field in a frame", "field with its shadow host"])
async def test_a_field_that_left_before_the_search_handed_it_back_fails_the_check(monkeypatch, left):
    """Chrome still answers for its nodeId, so the check goes by the parent 0 it names."""
    with pytest.raises(BrowserSessionError, match="couldn't be checked"):
        await _probe(monkeypatch, IN_FRAME, **left)


@pytest.mark.asyncio
@pytest.mark.parametrize("hidden, visible", [
    ((None, 5), {key((10, "outer"), 6)}), (("outer", 6), {5}), ((None, 10), {5}),
], ids=["field", "field in a frame", "frame element"])
async def test_a_node_still_in_the_page_that_renders_no_box_is_hidden(monkeypatch, hidden, visible):
    probe, _ = await _probe(monkeypatch, IN_FRAME, no_box=[hidden])
    assert probe.visible_nodes == frozenset(visible)
    assert probe.present_nodes == frozenset({5, key((10, "outer"), 6)})


@pytest.mark.asyncio
async def test_a_form_the_page_removes_after_sign_in_fails_at_most_the_check_it_leaves_in(monkeypatch):
    known = {"visit": frozenset({5})}
    with pytest.raises(BrowserSessionError, match="couldn't be checked"):
        await _probe(monkeypatch, {None: {"passwords": {5: True}}}, known, gone=[(None, 5)])
    # The next check's own search doesn't find it, so it is known only from before: gone means not visible.
    probe, _ = await _probe(monkeypatch, {None: {}}, known, gone=[(None, 5)])
    assert probe.visible_nodes == probe.present_nodes == frozenset()


@pytest.mark.asyncio
@pytest.mark.parametrize("node", [5, 10], ids=["field", "frame element"])
async def test_any_other_failed_box_read_of_a_node_this_check_found_fails_it(monkeypatch, node):
    class Refusing(FramedPage):
        async def call_in(self, session_id, method, **params):
            if method == "DOM.getBoxModel" and (session_id, params["backendNodeId"]) == (None, node):
                raise CdpCallError(browser_cdp_frames.PAGE_CHECK_FAILED, "Internal error")
            return await super().call_in(session_id, method, **params)

    monkeypatch.setattr(browser_cdp, "CdpClient", Refusing(IN_FRAME))
    with pytest.raises(BrowserSessionError, match="couldn't be checked"):
        await browser_cdp.page_password_probe("ws://page.test", {})


@pytest.mark.asyncio
async def test_a_held_step_outlives_a_check_its_field_left_in_and_ends_at_the_next(monkeypatch):
    settled = []

    async def settle_step(_thread_id, ended):
        settled.append(ended)

    monkeypatch.setattr(lifecycle, "_settle_step", settle_step)
    monkeypatch.setattr(browser_steps, "publish_password_page", lambda *_args: None)
    target = "ws://page.test"
    source = PageProbe(lambda known: browser_cdp.page_password_probe(target, known))
    step = browser_steps.PasswordStep("visit", "shop.example", target, node_id="password-step", page=source)
    lifecycle._steps["thread"] = step
    monkeypatch.setattr(browser_cdp, "CdpClient", FramedPage({None: {"passwords": {5: True}}}, gone=[(None, 5)]))
    with pytest.raises(BrowserSessionError, match="couldn't be checked"):
        await source.probe({})
    monkeypatch.setattr(browser_cdp, "CdpClient", FramedPage({None: {"passwords": {5: True}}}, gone=[(None, 5)]))
    await lifecycle._reprobe("thread", step)
    assert lifecycle._steps.get("thread") is step and settled == []
    monkeypatch.setattr(browser_cdp, "CdpClient", FramedPage({None: {}}))
    await lifecycle._reprobe("thread", step)
    assert "thread" not in lifecycle._steps and settled == [step]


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
