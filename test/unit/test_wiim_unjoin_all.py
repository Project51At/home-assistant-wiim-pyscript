## @file			test/unit/test_wiim_unjoin_all.py
# @brief			Offline tests for the WiiM unjoin-all service.
# @details			Uses synthetic Home Assistant registry and player state.

"""Tests for the WiiM unjoin-all service."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from pyscript.modules import wiim_common
from wiim_test_support import loadScript

scriptPath = (
	Path(__file__).resolve().parents[2]
	/ "src" / "pyscript" / "scripts" / "wiim" / "wiim_unjoin_all.py"
)


## @brief			Reject an unjoin operation when another WiiM operation holds the lock.
def test_rejectsConcurrentOperation():
	namespace = loadScript(scriptPath)
	lock = wiim_common.operationLock
	lock.acquire()
	try:
		with pytest.raises(RuntimeError, match="already in progress"):
			namespace["wiim_unjoin_all"]()
	finally:
		lock.release()


## @brief			Hold the shared lock during unjoin and release it after success.
def test_holdsLockDuringUnjoin():
	namespace = loadScript(scriptPath)
	lock = wiim_common.operationLock
	player = "media_player.test"
	entry = SimpleNamespace(platform="wiim", domain="media_player")
	namespace["entity_registry"].async_get = lambda _hass: SimpleNamespace(entities={player: entry})
	namespace["state"] = SimpleNamespace(getattr=lambda _player: {"group_role": "slave"})
	namespace["log"] = SimpleNamespace(info=lambda *args: None, error=lambda *args: None)
	calls = []

	## @brief			Record the unjoin request while the shared lock is held.
	def call(domain, action, **kwargs):
		assert lock.locked()
		calls.append((domain, action, kwargs))

	namespace["service"] = SimpleNamespace(call=call)
	result = namespace["wiim_unjoin_all"]()
	assert calls == [("media_player", "unjoin", {"entity_id": player, "blocking": True})]
	assert result["players_unjoined"] == 1
	assert result["errors"] == []
	assert not lock.locked()


## @brief			Report individual errors while continuing with the remaining players.
@pytest.mark.parametrize("failureStage", ["state", "unjoin"])
def test_reportsPlayerErrorsAndContinues(failureStage):
	namespace = loadScript(scriptPath)
	failedPlayer = "media_player.failed"
	successfulPlayer = "media_player.successful"
	soloPlayer = "media_player.solo"
	entry = SimpleNamespace(platform="wiim", domain="media_player")
	players = {player: entry for player in (failedPlayer, successfulPlayer, soloPlayer)}
	namespace["entity_registry"].async_get = lambda _hass: SimpleNamespace(entities=players)
	loggedErrors = []
	namespace["log"] = SimpleNamespace(info=lambda *args: None, error=loggedErrors.append)
	calls = []

	## @brief			Return player roles or simulate a state-read error.
	def getAttributes(player):
		if player == failedPlayer and failureStage == "state":
			raise RuntimeError("state failed")
		return {"group_role": "solo" if player == soloPlayer else "slave"}

	## @brief			Record unjoin requests or simulate a service error.
	def call(domain, action, **kwargs):
		player = kwargs["entity_id"]
		calls.append(player)
		if player == failedPlayer and failureStage == "unjoin":
			raise RuntimeError("unjoin failed")

	namespace["state"] = SimpleNamespace(getattr=getAttributes)
	namespace["service"] = SimpleNamespace(call=call)
	result = namespace["wiim_unjoin_all"]()

	assert result["total_players_found"] == 3
	assert result["players_unjoined"] == 1
	assert result["players_list"] == list(players)
	assert result["errors"] == [{"player": failedPlayer, "error": f"{failureStage} failed"}]
	expectedCalls = (
		[failedPlayer, successfulPlayer] if failureStage == "unjoin" else [successfulPlayer]
	)
	assert calls == expectedCalls
	assert loggedErrors == [f"Error unjoining {failedPlayer}: {failureStage} failed"]


## @brief			Release the shared lock if registry access fails.
def test_releasesLockAfterFailure():
	namespace = loadScript(scriptPath)
	lock = wiim_common.operationLock

	## @brief			Fail registry access after confirming the lock is held.
	def failRegistry(_hass):
		assert lock.locked()
		raise RuntimeError("registry failed")

	namespace["entity_registry"].async_get = failRegistry
	with pytest.raises(RuntimeError, match="registry failed"):
		namespace["wiim_unjoin_all"]()
	assert not lock.locked()
