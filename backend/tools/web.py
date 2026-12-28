"""Web tools: web_search and web_fetch."""

import asyncio
import html
import json
import re
from functools import partial
from typing import Any
from urllib.parse import urlparse

import httpx

from host_access import browser_ports
from infra.tool_result_errors import ToolResultText
from tools.base import Tool
from tools.html_parse_lock import HTML_PARSE_LOCK as _HTML_PARSE_LOCK
from tools.web_keyless_search import keyless_search
from tools.web_search_outcome import WORKS, outcome_line, run_search

# Shared constants
USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_7_2) AppleWebKit/537.36"
MAX_REDIRECTS = 5

# Serialize in-process lxml use and teardown for web fetch; ddgs runs only in a child process.


def _strip_tags(text: str) -> str:
    """Remove HTML tags and decode entities."""
    text = re.sub(r'<script[\s\S]*?</script>', '', text, flags=re.I)
    text = re.sub(r'<style[\s\S]*?</style>', '', text, flags=re.I)
    text = re.sub(r'<[^>]+>', '', text)
    return html.unescape(text).strip()


def _normalize(text: str) -> str:
    """Normalize whitespace."""
    text = re.sub(r'[ \t]+', ' ', text)
    return re.sub(r'\n{3,}', '\n\n', text).strip()


def _validate_url(url: str) -> tuple[bool, str]:
    """Validate URL: must be http(s) with valid domain."""
    try:
        p = urlparse(url)
        if p.scheme not in ('http', 'https'):
            return False, f"Only http/https allowed, got '{p.scheme or 'none'}'"
        if not p.netloc:
            return False, "Missing domain"
        return True, ""
    except Exception as e:
        return False, str(e)


async def _refuse_reserved_port(asked: str, request: httpx.Request) -> None:
    """Refuse the ports kept for the shared browser, from the one list ``browser_ports`` holds.

    httpx calls this before each request it sends, redirects included. It goes by port on every host, so no
    name lookup decides it, and by the 16 bits a socket uses, so a larger number can't stand for a reserved one.
    ``asked`` is the address the agent gave: after a redirect, the refusal says that it led to the refused one.
    """
    port = request.url.port
    if port is None or port % 65536 not in browser_ports.RESERVED_PORTS:
        return
    first, refused = httpx.URL(asked), request.url.netloc.decode("ascii")
    rule = f"CORSIA keeps port {port} for controlling its shared browser, so agents may not open it."
    # An asked address on this port is refused on the first request, so another port here means a redirect.
    if first.port == port:
        raise ValueError(f"{refused} was not fetched. {rule} Don't try it with another tool.")
    raise ValueError(f"{first.copy_with(userinfo=b'')} redirects to {refused}, which was not fetched. {rule} "
                     "Don't try this address with another tool.")


class WebSearchTool(Tool):
    """Search the web using Brave or the keyless DDGS library.

    The Brave key is resolved on every call (Settings › Credentials only), so a newly saved key works with no restart.
    It goes only into this request's header; no text this tool returns
    carries it or either provider's error text.
    """

    name = "web_search"
    # Its failure lines are what agents' instructions key their next step on;
    # the registry's generic "try a different approach" hint would contradict them.
    self_describing_errors = True
    description = "Search the web. Returns titles, URLs, and snippets."
    parameters = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Search query"},
            "count": {"type": "integer", "description": "Results (1-10)", "minimum": 1, "maximum": 10}
        },
        "required": ["query"]
    }

    def __init__(self, max_results: int = 5):
        self.max_results = max_results

    async def execute(self, query: str, count: int | None = None, **kwargs: Any) -> str:
        from infra.db_async import run_in_db
        from infra.key_store import WEB_SEARCH, KeyStoreError, resolve_builtin

        try:
            resolved = await run_in_db(resolve_builtin, WEB_SEARCH)
        except KeyStoreError as exc:
            return f"Error: {exc}"
        n = min(max(count or self.max_results, 1), 10)
        if resolved is not None:
            outcome = await run_search(resolved[0], query, n)
        else:
            outcome = await keyless_search(query, n)
        if outcome.kind != WORKS:
            return ToolResultText(outcome_line(outcome), failed=True)
        if not outcome.results:
            return ToolResultText(f"No results for: {query}", failed=False)

        lines = [f"Results for: {query}\n"]
        for i, item in enumerate(outcome.results[:n], 1):
            lines.append(f"{i}. {item.get('title', '')}\n   {item.get('url', '')}")
            if desc := item.get("description"):
                lines.append(f"   {desc}")
        return ToolResultText("\n".join(lines), failed=False)


