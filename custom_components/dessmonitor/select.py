"""Platform for DessMonitor select entities."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, cast

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import DessMonitorDataUpdateCoordinator, custom_profile
from .const import DOMAIN
from .device_support.device_registry import filter_control_options, map_control_field
from .entity_loader import async_setup_dynamic_entities
from .utils import create_device_info

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up DessMonitor select entities based on a config entry."""
    _LOGGER.debug(
        "Setting up DessMonitor select entities for config entry: %s",
        config_entry.entry_id,
    )
    coordinator: DessMonitorDataUpdateCoordinator = hass.data[DOMAIN][
        config_entry.entry_id
    ]
    known_entities: set[str] = set()

    async def _build() -> list[SelectEntity]:
        return await _async_build_select_entities(coordinator, known_entities)

    await async_setup_dynamic_entities(
        hass,
        config_entry,
        coordinator,
        async_add_entities,
        _build,
        task_name="dessmonitor_select_discovery",
        # The API exposes control values one field at a time. Discover them in
        # the background so dozens of reads cannot delay integration startup.
        defer_initial=True,
    )


async def _async_build_select_entities(
    coordinator: DessMonitorDataUpdateCoordinator,
    known_entities: set[str],
) -> list[SelectEntity]:
    """Build cloud-backed selects not already registered by this platform."""

    if not coordinator.data:
        _LOGGER.debug("No coordinator data available; skipping select setup")
        return []

    coordinator_data = cast(dict[str, dict[str, Any]], coordinator.data)
    entities: list[SelectEntity] = []

    for device_sn, raw_device_info in coordinator_data.items():
        device_info = cast(dict[str, Any], raw_device_info)
        device_meta = device_info.get("device", {})
        collector_meta = device_info.get("collector", {})
        pn = collector_meta.get("pn")
        devcode = device_meta.get("devcode")
        devaddr = device_meta.get("devaddr")

        if not pn or devcode is None or devaddr is None:
            continue

        if (
            getattr(coordinator, "is_hybrid", False)
            and device_sn == custom_profile.CLOUD_SERIAL
            and pn == custom_profile.COLLECTOR_PN
        ):
            for key in LOCAL_READ_SELECTS:
                entity_key = f"{device_sn}:{key}"
                if entity_key not in known_entities:
                    entities.append(
                        LocalReadSelect(
                            coordinator, device_sn, device_meta, collector_meta, key
                        )
                    )
                    known_entities.add(entity_key)
            for key in LOCAL_PRIORITY_OPTIONS:
                entity_key = f"{device_sn}:{key}"
                if entity_key not in known_entities:
                    entities.append(
                        LocalPrioritySelect(
                            coordinator, device_sn, device_meta, collector_meta, key
                        )
                    )
                    known_entities.add(entity_key)
            continue

        controls, current_values = await coordinator.async_get_controls_with_values(
            pn, devcode, devaddr, device_sn
        )

        for name, config in controls.items():
            if config.get("type") != "options":
                continue

            param_id = config.get("id")
            options_map = config.get("options", {})

            if not param_id or len(options_map) < 2:
                continue

            friendly_name = map_control_field(devcode, name)
            entity_key = f"{device_sn}:{param_id}"
            if entity_key in known_entities:
                continue

            entities.append(
                DessMonitorSelect(
                    coordinator,
                    device_sn,
                    device_meta,
                    collector_meta,
                    friendly_name,
                    param_id,
                    options_map,
                    current_values.get(param_id),
                )
            )
            known_entities.add(entity_key)

    if entities:
        _LOGGER.info("Adding %d select entities", len(entities))
    return entities


