"""The touch pane learns which field holds the focus; a field the person's tap focused is shown whole, and a page's focus moves nothing."""
import asyncio
import json

import pytest

from host_access import browser_text_fields
from host_access.browser_field_reveal import REVEAL, REVEAL_SECONDS
from host_access.browser_session_state import BrowserSessionError
from tests.browser_text_fields_fakes import BatchingFake
from ws.browser_touch_fields import TouchFields

VIEW = {'cssVisualViewport': {'pageX': 0, 'pageY': 0, 'clientWidth': 400, 'clientHeight': 300}}
_QUERIES = {
    'text': 'input:not(:disabled):not([readonly]):not([type])',
    'textarea': 'textarea:not(:disabled):not([readonly])',
    'password': 'input:not(:disabled):not([readonly])[type=password i]',
}


def page(monkeypatch, *, top=280.0, height=44.0, focus=(7,), scroll_fails=False, kind='text', caret=None, parent_box=None, eased=True, short=0.0):
    """A fake page of two fields of `kind` (6 near the top, 7 at `top`) in a 300 px view; a scroll puts the span asked for at
    the view's bottom, or `short` px below it when the page's scrollers can't go that far.

    With `eased`, the reveal script runs and is recorded as (7, its arguments); without it the script answers nothing and
    Chrome's own reveal is recorded as (node, rect). With `parent_box` (x, y), field 7 sits in parent node 5, whose border box
    starts there.
    """
    state = {'top': top, 'focus': list(focus), 'scrolls': [], 'fail': scroll_fails, 'calls': [], 'caret': caret, 'eased': eased}

    class FakeCdp(BatchingFake):
        parents = {7: 5} if parent_box else {}

        def __init__(self, _endpoint):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def call(self, method, **params):
            state['calls'].append(method)
            if method == 'DOM.getDocument':
                return {'root': {'nodeId': 1}}
            if method == 'DOM.performSearch':
                query = params['query']
                count = len(state['focus']) if query == ':focus' else 2 * query.startswith(_QUERIES[kind])
                return {'searchId': query, 'resultCount': count}
            if method == 'DOM.getSearchResults':
                return {'nodeIds': state['focus'] if params['searchId'] == ':focus' else [6, 7]}
            if method in {'DOM.discardSearchResults', 'Inspector.enable'}:
                return {}
            if method == 'Page.getLayoutMetrics':
                return VIEW
            if method == 'DOM.getBoxModel' and params['nodeId'] == 5:
                x, y = parent_box
                return {'model': {'border': [x, y, 400, y, 400, 900, x, 900]}} if parent_box != (None, None) else {}
            if method == 'DOM.getBoxModel':
                top, tall = (20, 44) if params['nodeId'] == 6 else (state['top'], height)
                return {'model': {'border': [10, top, 110, top, 110, top + tall, 10, top + tall]}}
            if method == 'DOM.getNodeForLocation':
                node = 6 if params['y'] < 70 else 7
                return {'nodeId': node, 'backendNodeId': node + 100, 'frameId': 'frame'}
            if method == 'DOM.scrollIntoViewIfNeeded':
                if state['fail']:
                    raise BrowserSessionError('refused')
                state['scrolls'].append((params['nodeId'], params.get('rect')))
                state['top'] = 300 - params['rect']['height']
                return {}
            if method == 'Page.createIsolatedWorld':
                assert params['frameId'] == 'frame' and params['grantUniveralAccess'] is False
                return {'executionContextId': 42}
            if method == 'DOM.resolveNode':
                assert params == {'nodeId': 7, 'executionContextId': 42}
                return {'object': {'objectId': 'field-7'}}
            if method == 'Runtime.callFunctionOn':
                assert params['objectId'] == 'field-7' and params['returnByValue'] is True and params['awaitPromise'] is True
                if params['functionDeclaration'] != REVEAL:
                    return {'result': {'value': state['caret']}}
                if not state['eased']:
                    return {'result': {'value': None}}
                args = [arg['value'] for arg in params['arguments']]
                state['scrolls'].append((7, args))
                moved = max(0.0, state['top'] + args[1] - args[3] - short)
                state['top'] -= moved
                return {'result': {'value': [moved, short]}}
            raise AssertionError(method)

    async def no_frames(*_args):
        return []

    monkeypatch.setattr(browser_text_fields, 'BatchingCdpClient', FakeCdp)
    monkeypatch.setattr(browser_text_fields.browser_cdp_frames, 'child_frames', no_frames)
    return state


