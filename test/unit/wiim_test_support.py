## @file			test/unit/wiim_test_support.py
# @brief			Load Pyscript services with isolated Home Assistant import stubs.
# @details			Uses the real shared WiiM module without requiring a Home Assistant installation.

"""Helpers for running Pyscript service unit tests offline."""

import sys
import types
from pathlib import Path
from unittest.mock import patch


## @brief			Load a service with Pyscript decorators and a stub entity registry.
# @param path		Path to the service.
# @return			Dictionary containing the service's globals.
def loadScript(path: Path) -> dict:
	from pyscript.modules import wiim_common

	home = types.ModuleType("homeassistant")
	helpers = types.ModuleType("homeassistant.helpers")
	helpers.entity_registry = types.SimpleNamespace(async_get=lambda _hass: None)
	home.helpers = helpers
	namespace = {
		"pyscript_executor": lambda function: function,
		"service": lambda **_kwargs: lambda function: function,
		"hass": object(),
	}
	with patch.dict(sys.modules, {
		"homeassistant": home,
		"homeassistant.helpers": helpers,
		"wiim_common": wiim_common,
	}):
		exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), namespace)
	return namespace