class SelectRefreshQueue:
    """One sequential refresh queue per coordinator, independent of telemetry."""

    def __init__(self) -> None:
        self.entities: list[DessMonitorSelect] = []
        self.timer: asyncio.TimerHandle | None = None
        self.task: asyncio.Task | None = None

    def add(self, entity: DessMonitorSelect) -> None:
        self.entities.append(entity)
        if self.timer is None and self.task is None:
            self._schedule(0)

    def remove(self, entity: DessMonitorSelect) -> None:
        self.entities.remove(entity)
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None
        if self.task is not None:
            # Cancel an in-flight read before its entity leaves HA.
            self.task.cancel()
        elif self.entities:
            self._schedule(300)

    def _schedule(self, delay: float) -> None:
        self.timer = asyncio.get_running_loop().call_later(delay, self._start)

    def _start(self) -> None:
        self.timer = None
        if self.entities:
            self.task = self.entities[0].hass.async_create_task(
                self._run(), "dessmonitor_select_refresh"
            )
            self.task.add_done_callback(self._done)

    def _done(self, task: asyncio.Task) -> None:
        self.task = None
        if self.entities:
            self._schedule(300)

    async def _run(self) -> None:
        for index, entity in enumerate(list(self.entities)):
            if index:
                # Start the pause only after the previous read has finished.
                await asyncio.sleep(2)
            await entity._async_refresh_priority()


