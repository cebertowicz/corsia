"""LLM subsystem — routing, transport, provider modules, local-server lifecycle.

Public surface is intentionally narrow: `chat_completion` is the only thing
most callers need, and it lives at `llm.router`. Types (`LLMResponse`,
`ToolCallRequest`) and internal helpers (`_is_transient_error`) are reached
through their defining modules by the handful of callers that need them —
keeping them out of the package surface avoids pretending they're part of
the external API.

Callers import it from ``llm.router`` directly, so importing the package or
any other ``llm.*`` submodule does not load ``llm.router`` and litellm.

Sub-packages:
    llm.providers.*     — per-provider modules (anthropic, openai, llama, …)
    llm.local_backends  — LocalModelBackend registry for local servers
    llm.lifecycle       — start/stop/health of local server processes
    llm.reasoning_config — capability descriptor per (provider, model)
    llm.base            — shared transport (sanitize, stream, retry, parse)
    llm.router          — chat_completion dispatch + shared types
"""
