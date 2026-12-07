"""
Where the user's Claude API key lives.

The key is stored with the operating system's credential vault through the `keyring` library:
- Windows: Credential Manager   - macOS: Keychain   - Linux: Secret Service

It is never written to the SQLite database, to a plain file, or sent back to the UI. The
UI can only ask "is there a key?" (has_api_key) and replace or delete it.

For development only, ANTHROPIC_API_KEY in backend/.env is still honoured as a fallback when
nothing is stored. A stored key always wins.
"""
import os
from typing import Optional

import keyring
from keyring.errors import KeyringError, PasswordDeleteError

SERVICE = "NewsAggregator"
ACCOUNT = "anthropic_api_key"

def _account() -> str:
    """Each app account keeps its own key. Electron sets NEWS_APP_PROFILE to the account's id;
    without it (running in a browser during development, and in tests) the original
    single-user name is used."""
    profile = os.environ.get("NEWS_APP_PROFILE", "").strip()
    return f"{ACCOUNT}:{profile}" if profile else ACCOUNT


class KeyStoreError(Exception):
    """The credential vault is missing or refused the request. The message is safe to show."""


def clean_key(raw: str) -> str:
    """Strip the stray spaces/newlines that come with copy-paste, and reject a key that still
    has whitespace inside (a sign the user pasted more than the key)."""
    key = (raw or "").strip()
    if not key:
        raise ValueError("The API key is empty.")
    if any(ch.isspace() for ch in key):
        raise ValueError("The API key contains spaces or line breaks. Paste only the key itself.")
    if len(key) > 300:
        # Done here rather than as a Pydantic rule, because FastAPI's automatic 422 reply
        # echoes the submitted value back, and we never want a key in a response.
        raise ValueError("That is too long to be an API key. Paste only the key itself.")
    return key


def set_api_key(raw: str) -> None:
    key = clean_key(raw)
    try:
        keyring.set_password(SERVICE, _account(), key)
    except KeyringError as e:
        raise KeyStoreError(
            "Couldn't save the key in this computer's secure storage "
            f"(Windows Credential Manager). Details: {e}"
        ) from e


def _stored_key() -> Optional[str]:
    try:
        return keyring.get_password(SERVICE, _account())
    except KeyringError:
        return None  # no usable vault: behave as if nothing is stored


def get_api_key() -> Optional[str]:
    """The key to use: the stored one, else the development .env value, else None."""
    return _stored_key() or (os.environ.get("ANTHROPIC_API_KEY", "").strip() or None)


def has_api_key() -> bool:
    return get_api_key() is not None


def key_source() -> Optional[str]:
    """'saved' (in the vault), 'environment' (development .env), or None. Never the key itself."""
    if _stored_key():
        return "saved"
    if os.environ.get("ANTHROPIC_API_KEY", "").strip():
        return "environment"
    return None


def delete_api_key() -> None:
    """Remove the stored key. Deleting when there isn't one is not an error."""
    try:
        keyring.delete_password(SERVICE, _account())
    except PasswordDeleteError:
        pass
    except KeyringError as e:
        raise KeyStoreError(f"Couldn't remove the key from secure storage: {e}") from e