@pytest.mark.asyncio
async def test_boxes_carry_boolean_flags_and_no_identity(monkeypatch):
    page(monkeypatch)
    fields, focused = await browser_text_fields.probe_fields('test', 400, 300)
    # Only the focused box says so, and a box the view cuts says a tap will reveal it.
    assert fields == [
        {'x': 10, 'y': 20, 'width': 100, 'height': 44, 'kind': 'text'},
        {'x': 10, 'y': 280, 'width': 100, 'height': 20, 'kind': 'text', 'cut': True, 'focused': True},
    ]
    assert focused == ('frame', 107)
    assert '107' not in json.dumps(fields) and 'frame' not in json.dumps(fields)


@pytest.mark.asyncio
@pytest.mark.parametrize(('mode', 'ms'), [('smooth', 320), ('instant', 0)])
async def test_a_tap_eases_a_cut_focused_field_whole_with_the_keyboard_gap_below_it(monkeypatch, mode, ms):
    state = page(monkeypatch)
    fields, focused = await browser_text_fields.probe_fields('test', 400, 300, reveal=mode)
    # From the field's border top: its height and the gap; the view's top and bottom; where the read saw it; how long.
    assert state['scrolls'] == [(7, [0, 52, 0, 300, 280, ms, 1.5, 250])]
    assert 'DOM.scrollIntoViewIfNeeded' not in state['calls']
    # The reveal's own report drops `cut`: the pane already waited for it.
    assert fields[1] == {'x': 10, 'y': 248, 'width': 100, 'height': 44, 'kind': 'text', 'focused': True}
    assert focused == ('frame', 107)
    # An eased reveal reports where the field ends as the ease starts, with no second read; an instant one reads again.
    assert state['calls'].count('DOM.getDocument') == (1 if mode == 'smooth' else 2)


@pytest.mark.asyncio
async def test_an_eased_field_the_page_cant_scroll_far_enough_is_reported_cut_where_it_ends(monkeypatch):
    page(monkeypatch, short=20.0)
    fields, _focused = await browser_text_fields.probe_fields('test', 400, 300, reveal='smooth')
    # It moves up 12 px, not 32: it ends at 268, and the view cuts it at 300.
    assert fields[1] == {'x': 10, 'y': 268, 'width': 100, 'height': 32, 'kind': 'text', 'focused': True}


@pytest.mark.asyncio
async def test_a_page_the_eased_reveal_cant_run_in_falls_back_to_chromes_own(monkeypatch):
    state = page(monkeypatch, eased=False)
    fields, _focused = await browser_text_fields.probe_fields('test', 400, 300, reveal='smooth')
    assert state['scrolls'] == [(7, {'x': 0, 'y': 0, 'width': 100, 'height': 52})]
    assert fields[1]['y'] == 248 and fields[1]['height'] == 44


@pytest.mark.asyncio
async def test_every_tap_shows_the_field_again_after_the_person_scrolled_it_back_out(monkeypatch):
    state = page(monkeypatch)
    await browser_text_fields.probe_fields('test', 400, 300, reveal='smooth')
    state['top'] = 280.0
    fields, _focused = await browser_text_fields.probe_fields('test', 400, 300, reveal='smooth')
    assert [node for node, _rect in state['scrolls']] == [7, 7] and fields[1]['y'] == 248 and fields[1]['height'] == 44


@pytest.mark.asyncio
async def test_a_focus_with_no_tap_never_scrolls_the_page(monkeypatch):
    state = page(monkeypatch)
    fields, focused = await browser_text_fields.probe_fields('test', 400, 300)
    assert state['scrolls'] == [] and 'DOM.scrollIntoViewIfNeeded' not in state['calls']
    assert fields[1]['height'] == 20 and focused == ('frame', 107)


@pytest.mark.asyncio
async def test_a_whole_field_too_close_to_the_bottom_for_the_gap_is_moved_up_and_one_with_room_is_not(monkeypatch):
    state = page(monkeypatch, top=250.0)
    await browser_text_fields.probe_fields('test', 400, 300, reveal='smooth')
    assert state['scrolls'] == [(7, [0, 52, 0, 300, 250, 320, 1.5, 250])]
    state = page(monkeypatch, top=248.0)
    fields, _focused = await browser_text_fields.probe_fields('test', 400, 300, reveal='smooth')
    assert state['scrolls'] == [] and fields[1]['y'] == 248


