import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint
from sqlmodel import Field, SQLModel

from app.core.models import created_at_field, optional_timestamp_field, updated_at_field


class User(SQLModel, table=True):
    __tablename__ = "users"  # type: ignore[assignment]
    __table_args__ = (CheckConstraint("email = lower(email)", name="email_lowercase"),)

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    # Always stored lowercased (normalised by the schemas), so the unique index
    # is effectively case-insensitive.
    email: str = Field(max_length=320, unique=True, index=True)
    full_name: str = Field(max_length=100)
    password_hash: str = Field(max_length=255)
    is_active: bool = Field(default=True)
    # Set once the person enters the code emailed at sign-up; until then the
    # account can only reach the confirmation endpoints.
    email_verified_at: datetime | None = optional_timestamp_field()
    created_at: datetime = created_at_field()
    updated_at: datetime = updated_at_field()
