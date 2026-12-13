from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, EmailStr, Field

from app.modules.user.v1.schema import FullName, normalise_email

Email = Annotated[EmailStr, AfterValidator(normalise_email)]
# Upper bound keeps hashing cost bounded; Argon2 handles long passphrases fine.
Password = Annotated[str, Field(min_length=8, max_length=128)]


class RegisterRequest(BaseModel):
    email: Email
    password: Password
    full_name: FullName


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=1)


class LogoutRequest(BaseModel):
    refresh_token: str = Field(min_length=1)


class TokenResponse(BaseModel):
    """OAuth2-compatible token response, plus the refresh token."""

    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int = Field(description="Access-token lifetime in seconds")
    refresh_token: str
    refresh_token_expires_in: int = Field(description="Refresh-token lifetime in seconds")


class SignupStarted(BaseModel):
    """A pending sign-up: no account yet. Keep the ticket (only this browser has
    it) to confirm with the emailed code or ask for another one."""

    signup_ticket: str
    email: str
    resend_in: int = Field(description="Seconds until another code may be asked for")


class ConfirmSignupRequest(BaseModel):
    signup_ticket: str = Field(min_length=1)
    code: str = Field(pattern=r"^[0-9]{6}$", description="The 6-digit code from the email")


class ResendSignupRequest(BaseModel):
    signup_ticket: str = Field(min_length=1)

