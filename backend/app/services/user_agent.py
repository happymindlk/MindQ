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
import re
from dataclasses import dataclass, replace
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


#: ``Sec-CH-UA-Platform`` values → uap-core OS family names (same vocabulary
#: as the parsed User-Agent, so reports group consistently).
_CH_PLATFORM_OS = {
    "windows": "Windows",
    "macos": "Mac OS X",
    "android": "Android",
    "ios": "iOS",
    "chrome os": "Chrome OS",
    "chromeos": "Chrome OS",
    "linux": "Linux",
}
#: ``Sec-CH-UA`` brand names → uap-core browser family names.
_CH_BRAND_BROWSER = {
    "google chrome": "Chrome",
    "microsoft edge": "Edge",
    "opera": "Opera",
    "brave": "Brave",
    "samsung internet": "Samsung Internet",
    "yandex": "Yandex Browser",
    "chromium": "Chromium",
}
_CH_BRAND_RE = re.compile(r'"([^"]{1,64})"\s*;\s*v\s*=\s*"([^"]{0,32})"')
#: Client-hint headers are short; anything longer is malformed and ignored.
_CH_MAX = 512


@dataclass(frozen=True)
class ClientHints:
    """Parsed ``Sec-CH-UA*`` request headers (all optional)."""

    browser_name: str | None = None
    browser_version: str | None = None
    os_name: str | None = None
    os_version: str | None = None
    mobile: bool | None = None

    @property
    def empty(self) -> bool:
        return not any((self.browser_name, self.os_name, self.mobile is not None))


def _ch_value(request: Request, name: str) -> str | None:
    raw = (request.headers.get(name) or "").strip()
    if not raw or len(raw) > _CH_MAX:
        return None
    return raw


def _ch_unquote(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip().strip('"').strip()
    return value or None


def _ch_brand(header: str | None) -> tuple[str | None, str | None]:
    """Pick the real browser out of a ``Sec-CH-UA`` brand list.

    Skips GREASE entries (``"Not A(Brand"``) and prefers a vendor brand over
    the generic ``Chromium`` entry every Chromium fork also sends.
    """
    if not header:
        return None, None
    chosen: tuple[str, str] | None = None
    for brand, version in _CH_BRAND_RE.findall(header):
        lowered = brand.strip().lower()
        if "not" in lowered and "brand" in lowered:
            continue
        name = _CH_BRAND_BROWSER.get(lowered, brand.strip())
        if chosen is None or chosen[0] == "Chromium":
            chosen = (name, version.strip())
    if chosen is None:
        return None, None
    return _cap(chosen[0]), _version(*chosen[1].split(".")[:3]) if chosen[1] else None


def _ch_os_version(os_name: str | None, raw: str | None) -> str | None:
    """Normalise ``Sec-CH-UA-Platform-Version``.

    Windows reports the UniversalApiContract version: 13+ is Windows 11,
    1–10 is Windows 10 (0 = Windows 7/8.x, left unset).
    """
    if not raw:
        return None
    parts = [p for p in raw.split(".") if p.isdigit()][:3]
    if not parts:
        return None
    if os_name == "Windows":
        major = int(parts[0])
        if major >= 13:
            return "11"
        if major >= 1:
            return "10"
        return None
    # Trim trailing ".0" components ("14.4.0" → "14.4") to match UA parsing.
    while len(parts) > 1 and parts[-1] == "0":
        parts.pop()
    return _version(*parts)


def parse_client_hints(request: Request | None) -> ClientHints:
    """Parse UA client hints; never raises on missing or malformed headers.

    Low-entropy hints (``Sec-CH-UA``, ``-Mobile``, ``-Platform``) are sent by
    Chromium browsers on every HTTPS request. ``-Platform-Version`` and
    ``-Full-Version-List`` arrive only if the server opted in via
    ``Accept-CH``; they are used when present.
    """
    if request is None:
        return ClientHints()
    try:
        browser_name, browser_version = _ch_brand(
            _ch_value(request, "Sec-CH-UA-Full-Version-List") or _ch_value(request, "Sec-CH-UA")
        )
        platform = _ch_unquote(_ch_value(request, "Sec-CH-UA-Platform"))
        os_name = _CH_PLATFORM_OS.get(platform.lower()) if platform else None
        if os_name is None and platform and platform.lower() != "unknown":
            os_name = _cap(platform)
        os_version = _ch_os_version(
            os_name, _ch_unquote(_ch_value(request, "Sec-CH-UA-Platform-Version"))
        ) if os_name else None
        mobile_raw = _ch_value(request, "Sec-CH-UA-Mobile")
        mobile = {"?1": True, "?0": False}.get(mobile_raw or "")
        return ClientHints(browser_name, browser_version, os_name, os_version, mobile)
    except Exception:  # pragma: no cover - telemetry must never break a request
        logger.warning("client_hints_parse_failed", exc_info=True)
        return ClientHints()


def _ch_device_type(hints: ClientHints) -> DeviceType | None:
    if hints.mobile is True:
        return "mobile"
    os_lower = (hints.os_name or "").lower()
    if hints.mobile is False and os_lower and any(os_lower.startswith(d) for d in _DESKTOP_OS):
        return "desktop"
    return None


def merge_client_hints(info: UserAgentInfo, hints: ClientHints) -> UserAgentInfo:
    """Fill gaps in a parsed UA from client hints.

    The User-Agent stays authoritative for every field it resolved, except
    ``os_version`` when the high-entropy platform version is present: Chromium
    freezes the UA at ``Windows NT 10.0`` / ``Mac OS X 10_15_7``, so the hint
    is the only accurate source (e.g. Windows 11).
    """
    if hints.empty:
        return info
    os_name = info.os_name or hints.os_name
    os_version = info.os_version
    if hints.os_version and os_name == hints.os_name:
        os_version = hints.os_version
    browser_name = info.browser_name or hints.browser_name
    browser_version = info.browser_version or (
        hints.browser_version if browser_name == hints.browser_name else None
    )
    device_type = info.device_type
    if device_type in (None, "other"):
        device_type = _ch_device_type(hints) or device_type
    return replace(
        info,
        source=info.source or "client_hint",
        device_type=device_type,
        os_name=os_name,
        os_version=os_version,
        browser_name=browser_name,
        browser_version=browser_version,
    )


def resolve_user_agent(request: Request | None) -> UserAgentInfo:
    """Parse the best available UA for a request.

    Prefers the transport ``User-Agent`` header (set by the browser, not by
    page script) and falls back to the SPA's ``X-Browser-Info`` mirror. Any
    field still unknown is filled from ``Sec-CH-UA*`` client hints.

    Args:
        request: Incoming request, if any.

    Returns:
        Parsed ``UserAgentInfo`` (all-null when nothing is available).
    """
    if request is None:
        return UserAgentInfo()
    header = (request.headers.get("User-Agent") or "").strip()
    hint = (request.headers.get("X-Browser-Info") or "").strip()
    if header:
        info = parse_user_agent(header, source="header")
    elif hint:
        info = parse_user_agent(hint, source="client_hint")
    else:
        info = UserAgentInfo()
    return merge_client_hints(info, parse_client_hints(request))
