"""The touch pane learns which field holds the focus, and a newly focused field cut by the view is scrolled in once."""
import json

import pytest

from host_access import browser_text_fields
from host_access.browser_session_state import BrowserSessionError
from tests.browser_text_fields_fakes import BatchingFake

VIEW = {'cssVisualViewport': {'pageX': 0, 'pageY': 0, 'clientWidth': 400, 'clientHeight': 300}}


def page(monkeypatch, *, top=280.0, focus=(7,), scroll_fails=False):
    """A fake page of two text fields (6 above, 7 near the view's bottom edge); scrolling moves 7 to 250."""
    state = {'top': top, 'focus': list(focus), 'scrolls': [], 'fail': scroll_fails}

    class FakeCdp(BatchingFake):
        def __init__(self, _endpoint):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def call(self, method, **params):
            if method == 'DOM.getDocument':
                return {'root': {'nodeId': 1}}
            if method == 'DOM.performSearch':
                query = params['query']
                return {'searchId': query, 'resultCount': len(state['focus']) if query == ':focus' else int(query.startswith('input:not(:disabled):not([readonly]):not([type])')) * 2}
            if method == 'DOM.getSearchResults':
                return {'nodeIds': state['focus'] if params['searchId'] == ':focus' else [6, 7]}
            if method == 'DOM.discardSearchResults':
                return {}
            if method == 'Page.getLayoutMetrics':
                return VIEW
            if method == 'DOM.getBoxModel':
                top = 20 if params['nodeId'] == 6 else state['top']
                return {'model': {'border': [10, top, 110, top, 110, top + 44, 10, top + 44]}}
            if method == 'DOM.getNodeForLocation':
                node = 6 if params['y'] < 100 else 7
                return {'nodeId': node, 'backendNodeId': node + 100, 'frameId': 'frame'}
            if method == 'DOM.scrollIntoViewIfNeeded':
                if state['fail']:
                    raise BrowserSessionError('refused')
                state['scrolls'].append(params['nodeId'])
                state['top'] = 250.0
                return {}
            raise AssertionError(method)

    async def no_frames(*_args):
        return []

    monkeypatch.setattr(browser_text_fields, 'BatchingCdpClient', FakeCdp)
    monkeypatch.setattr(browser_text_fields.browser_cdp_frames, 'child_frames', no_frames)
    return state


@pytest.mark.asyncio
async def test_only_the_focused_box_carries_a_boolean_flag_and_no_identity(monkeypatch):
    page(monkeypatch)
    fields, focused = await browser_text_fields.probe_fields('test', 400, 300)
    assert fields == [
        {'x': 10, 'y': 20, 'width': 100, 'height': 44, 'kind': 'text'},
        {'x': 10, 'y': 280, 'width': 100, 'height': 20, 'kind': 'text', 'focused': True},
    ]
    assert focused == ('frame', 107)
    assert '107' not in json.dumps(fields) and 'frame' not in json.dumps(fields)


@pytest.mark.asyncio
async def test_a_new_focus_cut_by_the_view_is_scrolled_in_once_and_reported_whole(monkeypatch):
    state = page(monkeypatch)
    reveal = browser_text_fields.FocusReveal()
    fields, focused = await browser_text_fields.probe_fields('test', 400, 300, reveal)
    assert state['scrolls'] == [7]
    assert fields[1] == {'x': 10, 'y': 250, 'width': 100, 'height': 44, 'kind': 'text', 'focused': True}
    assert focused == ('frame', 107)
    # The person scrolls it back out: the same focus is not scrolled again.
    state['top'] = 280.0
    fields, _focused = await browser_text_fields.probe_fields('test', 400, 300, reveal)
    assert state['scrolls'] == [7] and fields[1]['height'] == 20


@pytest.mark.asyncio
async def test_a_focus_that_returns_after_a_blur_is_scrolled_in_again(monkeypatch):
    state = page(monkeypatch)
    reveal = browser_text_fields.FocusReveal()
    await browser_text_fields.probe_fields('test', 400, 300, reveal)
    state['focus'] = []
    await browser_text_fields.probe_fields('test', 400, 300, reveal)
    state['focus'], state['top'] = [7], 280.0
    await browser_text_fields.probe_fields('test', 400, 300, reveal)
    assert state['scrolls'] == [7, 7]


@pytest.mark.asyncio
async def test_a_focused_field_that_is_whole_in_view_is_not_scrolled(monkeypatch):
    state = page(monkeypatch, top=200.0)
    fields, _focused = await browser_text_fields.probe_fields('test', 400, 300, browser_text_fields.FocusReveal())
    assert state['scrolls'] == [] and fields[1]['height'] == 44


@pytest.mark.asyncio
async def test_a_refused_scroll_reports_the_cut_box_and_does_not_retry(monkeypatch):
    state = page(monkeypatch, scroll_fails=True)
    reveal = browser_text_fields.FocusReveal()
    fields, _focused = await browser_text_fields.probe_fields('test', 400, 300, reveal)
    assert fields[1]['height'] == 20 and reveal.scrolled is False
    state['fail'] = False
    await browser_text_fields.probe_fields('test', 400, 300, reveal)
    assert state['scrolls'] == []


@pytest.mark.asyncio
async def test_a_read_without_a_reveal_never_scrolls(monkeypatch):
    state = page(monkeypatch)
    await browser_text_fields.probe_fields('test', 400, 300)
    assert state['scrolls'] == []
