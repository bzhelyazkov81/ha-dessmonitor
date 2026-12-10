"""Tests for the optional installation-specific EASUN profile."""

import json

import pytest

from custom_components.dessmonitor import custom_profile

VALID_PROFILE = {
    "cloud_serial": "TEST-CLOUD-SERIAL",
    "local_serial": "TEST-LOCAL-SERIAL",
    "collector_pn": "TEST-COLLECTOR-PN",
}


@pytest.fixture(autouse=True)
def reset_custom_profile():
    """Isolate global profile state and cached data."""
    custom_profile.load_profile.cache_clear()
    custom_profile.activate(custom_profile.CustomProfile())
    yield
    custom_profile.load_profile.cache_clear()
    custom_profile.activate(custom_profile.CustomProfile())


def test_valid_profile(tmp_path):
    path = tmp_path / "dessmonitor_profiles.json"
    path.write_text(json.dumps(VALID_PROFILE), encoding="utf-8")

    profile = custom_profile.load_profile(str(path))

    assert profile.cloud_serial == VALID_PROFILE["cloud_serial"]
    assert profile.local_serial == VALID_PROFILE["local_serial"]
    assert profile.collector_pn == VALID_PROFILE["collector_pn"]


def test_missing_profile(tmp_path):
    path = tmp_path / "missing.json"

    profile = custom_profile.load_profile(str(path))

    assert profile == custom_profile.CustomProfile()


def test_invalid_json(tmp_path):
    path = tmp_path / "profile.json"
    path.write_text("{invalid json", encoding="utf-8")

    with pytest.raises(ValueError):
        custom_profile.load_profile(str(path))


@pytest.mark.parametrize(
    "payload",
    [
        {},
        [],
        None,
        "invalid",
        {"cloud_serial": "TEST"},
        {**VALID_PROFILE, "unexpected": "value"},
    ],
)
def test_invalid_profile_keys(tmp_path, payload):
    path = tmp_path / "profile.json"
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match="profile keys"):
        custom_profile.load_profile(str(path))


@pytest.mark.parametrize(
    "key",
    ["cloud_serial", "local_serial", "collector_pn"],
)
@pytest.mark.parametrize(
    "value",
    ["", " ", " TEST", "TEST ", 12345, None, True, []],
)
def test_invalid_profile_identity(tmp_path, key, value):
    path = tmp_path / "profile.json"
    payload = {**VALID_PROFILE, key: value}
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match="profile identity"):
        custom_profile.load_profile(str(path))


def test_activate_profile():
    profile = custom_profile.CustomProfile(**VALID_PROFILE)
    custom_profile.activate(profile)

    assert custom_profile.CLOUD_SERIAL == VALID_PROFILE["cloud_serial"]
    assert custom_profile.LOCAL_SERIAL == VALID_PROFILE["local_serial"]
    assert custom_profile.COLLECTOR_PN == VALID_PROFILE["collector_pn"]


def test_disable_profile():
    custom_profile.activate(custom_profile.CustomProfile(**VALID_PROFILE))
    custom_profile.activate(custom_profile.CustomProfile())

    assert custom_profile.CLOUD_SERIAL is custom_profile._DISABLED
    assert custom_profile.LOCAL_SERIAL is custom_profile._DISABLED
    assert custom_profile.COLLECTOR_PN is custom_profile._DISABLED

    for identifier in ("", None, "TEST"):
        assert custom_profile.CLOUD_SERIAL != identifier
        assert custom_profile.LOCAL_SERIAL != identifier
        assert custom_profile.COLLECTOR_PN != identifier


def test_profile_cache(tmp_path):
    path = tmp_path / "profile.json"
    path.write_text(json.dumps(VALID_PROFILE), encoding="utf-8")

    first = custom_profile.load_profile(str(path))

    changed = {**VALID_PROFILE, "cloud_serial": "CHANGED"}
    path.write_text(json.dumps(changed), encoding="utf-8")

    assert custom_profile.load_profile(str(path)) is first

    custom_profile.load_profile.cache_clear()

    second = custom_profile.load_profile(str(path))
    assert second.cloud_serial == "CHANGED"