@pytest.mark.asyncio
async def test_a_field_taller_than_the_view_is_not_scrolled_so_the_tapped_part_stays(monkeypatch):
    state = page(monkeypatch, top=100.0, height=400.0, kind='textarea', caret=[180, 200])
    fields, _focused = await browser_text_fields.probe_fields('test', 400, 300, reveal='smooth')
    assert state['scrolls'] == [] and fields[1]['caret'] == {'top': 180.0, 'bottom': 200.0}


@pytest.mark.asyncio
async def test_a_tap_on_a_cut_note_eases_it_with_its_gap_and_its_lines_left_alone(monkeypatch):
    state = page(monkeypatch, top=200.0, height=150.0, kind='textarea', parent_box=(0, 10))
    fields, _focused = await browser_text_fields.probe_fields('test', 400, 300, reveal='smooth')
    # The script starts from the note's parent, so the note's own lines never move.
    assert state['scrolls'] == [(7, [0, 158, 0, 300, 200, 320, 1.5, 250])]
    assert fields[1]['y'] == 142 and fields[1]['height'] == 150


@pytest.mark.asyncio
async def test_chromes_own_reveal_of_a_cut_note_asks_its_parent_for_the_gap_since_it_clips_a_textareas_own_rect(monkeypatch):
    state = page(monkeypatch, top=200.0, height=150.0, kind='textarea', parent_box=(0, 10), eased=False)
    fields, _focused = await browser_text_fields.probe_fields('test', 400, 300, reveal='smooth')
    # The same rect, the note's border box and the gap below it, measured from the parent's border box.
    assert state['scrolls'] == [(5, {'x': 10, 'y': 190, 'width': 100, 'height': 158})]
    assert fields[1]['y'] == 142 and fields[1]['height'] == 150


@pytest.mark.asyncio
@pytest.mark.parametrize(('kind', 'parent_box'), [('text', (0, 10)), ('textarea', (None, None))])
async def test_chromes_own_reveal_of_a_single_line_field_or_a_note_whose_parent_has_no_box_scrolls_itself(monkeypatch, kind, parent_box):
    state = page(monkeypatch, kind=kind, parent_box=parent_box, eased=False)
    await browser_text_fields.probe_fields('test', 400, 300, reveal='smooth')
    assert state['scrolls'] == [(7, {'x': 0, 'y': 0, 'width': 100, 'height': 52})]


@pytest.mark.asyncio
async def test_a_refused_scroll_reports_the_cut_box(monkeypatch):
    state = page(monkeypatch, scroll_fails=True, eased=False)
    fields, _focused = await browser_text_fields.probe_fields('test', 400, 300, reveal='smooth')
    assert fields[1]['height'] == 20 and state['calls'].count('DOM.getDocument') == 1


@pytest.mark.asyncio
async def test_a_focused_multi_line_field_reports_its_caret_line_from_our_own_world(monkeypatch):
    state = page(monkeypatch, top=100.0, height=180.0, kind='textarea', caret=[230.5, 250.5])
    fields, _focused = await browser_text_fields.probe_fields('test', 400, 300)
    assert fields[1] == {'x': 10, 'y': 100, 'width': 100, 'height': 180, 'kind': 'textarea', 'focused': True,
                         'caret': {'top': 230.5, 'bottom': 250.5}}
    # Only the unfocused one is skipped: the line comes from the focused field alone.
    assert state['calls'].count('Runtime.callFunctionOn') == 1
    assert 'caret' not in fields[0]


@pytest.mark.asyncio
@pytest.mark.parametrize('caret', [None, [250, 240], ['230', 250], [230, 250, 3], [float('nan'), 250], [400, 420]])
async def test_an_unusable_or_out_of_view_caret_line_is_left_out(monkeypatch, caret):
    page(monkeypatch, top=100.0, height=180.0, kind='textarea', caret=caret)
    fields, _focused = await browser_text_fields.probe_fields('test', 400, 300)
    assert 'caret' not in fields[1] and fields[1]['focused'] is True


@pytest.mark.asyncio
async def test_a_password_or_single_line_field_never_reports_caret_geometry(monkeypatch):
    for kind in ('password', 'text'):
        state = page(monkeypatch, top=100.0, kind=kind, caret=[110, 130])
        fields, _focused = await browser_text_fields.probe_fields('test', 400, 300)
        assert fields[1]['kind'] == kind and fields[1]['focused'] is True and 'caret' not in fields[1]
        assert not {'Page.createIsolatedWorld', 'DOM.resolveNode', 'Runtime.callFunctionOn'} & set(state['calls'])


