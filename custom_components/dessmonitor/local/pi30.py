"""PI30 identification and 17/21/24-field status decoding."""

from __future__ import annotations

import re
from typing import Any

from .diagnostics import record_query
from .discovery import (
    DiscoveredInverter,
    DiscoveryError,
    DiscoveryResult,
    SendCommand,
    ascii_routes,
    device_code_candidates,
    inverter_addresses,
)
from .profile import CommandNotSupported
from .protocol import MAX_FRAME_SIZE, ProtocolError, build_pi30_poll, parse_p17_response

_STATUS_FIELDS = (
    ("Grid Voltage", 300),
    ("Grid Frequency", 70),
    ("Output Voltage", 300),
    ("Output Frequency", 70),
    ("Output Apparent Power", 150_000),
    ("Output Active Power", 150_000),
    ("Load Percent", 300),
    ("BUS Voltage", 1500),
    ("Battery Voltage", 1000),
    ("Battery Charging Current", 1000),
    ("State of Charge", 100),
    ("Inverter Heat Sink Temperature", 200),
    ("PV Charging Current", 1000),
    ("PV Voltage", 1500),
    ("Battery Voltage from SCC", 1000),
    ("Battery Discharge Current", 1000),
)
_MODES = {
    "P": "Power On",
    "S": "Standby",
    "L": "Line",
    "B": "Battery",
    "F": "Fault",
    "H": "Power Saving",
}


def _number(value: str, maximum: float) -> float:
    if re.fullmatch(r"[0-9]{1,8}(?:\.[0-9]{1,3})?", value) is None:
        raise ProtocolError("PI30 numeric field has an invalid format")
    number = float(value)
    if number > maximum:
        raise ProtocolError("PI30 numeric field is outside its supported range")
    return number


