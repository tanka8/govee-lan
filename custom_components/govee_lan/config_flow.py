"""Set up Govee LAN by listing the lamps' addresses (multicast discovery doesn't cross VLANs)."""

from __future__ import annotations

import errno
import logging
import re
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult

from .const import CONF_HOSTS, CONF_LAMPS, DOMAIN
from .core.hub import probe
from .core.protocol import is_private_ipv4

MAX_LAMPS = 32
_LOGGER = logging.getLogger(__name__)


def parse_hosts(text: str) -> list[str]:
    hosts = [h for h in re.split(r"[\s,;]+", text.strip()) if h]
    return list(dict.fromkeys(hosts))  # keep order, drop repeats


class GoveeLanConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        placeholders = {"missing": "", "error": ""}
        text = ""
        if user_input is not None:
            text = user_input[CONF_HOSTS]
            hosts = parse_hosts(text)
            if not hosts or len(hosts) > MAX_LAMPS or not all(is_private_ipv4(h) for h in hosts):
                errors["base"] = "invalid_host"
            else:
                try:
                    found = await probe(hosts)
                except OSError as err:
                    _LOGGER.warning("Govee LAN could not scan the lamps: %r", err)
                    if err.errno == errno.EADDRINUSE:
                        errors["base"] = "port_in_use"
                    else:
                        errors["base"] = "cannot_scan"
                        placeholders["error"] = str(err)
                else:
                    missing = [h for h in hosts if h not in found]
                    if not found:
                        errors["base"] = "no_lamps"
                    elif missing:
                        errors["base"] = "not_found"
                        placeholders["missing"] = ", ".join(missing)
                    else:
                        lamps = [{"ip": ip, "device": found[ip]["device"], "sku": found[ip]["sku"]} for ip in hosts]
                        return self.async_create_entry(title="Govee LAN", data={CONF_LAMPS: lamps})
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_HOSTS, default=text): str}),
            errors=errors,
            description_placeholders=placeholders,
        )
