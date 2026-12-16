from __future__ import annotations

import logging
from typing import Any

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    OptionsFlow,
)
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
)

from .const import (
    CONF_PASSWORD,
    CONF_PRICING_TYPE,
    CONF_UPDATE_INTERVAL,
    CONF_USERNAME,
    DEFAULT_PRICING_TYPE,
    DEFAULT_UPDATE_INTERVAL,
    DOMAIN,
    MAX_UPDATE_INTERVAL,
    MIN_UPDATE_INTERVAL,
)
from .schema import vol
from .utils.api import Mylight150ApiClient, Mylight150ApiError, Mylight150AuthError

_LOGGER = logging.getLogger(__name__)


# Numeric selector for pricing inputs
_PRICING_SELECTOR = NumberSelectorConfig(
    min=0.0,
    max=200.0,
    step=0.01,
    unit_of_measurement="c€/kWh",
    mode=NumberSelectorMode.BOX,
)


async def _validate_credentials(
    hass, username: str, password: str
) -> tuple[str | None, str]:
    """Try to authenticate. Returns None on success, or an error key string on failure."""
    api = Mylight150ApiClient(hass, username, password)
    try:
        # Try to connect to mylight using the given credentials
        if not await api.async_login_test():
            _LOGGER.info("Config flow: Connection test failed!")
            return "invalid_credentials", DEFAULT_PRICING_TYPE
        _LOGGER.info("Config flow: Connection test successful!")

        # Use the open session to retrieve the pricing type
        pricing_data = await api.async_call_api("/v3/contract/energy-pricing")
        pricing_type = pricing_data.get("current", DEFAULT_PRICING_TYPE)
        _LOGGER.debug("Config flow: pricing_type detected = %s", pricing_type)

        return None, pricing_type

    except Mylight150AuthError:
        _LOGGER.debug("Config flow: invalid_credentials.")
        return "invalid_credentials", DEFAULT_PRICING_TYPE
    except Mylight150ApiError:
        _LOGGER.debug("Config flow: API connection failed.")
        return "cannot_connect", DEFAULT_PRICING_TYPE
    except Exception:
        _LOGGER.exception("Config flow: unexpected error during login.")
        return "unexpected", DEFAULT_PRICING_TYPE


class Mylight150ConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1
    MINOR_VERSION = 1

    def __init__(self) -> None:
        # Storage between steps (user > options)
        self._username: str = ""
        self._password: str = ""
        self._pricing_type: str = DEFAULT_PRICING_TYPE

    # Step 1: Credential input & validation
    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        _errors: dict[str, str] = {}

        if user_input is not None:
            await self.async_set_unique_id(user_input[CONF_USERNAME].lower())
            self._abort_if_unique_id_configured()

            try:
                error_key, pricing_type = await _validate_credentials(
                    self.hass,
                    user_input[CONF_USERNAME],
                    user_input[CONF_PASSWORD],
                )
                if error_key:
                    _errors["base"] = error_key
                else:
                    # Store validated data for next step
                    self._username = user_input[CONF_USERNAME]
                    self._password = user_input[CONF_PASSWORD]
                    self._pricing_type = pricing_type
                    return await self.async_step_options()

            except Exception:
                _LOGGER.exception("Config flow failed.")
                _errors["base"] = "unexpected"

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_USERNAME): str,
                    vol.Required(CONF_PASSWORD): str,
                }
            ),
            errors=_errors,
        )

    # Step 2: Options (pooling & pricing)
    async def async_step_options(self, user_input: dict[str, Any] | None = None):

        if user_input is not None:
            return self.async_create_entry(
                title=self._username,
                data={
                    CONF_USERNAME: self._username,
                    CONF_PASSWORD: self._password,
                    CONF_PRICING_TYPE: self._pricing_type,
                },
                options={
                    CONF_UPDATE_INTERVAL: int(
                        max(
                            user_input.get(
                                CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL
                            ),
                            MIN_UPDATE_INTERVAL,
                        )
                    ),
                },
            )
        # Base schema common for every pricing type
        schema: dict = {
            vol.Required(
                CONF_UPDATE_INTERVAL,
                default=DEFAULT_UPDATE_INTERVAL,  # type: ignore # voluptuous stubs incorrects
            ): NumberSelector(
                NumberSelectorConfig(
                    min=MIN_UPDATE_INTERVAL,
                    max=MAX_UPDATE_INTERVAL,
                    mode=NumberSelectorMode.SLIDER,
                    step=1,
                    unit_of_measurement="min",
                )
            ),
        }

        return self.async_show_form(
            step_id="options",
            data_schema=vol.Schema(schema),
            description_placeholders={
                "pricing_type": self._pricing_type,
            },
        )

    # Reconfiguration of the integration: password only
    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None):
        _errors: dict[str, str] = {}
        reconfigure_entry = self._get_reconfigure_entry()

        if user_input is not None:
            password = user_input[CONF_PASSWORD]

            try:
                error_key, pricing_type = await _validate_credentials(
                    self.hass,
                    reconfigure_entry.data[CONF_USERNAME],
                    password,
                )
                if error_key:
                    _errors["base"] = error_key
                else:
                    # clean full login instead of reusing a stale token.
                    await _async_clear_token(self.hass, reconfigure_entry)

                    return self.async_update_reload_and_abort(
                        reconfigure_entry,
                        data_updates={
                            CONF_PASSWORD: password,
                            CONF_PRICING_TYPE: pricing_type,
                        },
                    )
            except Exception:
                _LOGGER.exception("Reconfigure flow failed!")
                _errors["base"] = "unexpected"

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_PASSWORD,
                        default=reconfigure_entry.data.get(CONF_PASSWORD, ""),
                    ): str,
                }
            ),
            description_placeholders={
                "username": reconfigure_entry.data[CONF_USERNAME],
            },
            errors=_errors,
        )

    @staticmethod
    def async_get_options_flow(
        config_entry: ConfigEntry,
    ) -> Mylight150OptionsFlowHandler:
        return Mylight150OptionsFlowHandler()


# Options modifications
class Mylight150OptionsFlowHandler(OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None):

        if user_input is not None:
            user_input[CONF_UPDATE_INTERVAL] = max(
                int(user_input[CONF_UPDATE_INTERVAL]), MIN_UPDATE_INTERVAL
            )
            return self.async_create_entry(title="", data=user_input)

        # Base Schema
        schema: dict = {
            vol.Required(
                CONF_UPDATE_INTERVAL,
                default=self.config_entry.options.get(
                    CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL
                ),
            ): NumberSelector(
                NumberSelectorConfig(
                    min=MIN_UPDATE_INTERVAL,
                    max=MAX_UPDATE_INTERVAL,
                    mode=NumberSelectorMode.SLIDER,
                    step=1,
                    unit_of_measurement="min",
                )
            ),
        }

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(schema),
            description_placeholders={},
        )


def _tokens_path(hass, entry: ConfigEntry) -> str:
    """Return the per-entry tokens path inside the HA config directory."""
    return hass.config.path(".storage/mylight150_tokens_%s", entry.entry_id)


async def _async_clear_token(hass, entry: ConfigEntry) -> None:
    """Purge the tokens file of a config entry."""
    from .utils.api import Mylight150ApiClient  # local import to avoid cycles

    api = Mylight150ApiClient(hass, "", "", _tokens_path(hass, entry))
    await api.async_clear_tokens()
    _LOGGER.debug("Tokens purged for entry %s", entry.entry_id)


__all__ = ["Mylight150ConfigFlow", "Mylight150OptionsFlowHandler"]
