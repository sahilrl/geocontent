"""
Service-account credential handling for GSC.

Resolution order (the plan's "shared SA + per-property override"):
  1. explicit credential_ref  (path to a property-specific key file)
  2. settings.GSC_SA_KEY_PATH (the shared key)

Library rules this module obeys:
  - raises CredentialError, never calls SystemExit (that's the caller's job)
  - never prints, never logs key contents — returns safe metadata only
  - paths from settings are anchored to BASE_DIR, so cwd doesn't matter
"""

import json
from pathlib import Path

from django.conf import settings
from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.service_account import Credentials

GSC_SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"

REQUIRED_KEY_FIELDS = {"type", "client_email", "private_key", "token_uri", "project_id"}


class CredentialError(Exception):
    """Key file missing/malformed, or the token exchange failed."""


def resolve_key_path(credential_ref: str | None = None) -> Path:
    """Pick the key file: explicit override first, then the shared default."""
    if credential_ref:
        path = Path(credential_ref)
    else:
        default = getattr(settings, "GSC_SA_KEY_PATH", None)
        if not default:
            raise CredentialError(
                "No credential configured: set GSC_SA_KEY_PATH in .env "
                "or pass credential_ref explicitly."
            )
        path = Path(default)

    # relative paths in .env mean "relative to the project root", not to cwd
    if not path.is_absolute():
        path = Path(settings.BASE_DIR) / path

    if not path.exists():
        raise CredentialError(f"Key file not found: {path}")
    return path


def key_metadata(credential_ref: str | None = None) -> dict:
    """Load the key file and return safe fields. Raises CredentialError if malformed."""
    path = resolve_key_path(credential_ref)
    with open(path) as f:
        key = json.load(f)

    missing = REQUIRED_KEY_FIELDS - key.keys()
    if missing:
        raise CredentialError(
            f"Key file {path} malformed — missing fields: {sorted(missing)}"
        )
    if key["type"] != "service_account":
        raise CredentialError(
            f"Key file {path} has type {key['type']!r} — expected 'service_account'."
        )
    return {
        "path": str(path),
        "type": key["type"],
        "client_email": key["client_email"],
        "project_id": key["project_id"],
        "token_uri": key["token_uri"],
        "private_key_chars": len(key["private_key"]),
    }


def get_credentials(
    credential_ref: str | None = None, scopes: list[str] | None = None
) -> Credentials:
    """Build credentials from the key file. No network until refresh/build()."""
    path = resolve_key_path(credential_ref)
    try:
        return Credentials.from_service_account_file(
            str(path), scopes=scopes or [GSC_SCOPE]
        )
    except ValueError as exc:
        raise CredentialError(
            f"Key file {path} not loadable as a service-account key: {exc}"
        ) from exc


def verify_credentials(creds: Credentials) -> dict:
    """Force the JWT->token exchange once. Returns token info; raises on failure."""
    try:
        creds.refresh(Request())
    except RefreshError as exc:
        raise CredentialError(f"{_hint_for(str(exc))} (raw: {exc})") from exc
    return {
        "valid": creds.valid,
        "scope": creds.scopes[0],
        "expiry": creds.expiry,
    }


def _hint_for(msg: str) -> str:
    if "Invalid JWT Signature" in msg or "invalid_grant" in msg:
        return "Key doesn't match this service account — re-download the JSON key."
    if "invalid_client" in msg:
        return "Service account deleted or disabled in the Cloud Console."
    return "Check system clock (skew breaks JWT iat/exp) and network."