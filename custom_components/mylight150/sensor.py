"""Sensors for mylight150 integration."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Literal

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    PERCENTAGE,
    UnitOfApparentPower,
    UnitOfEnergy,
    UnitOfPower,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import (
    CONF_ENERGY_CONSO_FROM_GRID,
    CONF_ENERGY_CONSO_FROM_MSB,
    CONF_ENERGY_CONSO_FROM_SOLAR,
    CONF_ENERGY_CONSUMPTION,
    CONF_ENERGY_OPTION_EVCHARGER,
    CONF_ENERGY_OPTION_HEATPUMP,
    CONF_ENERGY_OPTION_WATERHEATER,
    CONF_ENERGY_PROD_FROM_SOLAR,
    CONF_ENERGY_PROD_TO_GRID,
    CONF_ENERGY_PROD_TO_MSB,
    CONF_MB_AUTONOMY,
    CONF_MB_ENERGY_CHARGE,
    CONF_MB_ENERGY_CONSO_FROM_GRID,
    CONF_MB_ENERGY_DISCHARGE,
    CONF_MB_LAST_UPDATE,
    CONF_MONEY_POT,
    CONF_MONEY_POT_EVCHARGER,
    CONF_MONEY_POT_HEATPUMP,
    CONF_MONEY_POT_WATERHEATER,
    CONF_OPTION_EVCHARGER,
    CONF_OPTION_HEATPUMP,
    CONF_OPTION_MB,
    CONF_OPTION_MBWE,
    CONF_OPTION_MSB,
    CONF_OPTION_MSP,
    CONF_OPTION_PRICING_BASE,
    CONF_OPTION_PRICING_HPHC,
    CONF_OPTION_WATERHEATER,
    CONF_PRICING_BASE,
    CONF_PRICING_CURRENT,
    CONF_PRICING_MODE,
    CONF_PRICING_OFFPEAK,
    CONF_PRICING_PEAK,
    CONF_PRICING_TYPE,
    CONF_SUBSCRIPTION_POWER,
    DEFAULT_PRICING_BASE,
    DEFAULT_PRICING_OFFPEAK,
    DEFAULT_PRICING_PEAK,
    DEFAULT_PRICING_TYPE,
    DOMAIN,
    EVCHARGER_CHARGING_CONSUMPTION,
    EVCHARGER_CHARGING_COST,
    EVCHARGER_CHARGING_MONEYPOT,
    EVCHARGER_CHARGING_TYPE,
    EVCHARGER_STATE,
)
from .coordinator import Mylight150Coordinator
from .entity import build_device_info, build_modeled_device_info

_LOGGER = logging.getLogger(__name__)


# Sensors descriptions
@dataclass(frozen=True, kw_only=True)
class Mylight150SensorEntityDescription(SensorEntityDescription):
    """SensorEntityDescription extended with coordinator data_key."""

    # Account options required for this sensor to be created. If empty, the sensor is always created.
    required_options: tuple[tuple[str, bool], ...] = ()
    # "any" : sensor is created if at least one of the required options is active; "all" : only if all are active
    required_mode: Literal["all", "any"] = "all"


def on(key: str) -> tuple[str, bool]:
    return (key, True)


def off(key: str) -> tuple[str, bool]:
    return (key, False)


# List all sensors
SENSORS: tuple[Mylight150SensorEntityDescription, ...] = (
    # Pricing sensors
    Mylight150SensorEntityDescription(
        key=CONF_PRICING_BASE,
        has_entity_name=True,
        translation_key=CONF_PRICING_BASE,
        native_unit_of_measurement="€/kWh",
        suggested_display_precision=4,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:currency-eur",
        required_options=(on(CONF_OPTION_PRICING_BASE),),
    ),
    Mylight150SensorEntityDescription(
        key=CONF_PRICING_OFFPEAK,
        has_entity_name=True,
        translation_key=CONF_PRICING_OFFPEAK,
        native_unit_of_measurement="€/kWh",
        suggested_display_precision=4,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:currency-eur",
        required_options=(on(CONF_OPTION_PRICING_HPHC),),
    ),
    Mylight150SensorEntityDescription(
        key=CONF_PRICING_PEAK,
        has_entity_name=True,
        translation_key=CONF_PRICING_PEAK,
        native_unit_of_measurement="€/kWh",
        suggested_display_precision=4,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:currency-eur",
        required_options=(on(CONF_OPTION_PRICING_HPHC),),
    ),
    Mylight150SensorEntityDescription(
        key=CONF_SUBSCRIPTION_POWER,
        has_entity_name=True,
        translation_key=CONF_SUBSCRIPTION_POWER,
        native_unit_of_measurement=UnitOfApparentPower.KILO_VOLT_AMPERE,
        suggested_display_precision=0,
        device_class=SensorDeviceClass.APPARENT_POWER,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:flash",
        required_mode="any",
    ),
    # MySmartBattery (virtual battery) sensors
    Mylight150SensorEntityDescription(
        key="solar_production",
        has_entity_name=True,
        translation_key="solar_production",
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:solar-power",
        required_options=(on(CONF_OPTION_MSB), on(CONF_OPTION_MBWE)),
        required_mode="any",
    ),
    Mylight150SensorEntityDescription(
        key="grid",
        has_entity_name=True,
        translation_key="grid",
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:transmission-tower",
        required_options=(on(CONF_OPTION_MSB), on(CONF_OPTION_MBWE)),
        required_mode="any",
    ),
    Mylight150SensorEntityDescription(
        key="load",
        has_entity_name=True,
        translation_key="load",
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:home-lightning-bolt",
        required_options=(on(CONF_OPTION_MSB), on(CONF_OPTION_MBWE)),
        required_mode="any",
    ),
    Mylight150SensorEntityDescription(
        key="msb_state",
        has_entity_name=True,
        translation_key="msb_state",
        icon="mdi:battery-sync",
        required_options=(on(CONF_OPTION_MSB), on(CONF_OPTION_MBWE)),
        required_mode="any",
    ),
    Mylight150SensorEntityDescription(
        key="msb_power",
        has_entity_name=True,
        translation_key="msb_power",
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:battery-charging",
        required_options=(on(CONF_OPTION_MSB), on(CONF_OPTION_MBWE)),
        required_mode="any",
    ),
    Mylight150SensorEntityDescription(
        key="msb_autonomy",
        has_entity_name=True,
        translation_key="msb_autonomy",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=1,
        device_class=SensorDeviceClass.ENERGY_STORAGE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:battery",
        required_options=(on(CONF_OPTION_MSB), on(CONF_OPTION_MBWE)),
        required_mode="any",
    ),
    Mylight150SensorEntityDescription(
        key="msb_capacity",
        has_entity_name=True,
        translation_key="msb_capacity",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=0,
        device_class=SensorDeviceClass.ENERGY_STORAGE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:home-battery",
        required_options=(on(CONF_OPTION_MSB), on(CONF_OPTION_MBWE)),
        required_mode="any",
    ),
    Mylight150SensorEntityDescription(
        key="msb_level",
        has_entity_name=True,
        translation_key="msb_level",
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=1,
        device_class=SensorDeviceClass.BATTERY,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:battery",
        required_options=(on(CONF_OPTION_MSB), on(CONF_OPTION_MBWE)),
        required_mode="any",
    ),
    # Total energy sensors (kWh)
    Mylight150SensorEntityDescription(
        key=CONF_ENERGY_PROD_FROM_SOLAR,
        has_entity_name=True,
        translation_key=CONF_ENERGY_PROD_FROM_SOLAR,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        icon="mdi:solar-power",
        required_options=(on(CONF_OPTION_MSB), on(CONF_OPTION_MBWE)),
        required_mode="any",
    ),
    Mylight150SensorEntityDescription(
        key=CONF_ENERGY_PROD_TO_MSB,
        has_entity_name=True,
        translation_key=CONF_ENERGY_PROD_TO_MSB,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        icon="mdi:battery-arrow-up",
        required_options=(on(CONF_OPTION_MSB), on(CONF_OPTION_MBWE)),
        required_mode="any",
    ),
    Mylight150SensorEntityDescription(
        key=CONF_ENERGY_PROD_TO_GRID,
        has_entity_name=True,
        translation_key=CONF_ENERGY_PROD_TO_GRID,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        icon="mdi:transmission-tower-import",
        required_options=(on(CONF_OPTION_MSB), on(CONF_OPTION_MBWE)),
        required_mode="any",
    ),
    Mylight150SensorEntityDescription(
        key=CONF_ENERGY_CONSUMPTION,
        has_entity_name=True,
        translation_key=CONF_ENERGY_CONSUMPTION,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        icon="mdi:home-lightning-bolt",
        required_options=(on(CONF_OPTION_MSB), on(CONF_OPTION_MBWE)),
        required_mode="any",
    ),
    Mylight150SensorEntityDescription(
        key=CONF_ENERGY_CONSO_FROM_SOLAR,
        has_entity_name=True,
        translation_key=CONF_ENERGY_CONSO_FROM_SOLAR,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        icon="mdi:solar-power-variant",
        required_options=(on(CONF_OPTION_MSB), on(CONF_OPTION_MBWE)),
        required_mode="any",
    ),
    Mylight150SensorEntityDescription(
        key=CONF_ENERGY_CONSO_FROM_MSB,
        has_entity_name=True,
        translation_key=CONF_ENERGY_CONSO_FROM_MSB,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        icon="mdi:battery-arrow-down",
        required_options=(on(CONF_OPTION_MSB), on(CONF_OPTION_MBWE)),
        required_mode="any",
    ),
    Mylight150SensorEntityDescription(
        key=CONF_ENERGY_CONSO_FROM_GRID,
        has_entity_name=True,
        translation_key=CONF_ENERGY_CONSO_FROM_GRID,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        icon="mdi:transmission-tower-export",
        required_options=(on(CONF_OPTION_MSB), on(CONF_OPTION_MBWE)),
        required_mode="any",
    ),
    # MyBattery (virtual battery) sensors
    Mylight150SensorEntityDescription(
        key=CONF_MB_LAST_UPDATE,
        has_entity_name=True,
        translation_key=CONF_MB_LAST_UPDATE,
        device_class=SensorDeviceClass.DATE,
        icon="mdi:calendar-clock",
        required_options=(on(CONF_OPTION_MB), off(CONF_OPTION_MBWE)),
    ),
    Mylight150SensorEntityDescription(
        key=CONF_MB_AUTONOMY,
        has_entity_name=True,
        translation_key=CONF_MB_AUTONOMY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=0,
        device_class=SensorDeviceClass.ENERGY_STORAGE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:battery",
        required_options=(on(CONF_OPTION_MB), off(CONF_OPTION_MBWE)),
    ),
    Mylight150SensorEntityDescription(
        key=CONF_MB_ENERGY_CHARGE,
        has_entity_name=True,
        translation_key=CONF_MB_ENERGY_CHARGE,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=0,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        icon="mdi:battery-arrow-up",
        required_options=(on(CONF_OPTION_MB), off(CONF_OPTION_MBWE)),
    ),
    Mylight150SensorEntityDescription(
        key=CONF_MB_ENERGY_CONSO_FROM_GRID,
        has_entity_name=True,
        translation_key=CONF_MB_ENERGY_CONSO_FROM_GRID,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=0,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        icon="mdi:transmission-tower-export",
        required_options=(on(CONF_OPTION_MB), off(CONF_OPTION_MBWE)),
    ),
    Mylight150SensorEntityDescription(
        key=CONF_MB_ENERGY_DISCHARGE,
        has_entity_name=True,
        translation_key=CONF_MB_ENERGY_DISCHARGE,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=0,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        icon="mdi:battery-arrow-down",
        required_options=(on(CONF_OPTION_MB), off(CONF_OPTION_MBWE)),
    ),
    # MySmartPilot equipments sensors
    Mylight150SensorEntityDescription(
        key="heatPump_mode",
        has_entity_name=True,
        translation_key="heatpump_mode",
        icon="mdi:heating-coil",
        required_options=(on(CONF_OPTION_HEATPUMP),),
    ),
    Mylight150SensorEntityDescription(
        key="waterHeater_mode",
        has_entity_name=True,
        translation_key="waterheater_mode",
        icon="mdi:water-boiler",
        required_options=(on(CONF_OPTION_WATERHEATER),),
    ),
    Mylight150SensorEntityDescription(
        key=EVCHARGER_STATE,
        has_entity_name=True,
        translation_key=EVCHARGER_STATE,
        icon="mdi:car-electric",
        required_options=(on(CONF_OPTION_EVCHARGER),),
    ),
    Mylight150SensorEntityDescription(
        key=EVCHARGER_CHARGING_TYPE,
        has_entity_name=True,
        translation_key=EVCHARGER_CHARGING_TYPE,
        icon="mdi:ev-plug-type1",
        required_options=(on(CONF_OPTION_EVCHARGER),),
    ),
    Mylight150SensorEntityDescription(
        key=EVCHARGER_CHARGING_CONSUMPTION,
        has_entity_name=True,
        translation_key=EVCHARGER_CHARGING_CONSUMPTION,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL,
        icon="mdi:ev-station",
        required_options=(on(CONF_OPTION_EVCHARGER),),
    ),
    Mylight150SensorEntityDescription(
        key=EVCHARGER_CHARGING_COST,
        has_entity_name=True,
        translation_key=EVCHARGER_CHARGING_COST,
        native_unit_of_measurement="€",
        suggested_display_precision=2,
        device_class=SensorDeviceClass.MONETARY,
        state_class=SensorStateClass.TOTAL,
        icon="mdi:cash",
        required_options=(on(CONF_OPTION_EVCHARGER),),
    ),
    Mylight150SensorEntityDescription(
        key=EVCHARGER_CHARGING_MONEYPOT,
        has_entity_name=True,
        translation_key=EVCHARGER_CHARGING_MONEYPOT,
        native_unit_of_measurement="€",
        suggested_display_precision=2,
        device_class=SensorDeviceClass.MONETARY,
        state_class=SensorStateClass.TOTAL,
        icon="mdi:piggy-bank",
        required_options=(on(CONF_OPTION_EVCHARGER),),
    ),
    Mylight150SensorEntityDescription(
        key=CONF_ENERGY_OPTION_EVCHARGER,
        has_entity_name=True,
        translation_key=CONF_ENERGY_OPTION_EVCHARGER,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        icon="mdi:transmission-tower-export",
        required_options=(on(CONF_OPTION_EVCHARGER),),
        required_mode="any",
    ),
    Mylight150SensorEntityDescription(
        key=CONF_ENERGY_OPTION_HEATPUMP,
        has_entity_name=True,
        translation_key=CONF_ENERGY_OPTION_HEATPUMP,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        icon="mdi:heating-coil",
        required_options=(on(CONF_OPTION_HEATPUMP),),
        required_mode="any",
    ),
    Mylight150SensorEntityDescription(
        key=CONF_ENERGY_OPTION_WATERHEATER,
        has_entity_name=True,
        translation_key=CONF_ENERGY_OPTION_WATERHEATER,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        icon="mdi:water-boiler",
        required_options=(on(CONF_OPTION_WATERHEATER),),
        required_mode="any",
    ),
    # Money sensors
    Mylight150SensorEntityDescription(
        key=CONF_MONEY_POT,
        has_entity_name=True,
        translation_key=CONF_MONEY_POT,
        native_unit_of_measurement="€",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:piggy-bank",
        required_options=(on(CONF_OPTION_MSP),),
    ),
    Mylight150SensorEntityDescription(
        key=CONF_MONEY_POT_EVCHARGER,
        has_entity_name=True,
        translation_key=CONF_MONEY_POT_EVCHARGER,
        native_unit_of_measurement="€",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:piggy-bank",
        required_options=(on(CONF_OPTION_EVCHARGER),),
    ),
    Mylight150SensorEntityDescription(
        key=CONF_MONEY_POT_HEATPUMP,
        has_entity_name=True,
        translation_key=CONF_MONEY_POT_HEATPUMP,
        native_unit_of_measurement="€",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:piggy-bank",
        required_options=(on(CONF_OPTION_HEATPUMP),),
    ),
    Mylight150SensorEntityDescription(
        key=CONF_MONEY_POT_WATERHEATER,
        has_entity_name=True,
        translation_key=CONF_MONEY_POT_WATERHEATER,
        native_unit_of_measurement="€",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:piggy-bank",
        required_options=(on(CONF_OPTION_WATERHEATER),),
    ),
)


def _is_wanted(desc: Mylight150SensorEntityDescription, data: dict[str, Any]) -> bool:
    """Tell if a sensor must be created, according to the option availability"""
    if not desc.required_options:
        return True
    # Check if all required options are present in the data, and if their value matches the expected one
    violated = [
        data.get(key) is (not expected) for key, expected in desc.required_options
    ]
    if desc.required_mode == "any":
        return not all(violated)
    return not any(violated)


def _build_device_info(coordinator: Mylight150Coordinator) -> DeviceInfo:
    """Build the device info for the mylight150 device, depending on the account options."""
    data = coordinator.data or None
    if data is not None:
        _has_msb = data.get(CONF_OPTION_MSB)
        _has_mb = data.get(CONF_OPTION_MB)

        if _has_msb:
            return build_modeled_device_info("MySmartBattery")
        elif _has_mb:
            return build_modeled_device_info("MyBattery")
    return build_device_info()


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: Mylight150Coordinator = hass.data[DOMAIN][entry.entry_id]

    data = coordinator.data or {}

    # Sensors whose required account option is explicitly disabled: do not
    # create them, and remove the ones created by a previous version.
    registry = er.async_get(hass)
    for desc in SENSORS:
        if _is_wanted(desc, data):
            continue
        entity_id = registry.async_get_entity_id(
            "sensor", DOMAIN, f"{DOMAIN}_{entry.entry_id}_{desc.key}"
        )
        if entity_id:
            _LOGGER.debug(
                "Removing sensor %s (option %s not active)",
                entity_id,
                desc.required_options,
            )
            registry.async_remove(entity_id)

    # Common sensors
    sensors: list = [
        Mylight150SensorEntity(coordinator, entry, desc)
        for desc in SENSORS
        if _is_wanted(desc, data)
    ]

    # Pricing special sensors
    sensors.append(Mylight150PricingModeSensorEntity(coordinator, entry))
    sensors.append(Mylight150CurrentPricingSensorEntity(coordinator, entry))

    async_add_entities(sensors)


class Mylight150SensorEntity(  # type: ignore[reportIncompatibleVariableOverride]
    CoordinatorEntity[Mylight150Coordinator], SensorEntity
):
    """Sensor entites for mylight150. Auto pooling is handled by the coordinator."""

    entity_description: Mylight150SensorEntityDescription

    def __init__(
        self,
        coordinator: Mylight150Coordinator,
        entry: ConfigEntry,
        description: Mylight150SensorEntityDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description  # type: ignore[reportIncompatibleVariableOverride]

        # unique_id format : {domain}_{entry_id}_{sensor_key}
        self._attr_unique_id = f"{DOMAIN}_{entry.entry_id}_{description.key}"

        # Device association
        self._attr_device_info = _build_device_info(coordinator)

    @property
    def native_value(self) -> Any:  # type: ignore[reportIncompatibleVariableOverride]
        """Sensor value coming from coordinator.data. Returns None if data is not available (coordinator not yet refreshed, or key missing)."""
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.get(self.entity_description.key)


class Mylight150PricingModeSensorEntity(  # type: ignore[reportIncompatibleVariableOverride]
    CoordinatorEntity[Mylight150Coordinator], SensorEntity
):
    def __init__(
        self,
        coordinator: Mylight150Coordinator,
        entry: ConfigEntry,
    ) -> None:
        super().__init__(coordinator)
        self._entry = entry

        # unique_id format : {domain}_{entry_id}_{sensor_key}
        self._attr_unique_id = f"{DOMAIN}_{entry.entry_id}_{CONF_PRICING_MODE}"
        self._attr_key = CONF_PRICING_MODE
        self._attr_has_entity_name = True
        self._attr_translation_key = CONF_PRICING_MODE
        self._attr_icon = "mdi:clock-time-eight-outline"

        # Device association
        self._attr_device_info = _build_device_info(coordinator)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._cancel_timer = async_track_time_interval(
            self.hass,
            self._async_update_time,
            timedelta(minutes=1),
        )

    async def async_will_remove_from_hass(self) -> None:
        if hasattr(self, "_cancel_timer"):
            self._cancel_timer()

    async def _async_update_time(self, _now=None) -> None:
        self.async_write_ha_state()

    @property
    def native_value(self) -> Any:  # type: ignore[reportIncompatibleVariableOverride]
        """Return the current pricing mode "peak" or "offpeak" depending on current time."""
        if self.coordinator.data is None:
            return None

        pricing_type = self._entry.data.get(CONF_PRICING_TYPE, DEFAULT_PRICING_TYPE)
        if pricing_type == "base":  # Base pricing
            return pricing_type

        schedule = self.coordinator.hphc_schedule
        return _compute_hphc_mode(schedule)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:  # type: ignore[reportIncompatibleVariableOverride]
        """Expose schedule data in attribute for potential automations."""
        if self.coordinator.data is None:
            return {}
        return {
            "schedule": self.coordinator.hphc_schedule,
        }


class Mylight150CurrentPricingSensorEntity(  # type: ignore[reportIncompatibleVariableOverride]
    CoordinatorEntity[Mylight150Coordinator], SensorEntity
):
    def __init__(
        self,
        coordinator: Mylight150Coordinator,
        entry: ConfigEntry,
    ) -> None:
        super().__init__(coordinator)
        self._entry = entry

        # unique_id format : {domain}_{entry_id}_{sensor_key}
        self._attr_unique_id = f"{DOMAIN}_{entry.entry_id}_{CONF_PRICING_CURRENT}"
        self._attr_key = CONF_PRICING_CURRENT
        self._attr_has_entity_name = True
        self._attr_translation_key = CONF_PRICING_CURRENT
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_native_unit_of_measurement = "€/kWh"
        self._attr_suggested_display_precision = 4
        self._attr_icon = "mdi:currency-eur"

        # Device association
        self._attr_device_info = _build_device_info(coordinator)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._cancel_timer = async_track_time_interval(
            self.hass,
            self._async_update_time,
            timedelta(minutes=1),
        )

    async def async_will_remove_from_hass(self) -> None:
        if hasattr(self, "_cancel_timer"):
            self._cancel_timer()

    async def _async_update_time(self, _now=None) -> None:
        self.async_write_ha_state()

    @property
    def native_value(self) -> float | None:  # type: ignore[reportIncompatibleVariableOverride]
        """Return the current pricing in €/kWh"""
        pricing_type = self.coordinator.data.get(
            CONF_PRICING_TYPE, DEFAULT_PRICING_TYPE
        )
        tarif_base = self.coordinator.data.get(CONF_PRICING_BASE, DEFAULT_PRICING_BASE)
        tarif_offpeak = self.coordinator.data.get(
            CONF_PRICING_OFFPEAK, DEFAULT_PRICING_OFFPEAK
        )
        tarif_peak = self.coordinator.data.get(CONF_PRICING_PEAK, DEFAULT_PRICING_PEAK)

        if pricing_type == "base":  # Base pricing
            return tarif_base

        # Peak/OffPeak mode: Calculate the current pricing
        schedule = self.coordinator.hphc_schedule
        if not schedule:
            return tarif_peak  # Fallback if schedule is not available

        current_mode = _compute_hphc_mode(schedule)
        return tarif_offpeak if current_mode == "offpeak" else tarif_peak

    @property
    def extra_state_attributes(self) -> dict[str, Any]:  # type: ignore[reportIncompatibleVariableOverride]
        """Expose pricings configured for potential automations."""
        pricing_type = self.coordinator.data.get(
            CONF_PRICING_TYPE, DEFAULT_PRICING_TYPE
        )
        if pricing_type == "base":  # Base pricing
            return {
                "tarif_base": self.coordinator.data.get(
                    CONF_PRICING_BASE, DEFAULT_PRICING_BASE
                ),
                "pricing_type": self.coordinator.data.get(
                    CONF_PRICING_TYPE, DEFAULT_PRICING_TYPE
                ),
            }
        elif pricing_type == "hphc":  # Peak/OffPeak pricing
            return {
                "tarif_offpeak": self.coordinator.data.get(
                    CONF_PRICING_OFFPEAK, DEFAULT_PRICING_OFFPEAK
                ),
                "tarif_peak": self.coordinator.data.get(
                    CONF_PRICING_PEAK, DEFAULT_PRICING_PEAK
                ),
                "pricing_type": self.coordinator.data.get(
                    CONF_PRICING_TYPE, DEFAULT_PRICING_TYPE
                ),
                "hphc_schedule": self.coordinator.hphc_schedule,
            }
        return {}


def _compute_hphc_mode(schedule: list[dict]) -> str:
    now = dt_util.now()
    current_minutes = now.hour * 60 + now.minute

    def _parse_hhmm(time_str: str) -> int:
        """Convert time in number of minutes since midnight."""
        parts = time_str.lower().replace("h", ":").split(":")
        return int(parts[0]) * 60 + int(parts[1])

    for period in schedule:
        start = _parse_hhmm(period.get("start", "00h00"))
        end = _parse_hhmm(period.get("end", "00h00"))
        ptype = period.get("type", "peak").lower()

        # Manage midnight limit
        if end == 0:
            end = 24 * 60

        if start < end:
            if start <= current_minutes < end:
                return ptype
        else:
            if current_minutes >= start or current_minutes < end:
                return ptype

    # Fallback : Should not happen if the schedule is available
    return "hphc"
