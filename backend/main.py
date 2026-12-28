"""CORSIA Backend — FastAPI server with WebSocket agent interface."""

from __future__ import annotations

import logging
import os

from infra.log_format import enable_crash_stack_dumps

# A fatal signal in native code otherwise ends the process with no Python stack in the log.
enable_crash_stack_dumps()

# An operator's LITELLM_LOCAL_MODEL_COST_MAP=true keeps the cost map offline. Otherwise
# LiteLLM's import-time fetch is turned off and the lifespan refreshes it after startup.
# CORSIA's own value lasts only for the import, so a process this backend starts (its
# in-app restart included) inherits the operator's setting, never CORSIA's.
_OPERATOR_COST_MAP = os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP")
_COST_MAP_OFFLINE = (_OPERATOR_COST_MAP or "").lower() == "true"
os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "true"
# The OpenAI client reads DEFER_PYDANTIC_BUILD once, during this import. Left at its default
# its response classes and LiteLLM's, which inherit from them, are built on first use instead,
# and that is not safe from several threads making their first call together. Building them in
# this import removes that. As above, CORSIA's own value lasts only for the import. The
# Anthropic client reads the same variable when it is imported later, so its classes still
# build on first use, all on the event loop's one thread.
_OPERATOR_DEFER_PYDANTIC_BUILD = os.environ.get("DEFER_PYDANTIC_BUILD")
os.environ["DEFER_PYDANTIC_BUILD"] = "false"
import litellm  # noqa: E402,F401  (reads these settings once, here)

if _OPERATOR_COST_MAP is None:
    del os.environ["LITELLM_LOCAL_MODEL_COST_MAP"]
else:
    os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = _OPERATOR_COST_MAP
if _OPERATOR_DEFER_PYDANTIC_BUILD is None:
    del os.environ["DEFER_PYDANTIC_BUILD"]
else:
    os.environ["DEFER_PYDANTIC_BUILD"] = _OPERATOR_DEFER_PYDANTIC_BUILD

from fastapi import Depends, FastAPI, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse as _ErrorJSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app_lifecycle import lifespan

from infra import config  # noqa: F401
from infra.access_log import install_access_log_redaction
from infra.log_format import configure_uvicorn_logging, uvicorn_log_config
from infra.log_locals import drop_traceback_locals
from infra.service_log_rotation import startup as service_log_startup_rotation
from infra.service_log_writer import around as log_writer_around
from infra.json_gzip import JsonGZipMiddleware
from infra.config import FRONTEND_DIR
from infra.failure_reference import ReferencedHTTPException
from infra.product_events import emit_product_event
from infra.request_timing import RequestTimingMiddleware
from ws import websocket_endpoint
from ws.browser_stream import browser_stream_endpoint
from api.usage_rollup import refresh_on_request as refresh_usage_rollup
from api import (
    auth_router,
    setup_router,
    threads_router,
    thread_mutations_router,
    thread_messages_router,
    thread_runtime_router,
    models_router,
    agents_router,
    system_router,
    uploads_router,
    turns_router,
    drain_router,
    costs_router,
    measurement_router,
    measurement_where_to_look_router,
    mcp_router,
    projects_router,
    project_repos_router,
    fs_browse_router,
    provider_sources_router,
    provider_local_models_router,
    providers_router,
    provider_policy_router,
    vendor_accounts_router,
    discovered_models_router,
    network_servers_router,
    version_router,
    devices_router,
    relay_router,
    webhooks_router,
    files_router,
    files_revision_router,
    doc_comments_router,
    doc_comment_thread_views_router,
    chat_comment_views_router,
    cc_attach_router,
    conductor_router,
    corsia_agent_router,
    context_bootloader_router,
    delegation_router,
    delegation_docs_router,
    delegation_model_router,
    skills_router,
    host_access_router,
    audit_reads_router,
    browser_router,
    plans_router,
    plans_folded_router,
)
from api.attention import router as attention_router
from api.activity_places import router as activity_places_router
from api.held_replies import router as held_replies_router
from api.email_drafts import router as email_drafts_router
from api.system_perf import router as system_perf_router
from api.registry import router as registry_router
from api.registry_pane import router as registry_pane_router
from api.registry_ownership import router as registry_ownership_router
from api.doc_reviews import router as doc_reviews_router
from api.cli_install import router as cli_install_router
from api.google import router as google_router
from api.microsoft import router as microsoft_router
from api.messages import router as messages_router
from api.keys import router as keys_router
from api.saved_logins import router as saved_logins_router
from api.credential_scope import router as credential_scope_router


