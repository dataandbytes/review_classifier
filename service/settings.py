"""Settings from environment variables. A missing or unsafe value stops startup."""

import os
from urllib.parse import urlsplit


class SettingsError(ValueError):
    pass


def required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise SettingsError(f"{name} is not set")
    return value


def number(name: str, default: int) -> int:
    value = os.environ.get(name, "").strip()
    try:
        return int(value) if value else default
    except ValueError as e:
        raise SettingsError(f"{name} must be a whole number") from e


def database_url() -> str:
    url = required("DATABASE_URL")
    if not url.startswith("postgresql+psycopg://"):
        raise SettingsError("DATABASE_URL must start with postgresql+psycopg://")
    return url


def https_url(name: str) -> str:
    """Tokens are only as trustworthy as the connection the signing keys came over."""
    url = required(name)
    if urlsplit(url).scheme != "https" and os.environ.get("ALLOW_INSECURE_OIDC") != "true":
        raise SettingsError(f"{name} must use https")
    return url
