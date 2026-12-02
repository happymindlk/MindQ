"""Structured User-Agent parsing (device / OS / browser)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.services.user_agent import (
    FIELD_MAX,
    RAW_UA_MAX,
    UserAgentInfo,
    parse_user_agent,
    resolve_user_agent,
)

CASES = [
    (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36",
        ("desktop", "Windows", "10", "Chrome", "131.0.0"),
    ),
    (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0",
        ("desktop", "Windows", "10", "Edge", "131.0.0"),
    ),
    (
        "Mozilla/5.0 (X11; Ubuntu; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0",
        ("desktop", "Ubuntu", None, "Firefox", "128.0"),
    ),
    (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
        "(KHTML, like Gecko) Version/17.4 Safari/605.1.15",
        ("desktop", "Mac OS X", "10.15.7", "Safari", "17.4"),
    ),
    (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 "
        "(KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1",
        ("mobile", "iOS", "17.5", "Mobile Safari", "17.5"),
    ),
    (
        "Mozilla/5.0 (iPad; CPU OS 16_6 like Mac OS X) AppleWebKit/605.1.15 "
        "(KHTML, like Gecko) Version/16.6 Mobile/15E148 Safari/604.1",
        ("tablet", "iOS", "16.6", "Mobile Safari", "16.6"),
    ),
    (
        "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Mobile Safari/537.36",
        ("mobile", "Android", "14", "Chrome Mobile", "120.0.0"),
    ),
    (
        "Mozilla/5.0 (Linux; Android 13; SM-X700) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36",
        ("tablet", "Android", "13", "Chrome", "120.0.0"),
    ),
]


@pytest.mark.parametrize("raw,expected", CASES)
def test_parses_common_browsers(raw, expected):
    info = parse_user_agent(raw, source="header")
    got = (info.device_type, info.os_name, info.os_version, info.browser_name, info.browser_version)
    # Version detail may vary across uap-core releases; family + type must not.
    assert got[0] == expected[0]
    assert got[1] == expected[1]
    assert got[3] == expected[3]
    if expected[2]:
        assert got[2] and got[2].startswith(expected[2].split(".")[0])
    assert got[4] and got[4].startswith(expected[4].split(".")[0])
    assert info.raw == raw
    assert info.source == "header"


IPAD_DESKTOP_SAFARI = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.5 Safari/605.1.15"
)
IPAD_DESKTOP_CHROME = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) CriOS/131.0.6778.73 Mobile/15E148 Safari/604.1"
)
IPAD_CLASSIC = (
    "Mozilla/5.0 (iPad; CPU OS 17_5 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1"
)


def test_ipad_desktop_mode_safari_is_indistinguishable_from_mac():
    """iPadOS Safari desktop mode sends a Mac UA byte-for-byte.

    Telemetry records it as a Mac desktop; that is acceptable because device
    identity (and the single-device lock) uses ``X-Device-Id``, never the UA.
    """
    info = parse_user_agent(IPAD_DESKTOP_SAFARI)
    assert (info.device_type, info.os_name, info.browser_name) == ("desktop", "Mac OS X", "Safari")


def test_ipad_desktop_mode_third_party_browser_is_tablet():
    info = parse_user_agent(IPAD_DESKTOP_CHROME)
    assert info.device_type == "tablet"
    assert info.os_name == "iOS"


def test_classic_ipad_is_tablet():
    info = parse_user_agent(IPAD_CLASSIC)
    assert (info.device_type, info.os_name) == ("tablet", "iOS")


def test_mozilla_prefix_alone_is_not_a_browser():
    info = parse_user_agent("Mozilla/5.0")
    assert info.browser_name != "Mozilla"
    assert info.raw == "Mozilla/5.0"


def test_bot_detected():
    info = parse_user_agent("Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)")
    assert info.device_type == "bot"
    assert info.browser_name == "Googlebot"


@pytest.mark.parametrize("raw", [None, "", "   "])
def test_empty_input_is_all_null(raw):
    assert parse_user_agent(raw) == UserAgentInfo()


def test_garbage_is_other_with_raw_kept():
    info = parse_user_agent("curl-ish/???")
    assert info.device_type == "other"
    assert info.raw == "curl-ish/???"


def test_caps_raw_and_fields():
    raw = "Mozilla/5.0 " + "x" * 5000
    info = parse_user_agent(raw)
    assert len(info.raw) == RAW_UA_MAX
    for value in info.as_columns().values():
        assert value is None or len(value) <= FIELD_MAX


def _req(headers: dict[str, str]):
    return SimpleNamespace(headers=headers)


def test_resolve_prefers_transport_header():
    info = resolve_user_agent(_req({"User-Agent": CASES[0][0], "X-Browser-Info": CASES[4][0]}))
    assert info.source == "header"
    assert info.os_name == "Windows"


def test_resolve_falls_back_to_client_hint():
    info = resolve_user_agent(_req({"X-Browser-Info": CASES[4][0]}))
    assert info.source == "client_hint"
    assert info.device_type == "mobile"


def test_resolve_without_request():
    assert resolve_user_agent(None) == UserAgentInfo()