logger = logging.getLogger(__name__)

LOG_CONFIG = uvicorn_log_config()
configure_uvicorn_logging()
install_access_log_redaction()
drop_traceback_locals()
# Bound the installed service's service.log before the server begins serving: rotate once if an
# existing log is already over the cap. A no-op unless fd 1 or 2 is the service log file itself.
service_log_startup_rotation(config.LOGS_DIR / "service.log")
app = FastAPI(title="CORSIA UI", lifespan=log_writer_around(lifespan))
app.state.litellm_cost_map_offline = _COST_MAP_OFFLINE

app.add_middleware(
    CORSMiddleware,
    allow_origins=[],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(JsonGZipMiddleware)
app.add_middleware(RequestTimingMiddleware)


def _emit_error_reference(
    request: Request,
    exc: Exception,
    *,
    status: int,
    error_message: str,
    reference: str | None = None,
) -> str:
    """Log and instrument an API failure under one opaque reference."""
    from infra.failure_reference import new_error_reference
    from infra.internal_principal import current_internal_user

    if reference is None:
        reference = new_error_reference()
    logger.error(
        "API error reference=%s method=%s path=%s status=%s detail=%s",
        reference,
        request.method,
        request.url.path,
        status,
        error_message,
        exc_info=(type(exc), exc, exc.__traceback__),
    )
    emit_product_event(
        "error", "api",
        properties={
            "error_type": type(exc).__name__,
            "error_message": "In-process conductor request failed" if current_internal_user() else error_message,
            "path": str(request.url.path),
            "method": request.method,
            "status": status,
            "reference": reference,
        },
    )
    return reference


@app.exception_handler(StarletteHTTPException)
async def _emit_http_error_api(request: Request, exc: StarletteHTTPException):
    """Attach a reference to server-side HTTP errors, and to any error minted with one."""
    if exc.status_code < 500 and not isinstance(exc, ReferencedHTTPException):
        return await http_exception_handler(request, exc)

    reference = _emit_error_reference(
        request,
        exc,
        status=exc.status_code,
        error_message=str(exc.detail)[:200],
        reference=exc.reference if isinstance(exc, ReferencedHTTPException) else None,
    )
    return _ErrorJSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail, "reference": reference},
        headers=exc.headers,
    )


@app.exception_handler(Exception)
async def _emit_error_api(request: Request, exc: Exception):
    """Emit uncaught HTTP route failures as error.api and return generic 500."""
    reference = _emit_error_reference(
        request,
        exc,
        status=500,
        error_message=str(exc)[:200],
    )
    return _ErrorJSONResponse(
        status_code=500,
        content={"detail": "Something went wrong in CORSIA. Try again.", "reference": reference},
    )


