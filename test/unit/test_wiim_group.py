## @file			test/unit/test_wiim_group.py
# @brief			Test shared WiiM group helpers offline.
# @details			Uses synthetic Home Assistant group states.

"""Offline tests for the WiiM group module."""

import importlib
from types import SimpleNamespace

import pytest

from pyscript.modules import wiim_group


## @brief			Import the group module without a Home Assistant installation.
def test_importsWiiMGroup():
	importlib.import_module("pyscript.modules.wiim_group")


## @brief				Do not accept incomplete or contradictory group states as solo.
# @param monkeypatch	Pytest patching fixture.
# @param attributes	Simulated Home Assistant group attributes.
@pytest.mark.parametrize(
	"attributes",
	[
		None,
		{},
		{"group_role": "slave", "group_members": []},
		{"group_role": "slave", "group_members": ["media_player.test"]},
		{"group_role": "master", "group_members": ["media_player.test"]},
		{"group_role": "solo", "group_members": "invalid"},
		{"group_role": "solo", "group_members": ["media_player.other"]},
		{"group_role": "solo", "group_members": ["media_player.test", "media_player.other"]},
		{"group_role": "unknown", "group_members": []},
		{"group_members": ["media_player.test"]},
	],
)
def test_waitForSoloRejectsUnconfirmedState(monkeypatch, attributes):
	clock = [0]
	monkeypatch.setattr(wiim_group, "state", SimpleNamespace(getattr=lambda _entity: attributes),
		raising=False)
	monkeypatch.setattr(wiim_group, "time", SimpleNamespace(monotonic=lambda: clock[0]))
	monkeypatch.setattr(wiim_group, "task", SimpleNamespace(
		sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds)
	), raising=False)

	with pytest.raises(TimeoutError, match="leave its group"):
		wiim_group.waitForGroupSolo("media_player.test", 2)

	assert clock[0] == 2


## @brief				Accept an explicit solo role with no other group member.
# @param monkeypatch	Pytest patching fixture.
# @param members		Reported solo group members, or None when not grouped.
@pytest.mark.parametrize("members", [None, [], ["media_player.test"]])
def test_waitForSoloAcceptsConfirmedState(monkeypatch, members):
	monkeypatch.setattr(wiim_group, "state", SimpleNamespace(getattr=lambda _entity: {
		"group_role": "solo", "group_members": members,
	}), raising=False)

	wiim_group.waitForGroupSolo("media_player.test", 0)


## @brief				Accept the solo role when Home Assistant omits group_members.
# @param monkeypatch	Pytest patching fixture.
def test_waitForSoloAcceptsOmittedMembers(monkeypatch):
	monkeypatch.setattr(wiim_group, "state", SimpleNamespace(
		getattr=lambda _entity: {"group_role": "solo"}
	), raising=False)

	wiim_group.waitForGroupSolo("media_player.test", 0)


## @brief				Wait until delayed group attributes consistently report solo.
# @param monkeypatch	Pytest patching fixture.
def test_waitForSoloWaitsForConsistentUpdate(monkeypatch):
	clock = [0]
	attributes = [
		{"group_role": "slave", "group_members": []},
		{"group_role": "solo", "group_members": ["media_player.other"]},
		{"group_role": "solo", "group_members": ["media_player.test"]},
	]
	monkeypatch.setattr(wiim_group, "state", SimpleNamespace(
		getattr=lambda _entity: attributes[clock[0]]
	), raising=False)
	monkeypatch.setattr(wiim_group, "time", SimpleNamespace(monotonic=lambda: clock[0]))
	monkeypatch.setattr(wiim_group, "task", SimpleNamespace(
		sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds)
	), raising=False)

	wiim_group.waitForGroupSolo("media_player.test", 3)

	assert clock[0] == 2
