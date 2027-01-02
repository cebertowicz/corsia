"""Framing for stored inputs, and which system rows were also provider input."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from core.message_row import parse_meta
from core.reply_context import REPLY_CONTEXT_KEY, reply_context_lines
from core.viewing_context import VIEWING_DOCUMENT_KEY, viewing_context_line


#: Stamped on a human message at admission; its stored presence, never the
#: current code, decides whether the reply footer renders, so a row admitted
#: before the stamp existed keeps rendering exactly as it was cached.
REPLY_VIA_POST_UPDATE_KEY = "reply_via_post_update"

#: Metadata that marks an input as written by an agent, a parent's completion
#: or a routed event: none of them is a human message. Admission stamps by
#: this rule and the envelope renders by it, so the two cannot drift.
NON_HUMAN_MARKERS = ("sender_kind", "completion", "routed_event")

#: The human-message footer: the reply affordance, then the no-reply line.
HUMAN_REPLY_FOOTER = (
    '[To reply, call post_update(text="<your reply>")]\n'
    "If no reply is needed, do not send one."
)


def _safe_agent_header_field(value: str) -> str:
    """Keep model-visible agent-send envelope fields structurally inert."""
    cleaned = " ".join(value.split())
    cleaned = cleaned.replace("[", "(").replace("]", ")").replace('"', "'")
    return cleaned[:120]


@dataclass(frozen=True)
class AgentEnvelopeRender:
    """Canonical model input plus CORSIA-owned framing components."""

    content: str
    body_content: str
    managed_prefix: str = ""
    managed_suffix: str = ""

    @property
    def managed_content(self) -> str:
        return f"{self.managed_prefix}{self.managed_suffix}"


def render_agent_envelope(
    text: str,
    metadata: dict[str, Any] | None,
) -> AgentEnvelopeRender:
    """Render stored provenance (a pause, an agent send) and keep its framing."""
    lead = ""
    if paused_since := (metadata or {}).get("plan_paused_since"):
        from prompts.plan_wakes import paused_line

        lead = paused_line(str(paused_since))
    if (metadata or {}).get(REPLY_VIA_POST_UPDATE_KEY) is True and not any(
        (metadata or {}).get(key) for key in NON_HUMAN_MARKERS
    ):
        lead += viewing_context_line((metadata or {}).get(VIEWING_DOCUMENT_KEY))
        context = (metadata or {}).get(REPLY_CONTEXT_KEY)
        lead += reply_context_lines(context)
        if not text and isinstance(context, dict) and context.get("comments"):
            lead = lead.removesuffix("\n")
    if not metadata or metadata.get("sender_kind") != "agent":
        footer = (
            f"\n{HUMAN_REPLY_FOOTER}"
            if (metadata or {}).get(REPLY_VIA_POST_UPDATE_KEY) is True
            else ""
        )
        return AgentEnvelopeRender(
            f"{lead}{text}{footer}", text,
            managed_prefix=lead, managed_suffix=footer,
        )
    from_title = _safe_agent_header_field(str(metadata.get("from_title") or "unknown"))
    from_thread = str(metadata.get("from_thread") or "")
    scope = metadata.get("scope")
    header = f'[AGENT-SEND — from "{from_title}" (thread {from_thread})'
    if scope:
        header += f", scope {_safe_agent_header_field(str(scope))}"
    header += "]"
    prefix = f"{lead}{header}\n"
    reply = f'[To reply, call delegate_send(thread_id="{from_thread}", message="<your reply>")]'
    suffix = f"\n{reply}" if from_thread else ""
    return AgentEnvelopeRender(
        content=f"{prefix}{text}{suffix}",
        body_content=text,
        managed_prefix=prefix,
        managed_suffix=suffix,
    )


def frame_agent_envelope(text: str, metadata: dict[str, Any] | None) -> str:
    """Render persisted agent-send provenance into its canonical model frame."""
    return render_agent_envelope(text, metadata).content


def is_system_context_event(row: dict) -> bool:
    """Return whether a visible system row was also provider input."""
    if row.get("role") != "system":
        return False
    meta = parse_meta(row.get("metadata"))
    return (
        meta.get("type") == "context_event"
        and meta.get("event_disposition") in {"wake", "passive"}
    )
