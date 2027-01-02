"""Load, off the event loop, the client code a first model call would otherwise import on it.

Starting the backend leaves each provider's client to be imported by the first call that uses it:
about 260 modules for a LiteLLM call, 310 for OpenAI and 930 for Anthropic. That call runs on the
event loop, so a disk that is slow to hand over one small file stops every other request until it does.
"""

from __future__ import annotations

import asyncio
import importlib
import threading

from loguru import logger

# httpx and anyio pick these when the first request goes out.
_HTTP = ("httpcore", "anyio._backends._asyncio", "encodings.idna")

#: The outermost import behind each late load, by the route ``llm.router`` sends the call on.
#: ``test_first_model_call_imports.py`` makes a real first call on each and fails if a name is
#: missing here or no longer exists, for example after a LiteLLM upgrade.
MODULES = {
    "openai": ("llm.providers.openai", "openai.resources.responses", *_HTTP),
    "anthropic": ("llm.providers.anthropic", "llm.hosted_catalog.cloud_models", *_HTTP),
    "litellm": (
        "llm.providers.omlx",
        "llm.reasoning_config",
        "llm.base",
        "llm.provider_overflow",
        "openai.resources.chat",
        "litellm.responses.mcp.chat_completions_handler",
        "litellm.llms.litellm_proxy.chat.transformation",
        "litellm.llms.vertex_ai.vertex_ai_partner_models.anthropic.transformation",
        "litellm.llms.openai.chat.gpt_audio_transformation",
        "litellm.llms.openai_like.dynamic_config",
        "litellm.litellm_core_utils.get_supported_openai_params",
        "litellm.litellm_core_utils.llm_request_utils",
        "litellm.litellm_core_utils.logging_worker",
        "litellm.types.litellm_core_utils.streaming_chunk_builder_utils",
        "litellm._service_logger",
        *_HTTP,
    ),
}

_loaded: set[str] = set()
# The routes enter the same packages at different points. Loading two at once can leave each thread
# holding an import lock the other needs, so one loads at a time. Only worker threads wait here.
_loading = threading.Lock()


def _load(route: str) -> None:
    with _loading:
        for name in MODULES[route]:
            try:
                importlib.import_module(name)
            except Exception as error:
                # The call imports what it needs by itself and reports its own failure, so whatever
                # goes wrong here, a moved module or a disk error, costs speed and not the call.
                logger.warning("could not load {} before the first model call: {!r}", name, error)


async def load_first_call_modules(route: str) -> None:
    """Import a route's modules on a worker thread, once per process; the Turn waits, the loop does not."""
    if route in _loaded:
        return
    await asyncio.to_thread(_load, route)
    _loaded.add(route)
