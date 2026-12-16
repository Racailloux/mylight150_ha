"""Integration mylight150 for Home Assistant."""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .config_flow import _tokens_path
from .const import (
    CONF_PASSWORD,
    CONF_UPDATE_INTERVAL,
    CONF_USERNAME,
    DEFAULT_UPDATE_INTERVAL,
    DOMAIN,
    IDENTIFIER,
    PLATFORMS,
)
from .coordinator import Mylight150Coordinator
from .utils.api import Mylight150ApiClient

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    # API instanciation
    api = Mylight150ApiClient(
        hass=hass,
        username=entry.data[CONF_USERNAME],
        password=entry.data[CONF_PASSWORD],
        tokens_path=_tokens_path(hass, entry),
    )
    # Restore the tokens from the backup file
    await api.async_load_tokens()

    # Close the API client sessions on unload
    entry.async_on_unload(api.async_close)

    # Coordinator instantiation (pooling time comes from option in config entry)
    update_interval = entry.options.get(CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL)
    coordinator = Mylight150Coordinator(
        hass=hass,
        entry=entry,
        api=api,
        update_interval_minutes=update_interval,
    )

    # Restore long term data & First data refresh
    await coordinator.async_load_persistent_data()
    await coordinator.async_config_entry_first_refresh()

    # Cleanup all historical devices (old identifier) associated with this config entry
    await _async_cleanup_orphan_devices(hass, entry, IDENTIFIER)

    # Storing coordinator into hass.data to be accessible from sensor.py
    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN][entry.entry_id] = coordinator

    # Platforms loading
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Listeners loading for option reload
    entry.async_on_unload(entry.add_update_listener(async_reload_entry))
    return True


async def async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload entry when options change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Called when the integration is reloaded or deleted. Unloads platforms and cancels scheduled tasks."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    if unload_ok:
        # Cancel the coordinator's scheduled tasks and remove it
        hass.data[DOMAIN].pop(entry.entry_id)

    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Called after the entry has been removed: purge the tokens backup file."""
    # Throwaway client: only used for its backup helpers, no request is made.
    api = Mylight150ApiClient(hass, "", "", _tokens_path(hass, entry))
    await api.async_clear_tokens()
    _LOGGER.debug("Tokens removed for entry %s", entry.entry_id)


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Called when any option changed (refresh delay time, etc.)"""
    _LOGGER.debug("Modified options, reloading integration.")
    await hass.config_entries.async_reload(entry.entry_id)


async def _async_cleanup_orphan_devices(
    hass: HomeAssistant, entry: ConfigEntry, valid_identifiers: str | None
) -> None:
    """Delete orphaned devices (old identifier) associated with this config entry."""
    device_registry = dr.async_get(hass)
    entity_registry = er.async_get(hass)
    devices = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
    _LOGGER.debug("ORPHAN CLEANUP: Start orphan device cleanup...")

    expected = (DOMAIN, valid_identifiers)

    for device in devices:
        if expected in device.identifiers:
            continue

        # Never delete a device that still has active entities
        if er.async_entries_for_device(
            entity_registry, device.id, include_disabled_entities=True
        ):
            _LOGGER.info(
                "Device '%s' does not correspond to any expected identifier but still has entities, not deleting.",
                device.name,
            )
            continue

        _LOGGER.debug(
            "Removing orphan device %s (identifiers=%s)",
            device.id,
            device.identifiers,
        )
        device_registry.async_remove_device(device.id)