class DessMonitorSelect(CoordinatorEntity, SelectEntity):
    """Representation of a DessMonitor select entity."""

    def __init__(
        self,
        coordinator: DessMonitorDataUpdateCoordinator,
        device_sn: str,
        device_meta: dict[str, Any],
        collector_meta: dict[str, Any],
        name: str,
        param_id: str,
        options_map: dict[str, str],
        initial_value: str | None,
    ) -> None:
        """Initialize the select entity."""
        super().__init__(coordinator)
        self._device_sn = device_sn
        self._device_meta = device_meta
        self._collector_meta = collector_meta
        self._param_name = name
        self._param_id = param_id

        self._all_options = dict(options_map)
        self._current_value = initial_value
        self._options_error: str | None = None
        self._control_io_lock = asyncio.Lock()
        self._priority_diagnostics = {
            "priority_patch": "2.5.0-all-selects-3",
            "priority_control_name": name,
            "priority_control_id": param_id,
            "priority_refresh_status": "not_started",
            "priority_refresh_attempts": 0,
        }

        # Initialize identity
        device_alias = device_meta.get("alias", "DessMonitor")
        self._attr_name = f"{device_alias} {name}"
        unique_suffix = name.lower().replace(" ", "_").replace("-", "_")
        self._attr_unique_id = f"{device_sn}_{unique_suffix}"
        self._attr_device_info = create_device_info(
            device_sn, device_meta, collector_meta
        )
        self._attr_entity_category = EntityCategory.CONFIG

        self._refresh_options()

    async def async_added_to_hass(self) -> None:
        """Join the shared queue for externally changed control values."""
        await super().async_added_to_hass()
        queue = getattr(self.coordinator, "_select_refresh_queue", None)
        if queue is None:
            queue = SelectRefreshQueue()
            self.coordinator._select_refresh_queue = queue
        queue.add(self)
        self.async_on_remove(lambda: queue.remove(self))
        self._priority_diagnostics["priority_refresh_status"] = "queued"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose read diagnostics without credentials or device identifiers."""
        return dict(self._priority_diagnostics)

    async def _async_refresh_priority(self, _now=None) -> None:
        """Read without writing; preserve the last value on a failed read."""
        if self._control_io_lock.locked():
            self._priority_diagnostics["priority_refresh_status"] = "busy"
            self.async_write_ha_state()
            return
        async with self._control_io_lock:
            coordinator = cast(DessMonitorDataUpdateCoordinator, self.coordinator)
            self._priority_diagnostics["priority_refresh_attempts"] += 1
            self._priority_diagnostics["priority_last_attempt"] = datetime.now(
                timezone.utc
            ).isoformat()
            self._priority_diagnostics["priority_refresh_status"] = "reading"
            self._priority_diagnostics.pop("priority_refresh_error", None)
            self.async_write_ha_state()
            try:
                result = await coordinator.api.get_device_control_value(
                    self._collector_meta["pn"],
                    self._device_meta["devcode"],
                    self._device_meta["devaddr"],
                    self._device_sn,
                    self._param_id,
                )
                value = result.get("val")
                if value is None:
                    self._priority_diagnostics["priority_refresh_status"] = (
                        "missing_value"
                    )
                    return
                value = str(value)
                if (
                    value not in self._all_options
                    and value not in self._all_options.values()
                ):
                    self._priority_diagnostics["priority_refresh_status"] = (
                        "unknown_value"
                    )
                    _LOGGER.debug("Ignoring unknown control value")
                    return
                self._current_value = value
                coordinator.ctrl_value_cache.setdefault(self._device_sn, {})[
                    self._param_id
                ] = value
                self._refresh_options()
                self._priority_diagnostics["priority_refresh_status"] = "success"
                self._priority_diagnostics["priority_last_read_value"] = value
            except Exception as err:
                code = getattr(err, "code", None)
                error = type(err).__name__
                if isinstance(code, int):
                    error += f" (code={code})"
                self._priority_diagnostics["priority_refresh_status"] = "error"
                self._priority_diagnostics["priority_refresh_error"] = error
                _LOGGER.warning(
                    "Control refresh failed: control=%s, id=%s, error=%s",
                    self._param_name,
                    self._param_id,
                    error,
                )
            finally:
                self.async_write_ha_state()

    @property
    def available(self) -> bool:
        """Keep a control unavailable until its options can be safely determined."""
        return super().available and bool(self._attr_options)

    def _refresh_options(self) -> None:
        coordinator = cast(DessMonitorDataUpdateCoordinator, self.coordinator)
        device_info = coordinator.data.get(self._device_sn, {})
        devcode = self._device_meta["devcode"]
        try:
            options = filter_control_options(
                devcode, self._param_id, self._all_options, device_info.get("data", [])
            )
        except ValueError as err:
            reason = str(err)
            if reason != self._options_error:
                _LOGGER.warning(
                    "Control %s for devcode %s is unavailable: %s",
                    self._param_id,
                    devcode,
                    reason,
                )
            self._options_error = reason
            options = {}
        else:
            self._options_error = None
        self._option_to_value = {label: key for key, label in options.items()}
        self._attr_options = list(options.values())
        self._attr_current_option = None
        if self._current_value is not None:
            self._attr_current_option = (
                self._current_value
                if self._current_value in self._attr_options
                else options.get(str(self._current_value))
            )

    @callback
    def _handle_coordinator_update(self) -> None:
        """Reevaluate options when rated metadata arrives or changes."""
        self._refresh_options()
        super()._handle_coordinator_update()

    async def async_select_option(self, option: str) -> None:
        """Serialize writes with reads so a stale response cannot undo a write."""
        async with self._control_io_lock:
            await self._async_select_option_locked(option)

    async def _async_select_option_locked(self, option: str) -> None:
        """Change the selected option."""
        coordinator = cast(DessMonitorDataUpdateCoordinator, self.coordinator)
        # A service call may arrive before the latest coordinator notification.
        self._refresh_options()
        api_value = self._option_to_value.get(option)
        if api_value is None:
            raise ValueError(f"Invalid option: {option}")

        _LOGGER.debug(
            "Setting %s to %s (API: %s)", self._attr_unique_id, option, api_value
        )

        device = coordinator.data.get(self._device_sn, {}).get("device", {})
        collector = coordinator.data.get(self._device_sn, {}).get("collector", {})

        try:
            await coordinator.api.set_device_control_value(
                pn=collector.get("pn"),
                devcode=device.get("devcode"),
                devaddr=device.get("devaddr"),
                sn=self._device_sn,
                param_id=self._param_id,
                value=api_value,
            )
            self._current_value = option
            self._attr_current_option = option
            if self._device_sn in coordinator.ctrl_value_cache:
                coordinator.ctrl_value_cache[self._device_sn][self._param_id] = option
            self.async_write_ha_state()
        except Exception as err:
            _LOGGER.error("Failed to set option for %s: %s", self._attr_unique_id, err)
            raise


LOCAL_PRIORITY_OPTIONS = {
    "output_source_priority": {
        0: "Utility Solar Bat",
        1: "Solar Utility Bat",
        2: "Solar Bat Utility",
    },
    "charging_source_priority": {
        0: "Utility First",
        1: "Solar First",
        2: "Solar + Utility",
        3: "Only Solar Charging Permitted",
    },
}


class LocalPrioritySelect(CoordinatorEntity, SelectEntity):

    def __init__(self, coordinator, device_sn, device_meta, collector_meta, key):
        super().__init__(coordinator)
        self._device_sn = device_sn
        self._key = key
        self._mapping = LOCAL_PRIORITY_OPTIONS[key]
        self._attr_unique_id = f"{device_sn}_{key}"
        self._attr_name = (
            device_meta.get("alias", "DessMonitor")
            + " "
            + key.replace("_", " ").title()
        )
        self._attr_options = list(self._mapping.values())
        self._attr_entity_category = EntityCategory.CONFIG
        self._attr_device_info = create_device_info(
            device_sn, device_meta, collector_meta
        )

    @property
    def _settings(self):
        return (
            (self.coordinator.data or {})
            .get(self._device_sn, {})
            .get("local_settings", {})
        )

    @property
    def available(self):
        age = datetime.now(timezone.utc).timestamp() - self._settings.get(
            "settings_updated_at", 0
        )
        return (
            super().available
            and 0 <= age <= 90
            and self._settings.get(self._key) in self._mapping
        )

    @property
    def current_option(self):
        if not self.available:
            return None
        return self._mapping.get(self._settings.get(self._key))

    @property
    def extra_state_attributes(self):
        return {
            "data_source": "Local PI30",
            "write_enabled": True,
            "settings_updated_at": self._settings.get("settings_updated_at"),
        }

    async def async_select_option(self, option):
        if not self.available:
            raise ValueError("Local inverter settings unavailable")
        allowed = {
            "charging_source_priority": {
                "Solar + Utility": 2,
                "Only Solar Charging Permitted": 3,
            },
            "output_source_priority": {
                "Utility Solar Bat": 0,
                "Solar Bat Utility": 2,
            },
        }

        options = allowed.get(self._key, {})

        if option not in options:
            raise ValueError("Priority not enabled for local control")

        await self.coordinator.async_set_local_priority(
            self._device_sn, self._key, options[option]
        )


# Restore original select entities using local QPIRI data.
LOCAL_READ_SELECTS = {
    "ac_input_range": (
        "ac_input_range_code",
        {0: "Appliance", 1: "UPS"},
    ),
    "output_voltage": (
        "rated_output_voltage",
        {v: str(float(v)) for v in (220, 230, 240)},
    ),
    "output_frequency": (
        "rated_output_frequency",
        {v: str(float(v)) for v in (50, 60)},
    ),
    "max._charging_current": (
        "maximum_charging_current",
        {v: str(float(v)) for v in range(10, 151, 10)},
    ),
    "max._ac_charging_current": (
        "maximum_ac_charging_current",
        {v: str(float(v)) for v in (2, *range(10, 151, 10))},
    ),
}


class LocalReadSelect(CoordinatorEntity, SelectEntity):

    def __init__(self, coordinator, device_sn, device_meta, collector_meta, key):
        super().__init__(coordinator)
        self._device_sn = device_sn
        self._key = key
        self._field, self._mapping = LOCAL_READ_SELECTS[key]

        self._attr_unique_id = f"{device_sn}_{key}"
        self._attr_name = (
            device_meta.get("alias", "DessMonitor")
            + " "
            + key.replace("_", " ").title()
        )
        self._attr_options = list(self._mapping.values())
        self._attr_entity_category = EntityCategory.CONFIG
        self._attr_device_info = create_device_info(
            device_sn, device_meta, collector_meta
        )

    @property
    def _settings(self):
        return (
            (self.coordinator.data or {})
            .get(self._device_sn, {})
            .get("local_settings", {})
        )

    @property
    def available(self):
        age = datetime.now(timezone.utc).timestamp() - self._settings.get(
            "settings_updated_at", 0
        )
        return (
            super().available
            and 0 <= age <= 90
            and self._settings.get(self._field) in self._mapping
        )

    @property
    def current_option(self):
        if not self.available:
            return None
        return self._mapping.get(self._settings.get(self._field))

    @property
    def extra_state_attributes(self):
        return {
            "data_source": "Local PI30",
            "write_enabled": False,
            "settings_updated_at": self._settings.get("settings_updated_at"),
        }

    async def async_select_option(self, option):
        raise ValueError("Local setting is currently read-only")
