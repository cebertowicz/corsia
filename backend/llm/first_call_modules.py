"""Load, off the event loop, what LiteLLM would otherwise import during the first model call.

``import litellm`` leaves about 260 modules, its own and the OpenAI client's, to be imported by
the first completion. That completion runs on the event loop, so a disk that is slow to hand over
one small file stops every other request until it does.
"""

from __future__ import annotations

import asyncio
import importlib

from loguru import logger

#: The outermost import behind each late load. ``test_first_model_call_imports.py`` makes a real
#: first call and fails if one is missing here, for example after a LiteLLM upgrade.
_MODULES = (
    "openai.resources.chat",
    "litellm.responses.mcp.chat_completions_handler",
    "litellm.llms.litellm_proxy.chat.transformation",
    "litellm.llms.vertex_ai.vertex_ai_partner_models.anthropic.transformation",
    "litellm.llms.openai.chat.gpt_audio_transformation",
    "litellm.llms.openai_like.dynamic_config",
    "litellm.litellm_core_utils.get_supported_openai_params",
    "litellm.litellm_core_utils.llm_request_utils",
    "litellm.types.litellm_core_utils.streaming_chunk_builder_utils",
    "litellm._service_logger",
    "encodings.idna",
)

_loaded = False


def _load() -> None:
    for name in _MODULES:
        try:
            importlib.import_module(name)
        except ImportError as error:
            # The call imports what it needs by itself, so a renamed module costs speed, not the call.
            logger.warning("could not load {} before the first model call: {}", name, error)


async def load_first_call_modules() -> None:
    """Import them on a worker thread, once per process; the calling Turn waits, the loop does not."""
    global _loaded
    if _loaded:
        return
    await asyncio.to_thread(_load)
    _loaded = True
