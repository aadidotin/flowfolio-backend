"""The emails the app sends: plain text plus a simple HTML version (no images,
no tracking). Every value from users is escaped in the HTML."""

from datetime import datetime
from html import escape

from app.core.email import OutgoingEmail

ROLE_WORDS = {"editor": "can edit", "viewer": "can view"}


def _html(paragraphs: list[str], button: tuple[str, str] | None = None, after: tuple[str, ...] = ()) -> str:
    """`paragraphs` (before the button) and `after` are already escaped; `button` is (label, url)."""
    body = "".join(_paragraph(p) for p in paragraphs)
    if button is not None:
        label, url = button
        body += (
            f'<p style="margin:24px 0"><a href="{escape(url)}" style="background:#2563eb;color:#ffffff;'
            f'padding:10px 18px;border-radius:6px;text-decoration:none;display:inline-block">{escape(label)}</a></p>'
            f'<p style="margin:0 0 16px;color:#555555;font-size:13px">Or open this link: {escape(url)}</p>'
        )
    body += "".join(_paragraph(p) for p in after)
    return (
        '<!DOCTYPE html><html><body style="font-family:-apple-system,Segoe UI,Roboto,sans-serif;'
        f'color:#111111;line-height:1.5;max-width:560px;margin:0 auto;padding:24px">{body}</body></html>'
    )


def verification_code_email(to: str, code: str, minutes: int) -> OutgoingEmail:
    text = (
        f"Your confirmation code is {code}\n\n"
        f"Enter it in the app to confirm your email address. It expires in {minutes} minutes.\n\n"
        "If you didn't create an account, you can ignore this email.\n"
    )
    html = _html(
        [
            "Your confirmation code is",
            f'<strong style="font-size:28px;letter-spacing:4px">{escape(code)}</strong>',
            f"Enter it in the app to confirm your email address. It expires in {minutes} minutes.",
            "If you didn't create an account, you can ignore this email.",
        ]
    )
    return OutgoingEmail(to=to, subject=f"Your Lattice code: {code}", text=text, html=html)


def invite_email(
    to: str, *, inviter: str, workspace: str, role: str, url: str, expires_at: datetime
) -> OutgoingEmail:
    rights = ROLE_WORDS[role]
    expires = f"{expires_at:%d %b %Y}".lstrip("0")
    text = (
        f"{inviter} invited you to the workspace “{workspace}”. You {rights} it.\n\n"
        f"Open the invite: {url}\n\n"
        f"This invite expires on {expires}. Sign in or create an account with this email address "
        f"({to}) to join.\n\n"
        "If you weren't expecting this, you can ignore it.\n"
    )
    html = _html(
        [
            f"<strong>{escape(inviter)}</strong> invited you to the workspace "
            f"<strong>“{escape(workspace)}”</strong>. You {rights} it.",
        ],
        button=("Open the invite", url),
        after=(
            f"This invite expires on {expires}. Sign in or create an account with this email address "
            f"({escape(to)}) to join.",
            "If you weren't expecting this, you can ignore it.",
        ),
    )
    return OutgoingEmail(
        to=to, subject=f"{inviter} invited you to “{workspace}”", text=text, html=html
    )


def _paragraph(escaped: str) -> str:
    return f'<p style="margin:0 0 16px">{escaped}</p>'