async def _watch(events):
    """A touch watcher whose reads record their `reveal`: the pane's appearance, then each of `events` after the read before it."""
    seen: list[str | None] = []

    async def read(_width, _height, reveal):
        seen.append(reveal)
        return [], None

    watcher = TouchFields('thread-1', read, lambda _message: None)
    task = asyncio.create_task(watcher.run())
    try:
        watcher.appearance({'width': 200, 'height': 100, 'touch': True})
        async with asyncio.timeout(10):
            for index, step in enumerate(events):
                while len(seen) <= index:
                    await asyncio.sleep(0.01)
                step(watcher)
            while len(seen) <= len(events):
                await asyncio.sleep(0.01)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    return seen


@pytest.mark.asyncio
async def test_only_the_read_after_the_persons_tap_reveals_and_every_tap_does():
    press = lambda watcher: watcher.pointer_event('mousePressed')  # noqa: E731
    frame = lambda watcher: watcher.frame('{}')  # noqa: E731
    # The first read is the pane's own appearance; then a tap, a repaint, and a second tap on the same field.
    assert await _watch([press, frame, press]) == [None, 'smooth', None, 'smooth']


@pytest.mark.asyncio
async def test_a_viewer_who_asked_for_reduced_motion_gets_an_instant_reveal():
    press = lambda watcher: watcher.pointer_event('mousePressed', True)  # noqa: E731
    assert await _watch([press]) == [None, 'instant']


@pytest.mark.asyncio
@pytest.mark.parametrize('reduced', [False, True])
async def test_the_taps_release_is_read_at_once_and_the_settled_read_after_it_still_reveals(reduced):
    seen: list[tuple[str | None, float]] = []
    reports: list[dict] = []

    async def read(_width, _height, reveal):
        seen.append((reveal, asyncio.get_running_loop().time()))
        return [{'x': 1, 'y': 2, 'width': 3, 'height': 4, 'kind': 'text'}], None

    watcher = TouchFields('thread-1', read, reports.append)
    task = asyncio.create_task(watcher.run())
    try:
        watcher.appearance({'width': 200, 'height': 100, 'touch': True})
        async with asyncio.timeout(10):
            while not seen:
                await asyncio.sleep(0.01)
            watcher.pointer_event('mousePressed', reduced)
            watcher.pointer_event('mouseReleased')
            released = asyncio.get_running_loop().time()
            while len(seen) < 3:
                await asyncio.sleep(0.01)
            watcher.frame('{}')
            while len(seen) < 4:
                await asyncio.sleep(0.01)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    mode = 'instant' if reduced else 'smooth'
    assert [reveal for reveal, _at in seen] == [None, mode, mode, None]
    # Read at once, not after the 250 ms quiet window; the settled read waits for it, and for a smooth reveal's ease to end,
    # which the read at once only starts.
    assert seen[1][1] - released < 0.1 and seen[2][1] - seen[1][1] >= 0.25
    assert (seen[2][1] - seen[1][1] >= REVEAL_SECONDS) is not reduced
    # The same boxes each time, yet every read the reveal was armed for is reported, so the pane knows its moves are in.
    assert [report['type'] for report in reports] == ['text_fields'] * 3


@pytest.mark.asyncio
async def test_a_release_with_no_tap_before_it_reads_nothing_at_once():
    def release_then_frame(watcher):
        watcher.pointer_event('mouseReleased')
        watcher.frame('{}')

    assert await _watch([release_then_frame]) == [None, None]


@pytest.mark.asyncio
async def test_a_drag_after_the_tap_cancels_its_reveal():
    def tap_then_drag(watcher):
        watcher.pointer_event('mousePressed')
        watcher.pointer_event('mouseWheel')

    assert await _watch([tap_then_drag]) == [None, None]


@pytest.mark.asyncio
async def test_a_tap_during_a_read_reveals_on_the_next_read():
    seen: list[str | None] = []
    reading = asyncio.Event()
    release = asyncio.Event()

    async def read(_width, _height, reveal):
        seen.append(reveal)
        if len(seen) == 1:
            reading.set()
            await release.wait()
        return [], None

    watcher = TouchFields('thread-1', read, lambda _message: None)
    task = asyncio.create_task(watcher.run())
    try:
        watcher.appearance({'width': 200, 'height': 100, 'touch': True})
        await reading.wait()
        watcher.pointer_event('mousePressed')
        release.set()
        async with asyncio.timeout(5):
            while len(seen) < 2:
                await asyncio.sleep(0.01)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert seen == [None, 'smooth']