class WebFetchTool(Tool):
    """Fetch and extract content from a URL using Readability."""

    name = "web_fetch"
    # Its error JSON names the failed address and cause; no generic hint after it.
    self_describing_errors = True
    description = "Fetch URL and extract readable content (HTML -> markdown/text)."
    parameters = {
        "type": "object",
        "properties": {
            "url": {"type": "string", "description": "URL to fetch"},
            "extractMode": {"type": "string", "enum": ["markdown", "text"], "default": "markdown"},
            "maxChars": {"type": "integer", "minimum": 100}
        },
        "required": ["url"]
    }

    def __init__(self, max_chars: int = 15000):
        self.max_chars = max_chars

    async def execute(self, url: str, extractMode: str = "markdown", maxChars: int | None = None, **kwargs: Any) -> str:
        max_chars = maxChars or self.max_chars

        is_valid, error_msg = _validate_url(url)
        if not is_valid:
            return ToolResultText(json.dumps(
                {"error": f"URL validation failed: {error_msg}", "url": url}, ensure_ascii=False,
            ), failed=True)

        try:
            async with httpx.AsyncClient(
                follow_redirects=True,
                max_redirects=MAX_REDIRECTS,
                timeout=30.0,
                event_hooks={"request": [partial(_refuse_reserved_port, url)]},
            ) as client:
                r = await client.get(url, headers={"User-Agent": USER_AGENT})
                r.raise_for_status()

            ctype = r.headers.get("content-type", "")

            if "application/json" in ctype:
                text, extractor = json.dumps(r.json(), indent=2, ensure_ascii=False), "json"
            elif "text/html" in ctype or r.text[:256].lower().startswith(("<!doctype", "<html")):
                text = await asyncio.to_thread(self._extract_html, r.text, extractMode)
                extractor = "readability"
            else:
                text, extractor = r.text, "raw"

            truncated = len(text) > max_chars
            if truncated:
                text = text[:max_chars]

            return ToolResultText(json.dumps({
                "url": url, "finalUrl": str(r.url), "status": r.status_code,
                "extractor": extractor, "truncated": truncated, "length": len(text), "text": text,
            }, ensure_ascii=False), failed=False)
        except Exception as e:
            return ToolResultText(json.dumps({"error": str(e), "url": url}, ensure_ascii=False), failed=True)

    def _extract_html(self, html_content: str, extract_mode: str) -> str:
        """Extract and release native parser objects under the shared lock."""
        with _HTML_PARSE_LOCK:
            text, error = self._extract_html_locked(html_content, extract_mode)
        if error is not None:
            raise RuntimeError(error)
        return text

    def _extract_html_locked(self, html_content: str, extract_mode: str) -> tuple[str, str | None]:
        # Catch here so an exception traceback cannot carry a tree outside the lock.
        try:
            from readability import Document

            doc = Document(html_content)
            content = self._to_markdown(doc.summary()) if extract_mode == "markdown" else _strip_tags(doc.summary())
            title = doc.title()
            return (f"# {title}\n\n{content}" if title else content), None
        except Exception as exc:
            return "", str(exc)

    def _to_markdown(self, html_content: str) -> str:
        """Convert HTML to markdown using markdownify."""
        with _HTML_PARSE_LOCK:
            from markdownify import markdownify
            return _normalize(markdownify(html_content, heading_style="ATX", strip=["img"]))
