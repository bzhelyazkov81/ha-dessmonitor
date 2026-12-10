"""Optional installation-specific EASUN identity, loaded once per HA process."""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path


@dataclass(frozen=True)
class CustomProfile:
    cloud_serial: str | None = None
    local_serial: str | None = None
    collector_pn: str | None = None


# A non-string sentinel cannot match a missing or real device identifier.
_DISABLED = object()
CLOUD_SERIAL = LOCAL_SERIAL = COLLECTOR_PN = _DISABLED


@lru_cache(maxsize=1)
def load_profile(path: str) -> CustomProfile:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return CustomProfile()
    keys = ("cloud_serial", "local_serial", "collector_pn")
    if not isinstance(raw, dict) or set(raw) != set(keys):
        raise ValueError("Invalid DessMonitor custom profile keys")
    if any(
        not isinstance(raw[k], str) or not raw[k] or raw[k] != raw[k].strip()
        for k in keys
    ):
        raise ValueError("Invalid DessMonitor custom profile identity")
    return CustomProfile(**raw)


def activate(profile: CustomProfile) -> None:
    global CLOUD_SERIAL, LOCAL_SERIAL, COLLECTOR_PN
    CLOUD_SERIAL = profile.cloud_serial or _DISABLED
    LOCAL_SERIAL = profile.local_serial or _DISABLED
    COLLECTOR_PN = profile.collector_pn or _DISABLED
