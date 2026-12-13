"""Outgoing email, written in the same transaction as the change that causes it
(an invite, a sign-up code), so neither exists without the other. Sent soon
after the request and retried with backoff by app/modules/email/outbox.py."""

import uuid
from datetime import datetime

from sqlalchemy import Index, Text, text
from sqlmodel import Field, SQLModel

from app.core.models import created_at_field, now_timestamp_field, optional_timestamp_field


class EmailOutbox(SQLModel, table=True):
    __tablename__ = "email_outbox"  # type: ignore[assignment]
    __table_args__ = (
        # The retry worker's query: due messages not yet sent or given up on.
        Index(
            "ix_email_outbox_due",
            "next_attempt_at",
            postgresql_where=text("sent_at IS NULL AND failed_at IS NULL"),
        ),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    to_address: str = Field(max_length=320)
    subject: str = Field(max_length=300)
    text_body: str = Field(sa_type=Text)
    html_body: str | None = Field(default=None, sa_type=Text)
    created_at: datetime = created_at_field()
    next_attempt_at: datetime = now_timestamp_field()
    attempts: int = Field(default=0)
    sent_at: datetime | None = optional_timestamp_field()
    failed_at: datetime | None = optional_timestamp_field()  # gave up
    last_error: str | None = Field(default=None, max_length=500)
    # Lets the owner see whether an invite's email went out.
    invite_id: uuid.UUID | None = Field(
        default=None, foreign_key="workspace_invites.id", ondelete="SET NULL", index=True
    )
