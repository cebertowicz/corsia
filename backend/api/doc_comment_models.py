"""Validated transport models for document-comment requests."""
from pydantic import BaseModel, Field, StrictBool, StrictInt, field_validator

from doceditor import comments as store
from doceditor.feedback_batch_core import PersonDocumentLane


class TaggedAgentMention(BaseModel):
    agent_id: str
    start: StrictInt
    end: StrictInt


class CommentCreate(BaseModel):
    body: str
    parent_id: str | None = None
    anchor_text: str | None = None
    from_off: int | None = None
    to_off: int | None = None
    review: bool = False
    replacement: str | None = None
    client_id: str | None = None
    tagged_agent_ids: list[str] = Field(default_factory=list)
    tagged_agent_mentions: list[TaggedAgentMention] = Field(default_factory=list)
    thread_id: str | None = None
    live_capture: StrictBool = False
    # The 32-character sides of the passage, kept with the draft; with both, a post whose capture is gone is placed by them.
    anchor_prefix: str | None = None
    anchor_suffix: str | None = None
    # {x, y, w, h} in fractions of an image artifact; w = h = 0 (or omitted) is a point.
    region: dict | None = None
    diagram_source: str | None = None
    # Required: the browser sends the person's stored lane with every comment; a missing one is a 422, never a silent lane.
    # An image-region comment asked for as document-held is queued as image-held server-side; callers never name that lane.
    delivery_policy: PersonDocumentLane

    @field_validator("client_id")
    @classmethod
    def _validate_client_id(cls, v: str | None) -> str | None:
        """Delegate to the shared validator so the user endpoint and the
        agent-principal twin can't drift on the idempotency-key contract."""
        return store.validate_client_id(v)
