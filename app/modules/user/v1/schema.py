import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, EmailStr, Field, StringConstraints, field_validator

FullName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


def normalise_email(value: str) -> str:
    return value.strip().lower()


class UserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: EmailStr
    full_name: str
    # Read from the model's email_verified_at.
    email_verified: bool = Field(validation_alias="email_verified_at")
    created_at: datetime
    updated_at: datetime

    @field_validator("email_verified", mode="before")
    @classmethod
    def _verified(cls, value: object) -> bool:
        return value is not None and value is not False


class UserUpdate(BaseModel):
    """Partial update: omitted fields are left unchanged; null is not allowed."""

    model_config = ConfigDict(extra="forbid")

    full_name: FullName | None = None

    @field_validator("full_name")
    @classmethod
    def _not_null(cls, value: str | None) -> str:
        # Only runs for values actually sent, so this rejects an explicit null.
        if value is None:
            raise ValueError("full_name cannot be null")
        return value
