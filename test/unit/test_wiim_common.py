## @file			test/unit/test_wiim_common.py
# @brief			Unit tests for WiiM entity and address validation.
# @details			Uses synthetic registry and Pyscript state objects; no Home Assistant is needed.

"""Tests for the shared WiiM validation helpers."""

from types import SimpleNamespace

import pytest

from pyscript.modules import wiim_common


## @brief			Private device addresses are returned unchanged.
@pytest.mark.parametrize("address", ["10.0.0.12", "172.16.0.12", "192.168.1.12"])
def test_acceptsPrivateIpv4(address):
	assert wiim_common.validateLocalIPv4(address) == address


## @brief			Reject invalid, public, loopback and link-local addresses.
@pytest.mark.parametrize("address", [None, "", "not-an-address", "2001:db8::1", "8.8.8.8", "127.0.0.1", "169.254.1.1"])
def test_rejectsInvalidDeviceAddress(address):
	with pytest.raises(ValueError):
		wiim_common.validateLocalIPv4(address)


## @brief			A registered, available WiiM entity yields its private IP.
def test_validatesAvailableWiiMEntity(monkeypatch):
	registry = SimpleNamespace(async_get=lambda entityId: SimpleNamespace(platform="wiim"))
	state = SimpleNamespace(getattr=lambda entityId: {"ip_address": "192.168.1.12"}, get=lambda entityId: "playing")
	monkeypatch.setattr(wiim_common, "state", state, raising=False)
	assert wiim_common.validateWiiMEntity("media_player.test", registry) == "192.168.1.12"


## @brief			Invalid, unregistered, non-WiiM, missing and unavailable entities are rejected.
@pytest.mark.parametrize(
	("entityId", "entry", "attributes", "status"),
	[
		("light.test", SimpleNamespace(platform="wiim"), {"ip_address": "192.168.1.12"}, "playing"),
		("media_player.test", None, {"ip_address": "192.168.1.12"}, "playing"),
		("media_player.test", SimpleNamespace(platform="other"), {"ip_address": "192.168.1.12"}, "playing"),
		("media_player.test", SimpleNamespace(platform="wiim"), None, "playing"),
		("media_player.test", SimpleNamespace(platform="wiim"), {"ip_address": "192.168.1.12"}, "unavailable"),
		("media_player.test", SimpleNamespace(platform="wiim"), {"ip_address": "8.8.8.8"}, "playing"),
	],
)
def test_rejectsInvalidWiiMEntity(monkeypatch, entityId, entry, attributes, status):
	registry = SimpleNamespace(async_get=lambda entity: entry)
	state = SimpleNamespace(getattr=lambda entity: attributes, get=lambda entity: status)
	monkeypatch.setattr(wiim_common, "state", state, raising=False)
	with pytest.raises(ValueError):
		wiim_common.validateWiiMEntity(entityId, registry)


## @brief			Availability checks can be disabled without bypassing entity or IP validation.
def test_allowsUnavailableEntityWhenRequested(monkeypatch):
	registry = SimpleNamespace(async_get=lambda entityId: SimpleNamespace(platform="wiim"))
	state = SimpleNamespace(getattr=lambda entityId: {"ip_address": "192.168.1.12"}, get=lambda entityId: "unavailable")
	monkeypatch.setattr(wiim_common, "state", state, raising=False)
	assert wiim_common.validateWiiMEntity("media_player.test", registry, requireAvailable=False) == "192.168.1.12"