app.include_router(system_router)
app.include_router(system_perf_router)
app.include_router(keys_router)
app.include_router(saved_logins_router)
app.include_router(credential_scope_router)
app.include_router(google_router)
app.include_router(microsoft_router)
app.include_router(messages_router)
app.include_router(uploads_router)
app.include_router(turns_router)
app.include_router(drain_router)
app.include_router(threads_router)
app.include_router(thread_mutations_router)
app.include_router(thread_messages_router)
app.include_router(thread_runtime_router)
app.include_router(models_router)
app.include_router(agents_router)
app.include_router(costs_router)
app.include_router(measurement_router, dependencies=[Depends(refresh_usage_rollup)])
app.include_router(measurement_where_to_look_router, dependencies=[Depends(refresh_usage_rollup)])
app.include_router(mcp_router)
app.include_router(projects_router)
app.include_router(project_repos_router)
app.include_router(fs_browse_router)
app.include_router(files_router)
app.include_router(files_revision_router)
app.include_router(doc_comments_router)
app.include_router(doc_comment_thread_views_router)
app.include_router(chat_comment_views_router)
app.include_router(doc_reviews_router)
app.include_router(providers_router)
app.include_router(vendor_accounts_router)
app.include_router(provider_policy_router)
app.include_router(provider_sources_router)
app.include_router(provider_local_models_router)
app.include_router(cli_install_router)
app.include_router(discovered_models_router)
app.include_router(network_servers_router)
app.include_router(version_router)
app.include_router(devices_router)
app.include_router(relay_router)
app.include_router(registry_router)
app.include_router(registry_pane_router)
app.include_router(registry_ownership_router)
app.include_router(attention_router)
app.include_router(activity_places_router)
app.include_router(held_replies_router)
app.include_router(email_drafts_router)
app.include_router(cc_attach_router)
app.include_router(conductor_router)
app.include_router(corsia_agent_router)
app.include_router(context_bootloader_router)
app.include_router(delegation_router)
app.include_router(delegation_docs_router)
app.include_router(delegation_model_router)
app.include_router(skills_router)
app.include_router(host_access_router)
app.include_router(audit_reads_router)
app.include_router(browser_router)
app.include_router(plans_router)
app.include_router(plans_folded_router)
app.include_router(auth_router)
app.include_router(setup_router)

app.include_router(webhooks_router)

# The evaluation route is for a disposable backend, which is started with this setting.
if os.environ.get("CORSIA_TEST_MODE") == "1":
    from eval.endpoint import router as eval_router
    app.include_router(eval_router)

app.add_api_websocket_route("/ws", websocket_endpoint)
app.add_api_websocket_route("/api/browser/{thread_id}/stream", browser_stream_endpoint)


# Build-presence is checked per-request so a build finishing mid-run works
# without a restart; if dist/ is absent we fall back to a JSON health blurb.
from starlette.responses import HTMLResponse, JSONResponse, Response


@app.get("/{path:path}")
async def serve_frontend(path: str):
    """Serve built frontend assets, falling back to index.html for routes."""
    if path.startswith("api/") or path == "api":
        return JSONResponse({"error": "Not found"}, status_code=404)
    # Webhook paths are POST receivers, never pages; they must not fall
    # through to the app page (the built index.html) on a GET.
    if path.startswith("webhooks/") or path == "webhooks":
        return JSONResponse({"error": "Not found"}, status_code=404)
    if not FRONTEND_DIR.exists():
        return JSONResponse(
            {"status": "CORSIA UI backend running",
             "frontend": "not built yet — export CORSIA_BACKEND_URL, then use vite dev"},
        )
    # Only files inside the build are served; any other path gets the app page.
    root = FRONTEND_DIR.resolve()
    try:
        file_path = (root / path).resolve()
        servable = file_path.is_relative_to(root) and file_path.is_file()
    except ValueError:  # an embedded NUL byte; real I/O faults still raise
        servable = False
    if servable:
        import mimetypes
        content_type = mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
        content = file_path.read_bytes()
        headers = {}
        if "/_app/immutable/" in f"/{path}":
            headers["Cache-Control"] = "public, max-age=31536000, immutable"
        elif path in ("sw.js", "manifest.json"):
            headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
            if path == "sw.js":
                # Clear only HTTP/Cache-API entries; cookies/storage must survive SW updates.
                headers["Clear-Site-Data"] = '"cache"'
        return Response(content=content, media_type=content_type, headers=headers)
    index = FRONTEND_DIR / "index.html"
    if index.exists():
        return HTMLResponse(
            content=index.read_text(),
            headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
        )
    return HTMLResponse("Not found", status_code=404)


if __name__ == "__main__":
    import uvicorn

    from infra.bind_host import BindHostError, resolve_bind_host
    from infra.config import BOOTSTRAP_CONFIG_PATH
    from infra.default_port import DEFAULT_BACKEND_PORT

    try:
        host = resolve_bind_host(BOOTSTRAP_CONFIG_PATH)
    except BindHostError as error:
        raise SystemExit(f"CORSIA will not start: {error}") from error
    uvicorn.run(app, host=host, port=DEFAULT_BACKEND_PORT, log_config=LOG_CONFIG)
