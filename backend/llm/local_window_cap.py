"""Take back the 262,144-token window earlier versions saved in CORSIA's own oMLX.

Until this limit was removed, setup and Add model cut a recommended model's window to
262,144 tokens and saved that number in oMLX, where it outranks the model's own window
and longer prompts are refused. Nothing else would ever change it.

Delete this module, and its call in ``catalog_network_models``, once updating from a version
that still wrote the cap (v0.5.2 and earlier) is no longer supported.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace

from infra.db_async import run_in_db

log = logging.getLogger(__name__)

#: What earlier versions wrote in place of a larger recommended window.
EARLIER_CAP = 262_144


def _installed_at_cap(server_id: str) -> set[str]:
    """The models CORSIA installed on its own oMLX with the window cut to the earlier cap."""
    from llm import local_downloads
    from llm.local_model import set_up_model
    from llm.local_sources import corsia_omlx_server

    own = corsia_omlx_server()
    if own is None or own["id"] != server_id:
        return set()
    installed = [entry.model for entry in local_downloads.all() if entry.status == "available"]
    if (setup := set_up_model()) is not None:
        installed.append(setup)
    return {model.model for model in installed if model.context_window == EARLIER_CAP}


def _record_window(model_id: str, window: int) -> None:
    """Keep the model's own window in CORSIA's records, so a cap the person sets later is theirs and stays."""
    from llm import local_downloads
    from llm.local_model import record_set_up, set_up_model

    setup = set_up_model()
    if setup is not None and setup.model == model_id:
        record_set_up(replace(setup, context_window=window))
    download = local_downloads.get(model_id)
    if download is not None:
        local_downloads.write(replace(download, model=replace(download.model, context_window=window)))


async def lift_earlier_cap(server_id: str, models: list[dict]) -> bool:
    """Clear the earlier cap from each model it still limits; True when oMLX's windows changed.

    A model qualifies only when oMLX reports exactly the cap, the model itself holds more, and
    CORSIA's own record says CORSIA installed it with that number. oMLX then uses the model's
    own window, and still refuses a prompt that memory can't hold.
    """
    capped = {model["id"]: model["native_context_length"] for model in models
              if model.get("context_length") == EARLIER_CAP
              and isinstance(model.get("native_context_length"), int)
              and model["native_context_length"] > EARLIER_CAP}
    if not capped:
        return False
    from llm.providers.omlx_settings import update_model_settings

    installed = await run_in_db(_installed_at_cap, server_id)
    lifted = False
    for model_id in sorted(capped.keys() & installed):
        result = await update_model_settings({"server_id": server_id}, model_id, {"max_context_window": None})
        if not result["ok"]:
            log.warning("Couldn't clear the earlier window cap on %s; the next discovery tries again: %s",
                        model_id, result.get("message"))
            continue
        await asyncio.to_thread(_record_window, model_id, capped[model_id])
        log.info("Cleared the earlier %d-token window cap on %s", EARLIER_CAP, model_id)
        lifted = True
    return lifted
