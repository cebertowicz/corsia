"""The bounded wait for the renderer's input acknowledgement: pane keys, pointer and wheel, and the fill's Enter."""
from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from host_access.browser_cdp import CdpClient

log = logging.getLogger(__name__)
INPUT_ACK_TIMEOUT = 5.0  # Renderer input ack bound: 76 Enter calls completed in <=0.05 s; 4 hit 5 s (run 46795077949).


async def input_call(cdp: CdpClient, method: str, **params: object) -> None:
    """Wait for an input acknowledgement without holding the pane indefinitely."""
    try:
        async with asyncio.timeout(INPUT_ACK_TIMEOUT):
            await cdp.call(method, **params)
    except TimeoutError:
        log.info("input acknowledgement timed out: %s %s", method, params["type"])