def parse_pi30_response(command: str, frame: bytes) -> dict[str, Any]:
    """Validate the envelope, checksum, protocol and supported field layout."""
    if not frame.startswith(b"(") or len(frame) > MAX_FRAME_SIZE:
        raise ProtocolError("PI30 response has an invalid envelope")
    response = parse_p17_response(frame)
    if response.response_type == "N":
        raise CommandNotSupported(command)
    if response.response_type != "D":
        raise ProtocolError("PI30 inquiry returned an acknowledgement")
    data = response.data
    if command == "QPI":
        if data != "PI30":
            raise ProtocolError(
                "unsupported inverter protocol", reason="unsupported_protocol"
            )
        return {"PI": "30"}
    if command == "QPIGS":
        fields = data.split(" ")
        if len(fields) not in (17, 21, 24):
            raise ProtocolError("unsupported PI30 status field count")
        values = {
            title: _number(fields[index], maximum)
            for index, (title, maximum) in enumerate(_STATUS_FIELDS)
        }
        if re.fullmatch(r"[01]{8}", fields[16]) is None:
            raise ProtocolError("invalid PI30 status flags")
        if len(fields) in (21, 24):
            _number(fields[17], 255)
            _number(fields[18], 255)
            values["PV Charge Power"] = _number(fields[19], 150_000)
            if re.fullmatch(r"[01]{3}", fields[20]) is None:
                raise ProtocolError("invalid PI30 extended status flags")
        if len(fields) == 24:
            for index, pattern in (
                (21, r"[0-9]"),
                (22, r"[0-9]{2}"),
                (23, r"[0-9]{4}"),
            ):
                if re.fullmatch(pattern, fields[index]) is None:
                    raise ProtocolError("invalid PI30 24-field status extension")
        # The bus and SCC battery readings have no canonical sensor here.
        values.pop("BUS Voltage")
        values.pop("Battery Voltage from SCC")
        return values
    if command == "QMOD":
        if data not in _MODES:
            raise ProtocolError("unsupported PI30 operating mode")
        return {"Operating mode": _MODES[data]}
    if command == "QID":
        if re.fullmatch(r"[A-Za-z0-9]{14}", data) is None:
            raise ProtocolError("unsupported PI30 serial number format")
        return {"ID": data if data != "0" * 14 else ""}
    if command == "QVFW":
        if re.fullmatch(r"VERFW:[0-9A-F]{5}\.[0-9A-F]{2}", data) is None:
            raise ProtocolError("unsupported PI30 firmware format")
        return {"VFW": data.removeprefix("VERFW:")}
    if command == "QPIRI":
        fields = data.split(" ")
        if not 21 <= len(fields) <= 28:
            raise ProtocolError("unsupported PI30 ratings field count")
        return {
            "rated_grid_voltage": _number(fields[0], 300),
            "rated_grid_current": _number(fields[1], 1000),
            "rated_output_voltage": _number(fields[2], 300),
            "rated_output_frequency": _number(fields[3], 70),
            "rated_output_current": _number(fields[4], 1000),
            "rated_apparent_power": _number(fields[5], 150000),
            "battery_recharge_voltage": _number(fields[8], 1000),
            "battery_under_voltage": _number(fields[9], 1000),
            "battery_bulk_voltage": _number(fields[10], 1000),
            "battery_float_voltage": _number(fields[11], 1000),
            "battery_type_code": int(fields[12]),
            "ac_input_range_code": int(fields[15]),
            "rated_output_power": _number(fields[6], 150_000),
            "rated_battery_voltage": _number(fields[7], 1000),
            "output_source_priority": int(fields[16]),
            "charging_source_priority": int(fields[17]),
            "maximum_charging_current": _number(fields[14], 1000),
            "maximum_ac_charging_current": _number(fields[13], 1000),
        }
    if command == "QPIGS2":
        fields = data.split()
        if len(fields) != 3:
            raise ProtocolError("invalid QPIGS2 field count")
        return {
            "PV2 Charger Current": _number(fields[0], 1000),
            "PV2 Voltage": _number(fields[1], 2000),
            "PV2 Charger Power": _number(fields[2], 150000),
        }
    if command in ("QET", "QLT"):
        raw = data.strip()
        if not raw.isascii() or not raw.isdigit() or len(raw) > 12:
            raise ProtocolError("invalid PI30 energy counter")
        key = "energyTotal" if command == "QET" else "Accumulated Load Power"
        return {key: int(raw) / 1000.0}
    if command in ("QMCHGCR", "QMUCHGCR"):
        fields = data.strip().split()
        if not fields or len(fields) > 64:
            raise ProtocolError("invalid charging current list")
        if any(re.fullmatch(r"[0-9]{1,3}", field) is None for field in fields):
            raise ProtocolError("invalid charging current value")
        currents = [int(field) for field in fields]
        key = (
            "allowed_charging_currents"
            if command == "QMCHGCR"
            else "allowed_ac_charging_currents"
        )
        return {key: ", ".join(str(value) for value in currents)}
    if command == "QDI":
        raw = data.strip()
        fields = raw.split()
        if len(fields) != 26:
            raise ProtocolError("invalid QDI field count")
        if any(re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", field) is None for field in fields):
            raise ProtocolError("invalid QDI value")
        return {"factory_default_settings": raw}
    if command == "QBEQI":
        raw = data.strip()
        fields = raw.split()
        if len(fields) != 10:
            raise ProtocolError("invalid QBEQI field count")
        if any(re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", field) is None for field in fields):
            raise ProtocolError("invalid QBEQI value")
        return {"equalization_settings": raw}
    if command == "QFLAG":
        flags = data.strip()
        match = re.fullmatch(r"E([a-z]*)D([a-z]*)", flags)
        if match is None:
            raise ProtocolError("invalid QFLAG response")
        enabled, disabled = match.groups()
        if len(set(enabled + disabled)) != len(enabled + disabled):
            raise ProtocolError("duplicate QFLAG flags")
        return {
            "feature_flags": flags,
            "features_enabled": enabled,
            "features_disabled": disabled,
        }
    if command == "QPIWS":
        bits = data.strip()
        if re.fullmatch(r"[01]{36}", bits) is None:
            raise ProtocolError("invalid QPIWS warning status")
        return {"warning_status_bits": bits}
    if command in ("QVFW2", "QDI"):
        return {"raw_data": data}
    if command in (
        "QED20261208",
        "QEM202612",
        "QEY2026",
        "QLD20261208",
        "QLM202612",
        "QLY2026",
    ):
        return {"raw_data": data}
    raise ProtocolError("unsupported PI30 read-only command")


async def query_pi30(
    send: SendCommand,
    device_code: int,
    collector_address: int,
    device_address: int,
    command: str,
) -> dict[str, Any]:
    """Record payload-free evidence for a single allowed inquiry."""
    payload = build_pi30_poll(command)
    with record_query(
        "pi30", command, device_code, collector_address, device_address
    ) as attempt:
        raw = await send(payload, device_code, collector_address)
        if command in ("QPIGS", "QPIRI"):
            import logging

            logging.getLogger(__name__).debug(
                "%s RAW: %r | HEX: %s", command, raw, raw.hex()
            )
        attempt.response_bytes = len(raw)
        if not raw:
            raise ProtocolError(
                "collector returned an empty inverter response", reason="empty_response"
            )
        try:
            return parse_pi30_response(command, raw)
        except ProtocolError as err:
            import logging

            logging.getLogger(__name__).error("PI30 PARSE ERROR: %s: %s", command, err)
            raise


async def discover_pi30(
    send: SendCommand,
    *,
    collector_product_number: str,
    configured_device_code: int = 0,
    reported_device_code: int = 0,
    max_address: int = 16,
    device_address: int = 0,
) -> DiscoveryResult:
    """Require both PI30 identification and usable status on the same route."""
    addresses = inverter_addresses(device_address, max_address)
    first = addresses.start
    codes = device_code_candidates(configured_device_code, reported_device_code)
    initial: dict[str, Any] = {}
    selected: tuple[int, int] | None = None
    for code, route in ascii_routes(codes, first, explicit=bool(device_address)):
        try:
            await query_pi30(send, code, route, first, "QPI")
            initial = await query_pi30(send, code, route, first, "QPIGS")
        except (TimeoutError, ProtocolError):
            continue
        selected = (code, route)
        break
    if selected is None:
        raise DiscoveryError(
            "no PI30 inverter returned valid identification and status"
        )

    code, selected_route = selected
    if selected_route == 255:
        addresses = range(first, first + 1)
    devices: list[DiscoveredInverter] = []
    seen: set[str] = set()
    for address in addresses:
        route = 255 if selected_route == 255 else address
        values = initial
        if address != first:
            try:
                await query_pi30(send, code, route, address, "QPI")
                values = await query_pi30(send, code, route, address, "QPIGS")
            except (TimeoutError, ProtocolError):
                break
        metadata: dict[str, Any] = {"PI": "30"}
        for command in ("QID", "QVFW", "QPIRI"):
            try:
                metadata.update(await query_pi30(send, code, route, address, command))
            except (TimeoutError, ProtocolError):
                continue
        serial = str(metadata.get("ID", ""))
        if serial and serial in seen:
            break
        if serial:
            seen.add(serial)
        devices.append(
            DiscoveredInverter(
                address=address,
                collector_address=route,
                serial=serial or f"{collector_product_number}-{address}",
                metadata=metadata,
                values=values,
            )
        )
        if not serial:
            break
    return DiscoveryResult(code, tuple(devices))


async def write_pi30(
    send: SendCommand,
    device_code: int,
    collector_address: int,
    device_address: int,
    command: str,
) -> None:
    """Send an allowed PI30 command and require a valid ACK."""
    import logging

    from .protocol import build_pi30_write

    logger = logging.getLogger(__name__)
    payload = build_pi30_write(command)

    with record_query(
        "pi30", command, device_code, collector_address, device_address
    ) as attempt:
        raw = await send(payload, device_code, collector_address)
        attempt.response_bytes = len(raw)

        logger.debug("PI30 WRITE: %s | RESPONSE: %r", command, raw)

        if not raw.startswith(b"(") or len(raw) > MAX_FRAME_SIZE:
            raise ProtocolError("invalid PI30 write response")

        response = parse_p17_response(raw)

        if response.response_type == "N":
            raise ProtocolError("PI30 write rejected: " + command)

        if response.response_type != "A":
            raise ProtocolError("PI30 write did not return ACK")
