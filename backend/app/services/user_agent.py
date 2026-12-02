"""Structured device / browser telemetry from a raw User-Agent string.

Why every UA starts with ``Mozilla/5.0``
----------------------------------------
Since Netscape Navigator, every mainstream browser (Chrome, Edge, Safari,
Firefox, Samsung Internet, …) has prefixed its User-Agent with
``Mozilla/5.0`` purely for compatibility with old server-side sniffing. The
token carries no information about the real browser, so reports must never
group on the raw string. We keep the raw value (capped) for forensics and
parse it into ``device_type`` / ``os_*`` / ``browser_*`` columns that are
cheap to filter and aggregate.

Parsing uses the ``ua-parser`` package (uap-core regex corpus).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Literal

from fastapi import Request

logger = logging.getLogger(__name__)

#: Raw UA strings are capped before storage (matches the DB CHECK).
RAW_UA_MAX = 1024
#: Parsed attribute columns are ``varchar(64)``.
FIELD_MAX = 64

DeviceType = Literal["desktop", "mobile", "tablet", "bot", "other"]
UaSource = Literal["header", "client_hint"]

_TABLET_HINTS = ("ipad", "tablet", "kindle", "silk", "playbook")
_DESKTOP_OS = ("windows", "mac os x", "macos", "linux", "ubuntu", "fedora", "chrome os", "chromeos")


@dataclass(frozen=True)
class UserAgentInfo:
    """Parsed, storage-ready user-agent attributes (all optional)."""

    raw: str | None = None
    source: UaSource | None = None
    device_type: DeviceType | None = None
    os_name: str | None = None
    os_version: str | None = None
    browser_name: str | None = None
    browser_version: str | None = None

    def as_columns(self) -> dict[str, str | None]:
        """Parsed attributes keyed by DB column name (excludes raw/source)."""
        return {
            "device_type": self.device_type,
            "os_name": self.os_name,
            "os_version": self.os_version,
            "browser_name": self.browser_name,
            "browser_version": self.browser_version,
        }


def _cap(value: str | None, limit: int = FIELD_MAX) -> str | None:
    if value is None:
        return None
    value = value.strip()
    return value[:limit] or None


def _version(*parts: str | None) -> str | None:
    """Join the leading non-empty version components with dots."""
    out: list[str] = []
    for part in parts:
        if part is None or part == "":
            break
        out.append(str(part))
    return _cap(".".join(out)) if out else None


def _device_type(raw: str, os_name: str | None, device_family: str | None, device_brand: str | None) -> DeviceType:
    lowered = raw.lower()
    family = (device_family or "").lower()
    brand = (device_brand or "").lower()
    if family == "spider" or brand == "spider":
        return "bot"
    if any(h in family for h in _TABLET_HINTS) or "tablet" in brand or any(h in lowered for h in _TABLET_HINTS):
        return "tablet"
    # iPadOS "desktop mode" sends a Mac UA. Third-party iPad browsers (CriOS,
    # FxiOS, EdgiOS) still append a ``Mobile/`` build token, which no real Mac
    # sends. Plain iPad Safari desktop mode is byte-identical to Mac Safari and
    # stays "desktop" — telemetry only; device identity is ``X-Device-Id``.
    if "macintosh" in lowered and "mobile/" in lowered:
        return "tablet"
    os_lower = (os_name or "").lower()
    if os_lower == "android":
        # Android phones advertise "Mobile"; Android tablets omit it.
        return "mobile" if "mobile" in lowered else "tablet"
    if os_lower in ("ios", "windows phone", "kaios", "blackberry os") or "mobile" in lowered:
        return "mobile"
    if os_lower and any(os_lower.startswith(d) for d in _DESKTOP_OS):
        return "desktop"
    return "other"


def parse_user_agent(raw: str | None, *, source: UaSource | None = None) -> UserAgentInfo:
    """Parse a raw User-Agent into structured attributes.

    Never raises: empty or unparseable strings yield ``device_type='other'``
    with null attributes (or an all-null result for empty input).

    Args:
        raw: Raw ``User-Agent`` value.
        source: Where the value came from (``header`` or ``client_hint``).

    Returns:
        ``UserAgentInfo`` with values capped to their column widths.
    """
    text = (raw or "").strip()
    if not text:
        return UserAgentInfo()
    text = text[:RAW_UA_MAX]
    try:
        from ua_parser import parse

        result = parse(text)
    except Exception:  # pragma: no cover - parser must never break login
        logger.warning("user_agent_parse_failed", exc_info=True)
        return UserAgentInfo(raw=text, source=source, device_type="other")

    ua, os_, device = result.user_agent, result.os, result.device
    os_name = _cap(os_.family) if os_ and os_.family != "Other" else None
    browser_name = _cap(ua.family) if ua and ua.family != "Other" else None
    return UserAgentInfo(
        raw=text,
        source=source,
        device_type=_device_type(
            text,
            os_name,
            device.family if device else None,
            device.brand if device else None,
        ),
        os_name=os_name,
        os_version=_version(os_.major, os_.minor, os_.patch) if os_name else None,
        browser_name=browser_name,
        browser_version=_version(ua.major, ua.minor, ua.patch) if browser_name else None,
    )


def resolve_user_agent(request: Request | None) -> UserAgentInfo:
    """Parse the best available UA for a request.

    Prefers the transport ``User-Agent`` header (set by the browser, not by
    page script) and falls back to the SPA's ``X-Browser-Info`` mirror.

    Args:
        request: Incoming request, if any.

    Returns:
        Parsed ``UserAgentInfo`` (all-null when nothing is available).
    """
    if request is None:
        return UserAgentInfo()
    header = (request.headers.get("User-Agent") or "").strip()
    if header:
        return parse_user_agent(header, source="header")
    hint = (request.headers.get("X-Browser-Info") or "").strip()
    if hint:
        return parse_user_agent(hint, source="client_hint")
    return UserAgentInfo()
