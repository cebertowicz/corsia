"""A knowledge search shows an entry with its passwords and keys hidden, and the rest as written."""
from __future__ import annotations

import shutil

import pytest

from memory import knowledge_base, knowledge_snippets
from tools.knowledge import SearchKnowledgeTool
from tools.result_sanitizer import sanitize_result

LABEL = "pass" + "word"
SHORT = "hunter2zz"
LONG = "Qz" + "7hR4tW9x" * 12 + "Lm"
KEY_LINE = "MIIEvQ" + "aB3dE5gH" * 7
BEGIN, END = (f"-----{edge} " + "PRIVATE KEY-----" for edge in ("BEGIN", "END"))


@pytest.fixture(params=["ripgrep", "python"])
def searcher(request, monkeypatch):
    """Both ways a search reads the folder; the second is used where ripgrep isn't installed."""
    if request.param == "python":
        monkeypatch.setattr(knowledge_base, "_search_ripgrep", lambda *_args: None)
    elif shutil.which("rg") is None:
        pytest.skip("runs the real ripgrep")
    return request.param


@pytest.fixture
def kb(tmp_path, monkeypatch, searcher):
    root = tmp_path / "memory" / "kb"
    (root / "facts").mkdir(parents=True)
    monkeypatch.setattr(knowledge_base, "KB_ROOT", root)
    return root


async def _reply(kb, text: str, query: str) -> str:
    """The reply to ``query`` as an agent gets it, when the only entry holds ``text``."""
    (kb / "facts" / "entry.md").write_text(f"# Entry\n\n{text}\n", encoding="utf-8")
    return sanitize_result(await SearchKnowledgeTool().execute(query=query))


@pytest.mark.parametrize(("text", "query", "secrets"), [
    (f"{LABEL}: {SHORT} {'x' * 48} router", "router", [SHORT]),
    (f"api_key = {LONG}", LONG[:8], [LONG[:20], LONG[-20:]]),
    (f"api_key = {LONG}", LONG[-8:], [LONG[:20], LONG[-20:]]),
    (f"{BEGIN}\n{KEY_LINE}\n{KEY_LINE[::-1]}\n{END}\nafter", KEY_LINE[::-1][-8:], [KEY_LINE[-20:], KEY_LINE[::-1][:20]]),
    (f"server\n{BEGIN}\n{KEY_LINE}\n{END}\nserver", "server", [KEY_LINE[:20]]),
    (f"{LABEL}: {SHORT}\nother {LABEL}: {SHORT}Tail99 router", "router", [SHORT, "Tail99"]),
    (f"the router {LABEL}: {SHORT}", SHORT, [SHORT]),
    *((f"token:{gap}  {LABEL}: {SHORT} router", "router", [SHORT]) for gap in ("\n", "\n\n", "\n## Router\n", "\r\n")),
], ids=["label_cut", "long_from_its_start", "long_from_its_end", "inside_a_key", "beside_a_key",
        "one_starts_the_other", "the_match_itself",
        "under_a_label", "under_a_label_and_a_blank_line", "under_a_label_and_a_heading", "under_a_label_crlf"])
async def test_a_hidden_value_is_never_shown(kb, text, query, secrets):
    reply = await _reply(kb, text, query)

    assert "**Entry** (facts)" in reply  # still listed, also when what matched is hidden
    shown = reply.partition("\n")[2]  # the first line repeats the query
    assert not [secret for secret in secrets if secret in shown]


@pytest.mark.parametrize("query", ["router", "server"])
async def test_a_reply_is_hidden_once(kb, query):
    """A second pass would add a bracket to a mark, or take the results after a key's first line for the key."""
    (kb / "facts" / "a.md").write_text(
        f"# A\n\nrouter {LABEL}: {SHORT}\nserver\n{BEGIN}\n{KEY_LINE}\n{END}\n", encoding="utf-8")
    (kb / "facts" / "b.md").write_text("# B\n\nThe router and the server.\n", encoding="utf-8")

    reply = sanitize_result(await SearchKnowledgeTool().execute(query=query))

    assert "]]" not in reply and SHORT not in reply and KEY_LINE[:20] not in reply
    assert "**A** (facts)" in reply and "**B** (facts)" in reply and "The router and the server." in reply


async def test_what_surrounds_a_snippet_is_hidden_too(kb):
    (kb / "facts" / "entry.md").write_text(
        f"---\nid: {LABEL}={SHORT}\ntags: ['{LABEL}={SHORT}1']\nupdated_at: '{LABEL}={SHORT}'\n---\n\n"
        f"# {LABEL}={SHORT}2\n\nrouter\n", encoding="utf-8")

    assert SHORT not in sanitize_result(await SearchKnowledgeTool().execute(query="router"))
    assert SHORT not in (await _reply(kb, f"{LABEL}={SHORT}", f"{LABEL}={SHORT}"))


async def test_a_date_is_hidden_before_it_is_cut(kb):
    """What the cut leaves of a value no longer looks like one."""
    made_up = "gh" + "p_" + "example0" * 5
    (kb / "facts" / "entry.md").write_text(
        f"---\nid: e1\nupdated_at: '{made_up}'\n---\n\n# Entry\n\nrouter\n", encoding="utf-8")

    reply = sanitize_result(await SearchKnowledgeTool().execute(query="router"))

    assert "id: e1 | updated: " in reply and made_up[:8] not in reply


async def test_an_entry_whose_text_cannot_be_hidden_says_so_and_shows_none(kb, monkeypatch):
    def fails(_text):
        raise RuntimeError(f"near {SHORT}")

    monkeypatch.setattr(knowledge_snippets, "sanitize_credential_text", fails)
    from loguru import logger

    logged: list[str] = []
    sink = logger.add(logged.append)
    try:
        reply = await _reply(kb, f"the router {SHORT}", "router")
    finally:
        logger.remove(sink)

    assert f"**Entry** (facts)\n  {knowledge_snippets.NOT_SHOWN}\n" in reply and "the router" not in reply
    assert "entry.md: RuntimeError" in "".join(logged) and SHORT not in reply + "".join(logged)


async def test_ordinary_text_is_shown_as_written(kb, searcher):
    text = (
        "The router sits in the hall, beside the coat rack and the blue umbrella stand, on the left.\n"
        "- Router reset takes a minute; hold the small button at the back until the light turns green.\n"
        "## Router notes\n"
        "\trouter spare: shelf 3"
    )
    snippet = {
        "ripgrep": (
            "  The router sits in the hall, beside the coat rack and the blue umbrella stand, on the left. … "
            "- Router reset takes a minute; hold the small button at the back until the light turns green.\n"
        ),
        "python": "  …# Entry\n\nThe router sits in the hall, beside the coat rack and the blue umbrell…\n",
    }[searcher]

    assert await _reply(kb, text, "router") == (
        f"Found 1 knowledge entry(ies) matching 'router':\n\n**Entry** (facts)\n{snippet}  id:  | updated: \n"
    )
