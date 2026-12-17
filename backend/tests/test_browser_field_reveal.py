"""The host's field reveal: values it copies from the app stay equal to the app's, and a reveal that failed is told apart
from one that found its field moved."""
import logging
import re
from pathlib import Path

import pytest

from host_access import browser_field_reveal
from host_access.browser_session_state import BrowserSessionError

_FRONTEND = Path(__file__).resolve().parents[2] / 'frontend/src'


def _read(relative: str, pattern: str) -> int:
    match = re.search(pattern, (_FRONTEND / relative).read_text())
    assert match, f'{pattern} not found in {relative}'
    return int(match.group(1))


def test_keyboard_gap_matches_the_pane():
    assert browser_field_reveal.FIELD_GAP == _read('lib/browserPaneGeometry.ts', r'export const FIELD_GAP = (\d+);')


def test_smooth_reveal_lasts_the_drawer_duration():
    assert browser_field_reveal.REVEAL_MS['smooth'] == _read('app-tokens.css', r'--dur-drawer:\s*(\d+)ms;')


class _Cdp:
    """Answers the calls run_on makes; `call_function` is what Runtime.callFunctionOn does."""

    def __init__(self, call_function):
        self.call_function = call_function

    async def call(self, method, **_params):
        if method == 'DOM.resolveNode':
            return {'object': {'objectId': 'object-1'}}
        if method == 'Runtime.callFunctionOn':
            return self.call_function()
        return {}


async def _one_world(_cdp, _frame=None):
    return 1


def _refused():
    raise BrowserSessionError('refused')


def _threw():
    return {'exceptionDetails': {'lineNumber': 4, 'exception': {'className': 'TypeError', 'description': 'page words'}}}


@pytest.mark.asyncio
@pytest.mark.parametrize(('answer', 'logged'), [(_refused, 'the page refused the call'), (_threw, 'threw TypeError at line 4')])
async def test_a_failed_reveal_is_logged_apart_from_a_moved_field(monkeypatch, caplog, answer, logged):
    monkeypatch.setattr(browser_field_reveal.browser_dom_hit, 'isolated_context', _one_world)
    with caplog.at_level(logging.WARNING, logger=browser_field_reveal.__name__):
        assert await browser_field_reveal.run_on(_Cdp(answer), 'frame', {'nodeId': 7}, 'function () {}') is None
    assert logged in caplog.text and 'page words' not in caplog.text


@pytest.mark.asyncio
async def test_a_moved_field_is_not_logged(monkeypatch, caplog):
    monkeypatch.setattr(browser_field_reveal.browser_dom_hit, 'isolated_context', _one_world)
    with caplog.at_level(logging.WARNING, logger=browser_field_reveal.__name__):
        moved = await browser_field_reveal.run_on(_Cdp(lambda: {'result': {'value': None}}), 'frame', {'nodeId': 7}, 'function () {}')
    assert moved is None and caplog.text == ''
