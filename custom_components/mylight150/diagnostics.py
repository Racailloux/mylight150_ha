"""mylight150 diagnostics — collect debug and API informations."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import CONF_PASSWORD, CONF_USERNAME, DOMAIN
from .coordinator import Mylight150Coordinator

_LOGGER = logging.getLogger(__name__)

# Keys to hide in the report — never expose credentials
TO_REDACT = {
    "access_token",
    "address",
    "contractNumber",
    CONF_PASSWORD,
    CONF_USERNAME,
    "entry_id",
    "installation_code",
    "refresh_token",
    "title",
}

# List of endpoints to call for diagnostics. Each tuple contains a key and the endpoint path.
DIAGNOSTIC_ENDPOINTS: list[tuple[str, str]] = [
    # General information about the API and installation
    ("root", "/"),
    ("v2", "/v2"),
    ("v3", "/v3"),
    ("v2_installation", "/v2/installations/{code}"),
    ("v2_installation_detail", "/v2/installations/{code}/Detail"),
    ("v2_installation_home", "/v2/installations/{code}/home"),
    ("v3_contract", "/v3/contract"),
    ("v3_contract_energy-pricing", "/v3/contract/energy-pricing"),
    ("v3_contract_activation_tracking", "/v3/contract-activation-tracking"),
    # Options from contracts (MSB, MSP, MSH, etc.)
    ("v3_contract_options", "/v3/contract/options"),
    ("v3_contract_options_msb", "/v3/contract/options/msb"),
    ("v3_contract_options_mb", "/v3/contract/options/mb"),
    ("v3_contract_options_msp", "/v3/contract/options/msp"),
    ("v3_contract_options_msh", "/v3/contract/options/msh"),
    ("v3_contract_options_myBatteryWithEms", "/v3/contract/options/myBatteryWithEms"),
    ### MB (MyBattery)
    ("v3_mb_dso", "/v3/mb/dso"),
    ("v3_mb_dso_consumption", "/v3/mb/dso/consumption"),
    (
        "v3_mb_dso_consumption_history_last_year",
        "/v3/mb/dso/consumption/history?year={last_year}",
    ),
    (
        "v3_mb_dso_consumption_history_current_year",
        "/v3/mb/dso/consumption/history?year={current_year}",
    ),
    ("v3_mb_dso_injection", "/v3/mb/dso/injection"),
    (
        "v3_mb_dso_injection_history_last_year",
        "/v3/mb/dso/injection/history?year={last_year}",
    ),
    (
        "v3_mb_dso_injection_history_current_year",
        "/v3/mb/dso/injection/history?year={current_year}",
    ),
    ### MSB (MySmartBattery)
    ("v3_msb_legacy", "/v3/msb/legacy"),
    ("v3_virtual-battery_state", "/v3/virtual-battery/state"),
    # Energy, production and consumption
    ("v3_energies", "/v3/energies"),
    ("v3_production", "/v3/production"),
    ("v3_production_aggregation_Days", "/v3/production?aggregation=Days"),
    ("v3_consumption", "/v3/consumption"),
    ("v3_consumption_aggregation_Days", "/v3/consumption?aggregation=Days"),
    # Live data
    ("v3_measures", "/v3/measures"),
    ("v3_measures_series", "/v3/measures/series"),
    ### Piloted Equipment (Heat pump, water heater, etc.)
    ("v2_equipments", "/v2/installations/{code}/equipments"),
    (
        "v2_electricalVehicle10",
        "/v2/installations/{code}/home?evCharger=electricalVehicle10&msb=msb01",
    ),
    ("v3_equipments", "/v3/equipments"),
    ("v3_equipments_hvacAirToWater05", "/v3/equipments/hvacAirToWater05/heatPump"),
    (
        "v3_consumption_hvacAirToWater05",
        "/v3/consumption/hvacAirToWater05?aggregation=Week",
    ),
    ("v3_equipments_waterHeater03", "/v3/equipments/waterHeater03/waterHeater"),
    ("v3_consumption_waterHeater03", "/v3/consumption/waterHeater03?aggregation=Week"),
    ("v3_equipments_waterHeater05", "/v3/equipments/waterHeater05/waterHeater"),
    ("v3_consumption_waterHeater05", "/v3/consumption/waterHeater05?aggregation=Week"),
    (
        "v3_equipments_electricalVehicle10",
        "/v3/equipments/electricalVehicle10/evCharger",
    ),
    (
        "v3_consumption_electricalVehicle10_week",
        "/v3/consumption/electricalVehicle10?aggregation=Week",
    ),
    (
        "v3_equipments_electricalVehicle10_available_charging_modes",
        "/v3/equipments/electricalVehicle10/evCharger/availableChargingModes",
    ),
    ("evcharger", "/EVChargers"),
    # Savings and money pot
    ("v3_savings", "/v3/savings"),
    ("v3_money-pot", "/v3/money-pot"),
]


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,
    entry: ConfigEntry,
) -> dict[str, Any]:
    """Entry point for diagnostics. Called by HA when user requests a diagnostic report."""
    coordinator: Mylight150Coordinator = hass.data[DOMAIN][entry.entry_id]
    _LOGGER.info("Start collecting diagnostic data...")

    data = {
        "config_entry": async_redact_data(
            {
                "entry_id": entry.entry_id,
                "version": entry.version,
                "domain": entry.domain,
                "title": entry.title,
                "source": entry.source,
                "data": dict(entry.data),
                "options": dict(entry.options),
            },
            TO_REDACT,
        )
    }
    data.update(
        {
            "coordinator": {
                "update_interval_sec": coordinator.update_interval.total_seconds()
                if coordinator.update_interval
                else None,
                "last_update_success": coordinator.last_update_success,
                "last_exception": str(coordinator.last_exception)
                if coordinator.last_exception
                else None,
            }
        }
    )
    data.update(
        {
            "last_data": async_redact_data(coordinator.data, TO_REDACT)
            if coordinator.data
            else {"error": "No data available"},
        }
    )
    data.update(
        {
            "api_endpoints": await _async_fetch_diagnostic_endpoints(coordinator),
        }
    )
    _LOGGER.info("Diagnostic data collection completed.")
    return data


async def _async_fetch_diagnostic_endpoints(
    coordinator: Mylight150Coordinator,
) -> dict[str, Any]:
    """Call each endpoint in DIAGNOSTIC_ENDPOINTS and return the results."""
    results: dict[str, Any] = {}

    # Retrieve installation code from/for /v2 endpoint
    installation_code = "unknown"
    try:
        v2_data = await coordinator.api.async_call_api("/v2")
        # Searching for "installation" link
        for link in v2_data.get("links", []):
            if link.get("rel") == "installation":
                href = link.get("href", "")
                installation_code = href.rstrip("/").split("/")[-1]
                if installation_code:
                    _LOGGER.debug("Installation code '%s' found.", installation_code)
    except Exception as err:  # noqa: BLE001
        _LOGGER.debug("Error while retrieving installation code: %s", err)

    for key, endpoint in DIAGNOSTIC_ENDPOINTS:
        # Replace the {code} placeholder with the actual installation code
        if endpoint.find("{code}") != -1:
            if installation_code == "unknown":
                results[key] = {"error": "Installation code not available"}
                continue
            endpoint = endpoint.replace("{code}", installation_code)
        # Replace the {last_year} and {current_year} placeholders with actual years
        if endpoint.find("{last_year}") != -1:
            endpoint = endpoint.replace("{last_year}", str(dt_util.now().year - 1))
        if endpoint.find("{current_year}") != -1:
            endpoint = endpoint.replace("{current_year}", str(dt_util.now().year))

        try:
            results[key] = await coordinator.api.async_call_api(endpoint)
        except Exception as err:  # noqa: BLE001
            results[key] = {"error": str(err)}
            _LOGGER.debug("Error on requesting: %s", async_redact_data(err, TO_REDACT))

    results = async_redact_data(results, TO_REDACT)
    return results
