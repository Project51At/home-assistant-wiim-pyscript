## @file			test/unit/test_wiim_doorbell.py
# @brief			Offline tests for doorbell service validation and restoration.
# @details			Loads the service with synthetic Home Assistant dependencies.

"""Tests for WiiM doorbell input validation and restoration."""

import io
import types
import urllib.error
from pathlib import Path

import pytest

from wiim_test_support import loadScript

scriptPath = (
	Path(__file__).resolve().parents[2]
	/ "src" / "pyscript" / "scripts" / "wiim" / "wiim_doorbell.py"
)


## @brief				Load the doorbell service with the shared playback module.
# @param playbackScript	Shared playback module globals.
# @return				Doorbell service globals.
@pytest.fixture
def doorbellScript(playbackScript):
	return loadScript(scriptPath)


## @brief				Return the doorbell input validation function.
# @param doorbellScript	Doorbell service globals.
# @return				Doorbell input validation function.
@pytest.fixture
def validateInputs(doorbellScript):
	return doorbellScript["validateDoorbellInputs"]


## @brief			Reject fractional repeat counts and playback timeouts.
@pytest.mark.parametrize(
	("repeatCount", "playbackTimeout", "field"),
	[(1.8, 10, "repeat_count"), (19.9, 10, "repeat_count"),
	 (1, 10.5, "playback_timeout"), (1, 3599.9, "playback_timeout")],
)
def test_rejectsFractionalIntegerInputs(validateInputs, repeatCount, playbackTimeout, field):
	with pytest.raises(ValueError, match=field):
		validateInputs(["media_player.one", "media_player.two"], "http://example.test/sound",
			repeatCount, playbackTimeout, 25)


## @brief			Keep accepting supported integer, integral float and integer string values.
@pytest.mark.parametrize(
	("repeatCount", "playbackTimeout", "expectedRepeat", "expectedTimeout"),
	[(1, 10, 1, 10), (20.0, 3600.0, 20, 3600), ("2", "30", 2, 30)],
)
def test_acceptsIntegerInputs(
	validateInputs, repeatCount, playbackTimeout, expectedRepeat, expectedTimeout
):
	result = validateInputs(
		["media_player.one", "media_player.two"], "http://example.test/sound",
		repeatCount, playbackTimeout, 25,
	)
	assert result["repeat_count"] == expectedRepeat
	assert result["playback_timeout"] == expectedTimeout


## @brief			Confirm a restored group master stays paused after volume restoration.
@pytest.mark.parametrize(("settles", "expectedTime"), [(True, 9), (False, 15)])
def test_checksStablePausedRestoration(doorbellScript, playbackScript, settles, expectedTime):
	master = "media_player.master"
	slave = "media_player.slave"
	clock = [0]
	observed = []
	actions = []

	def getState(entityId):
		observed.append((entityId, clock[0], list(actions)))
		paused = 2 <= clock[0] < 4 or (settles and clock[0] >= 6)
		return "paused" if paused else "playing"

	def sleep(seconds):
		clock[0] += seconds

	def callService(domain, action, **kwargs):
		actions.append((domain, action, kwargs["entity_id"]))

	doorbellScript["time"] = types.SimpleNamespace(monotonic=lambda: clock[0])
	doorbellScript["task"] = types.SimpleNamespace(sleep=sleep)
	doorbellScript["state"] = types.SimpleNamespace(get=getState)
	playbackScript["time"] = doorbellScript["time"]
	playbackScript["task"] = doorbellScript["task"]
	playbackScript["state"] = doorbellScript["state"]
	doorbellScript["service"] = types.SimpleNamespace(call=callService)
	playbackScript["service"] = doorbellScript["service"]
	playbackScript["log"] = types.SimpleNamespace(error=lambda *_args: None)
	doorbellScript["log"] = types.SimpleNamespace(error=lambda *_args: None)
	doorbellScript["separatePlayers"] = lambda _entities, _errors: None
	doorbellScript["restoreGroupMemberships"] = lambda _groups, _errors: {slave}
	doorbellScript["restorePlayerPlayback"] = lambda _snapshot, _errors: None
	snapshots = {
		master: {"entity_id": master, "group_role": "master", "state": "paused",
			"volume_level": 0.3},
		slave: {"entity_id": slave, "group_role": "slave", "state": "paused",
			"volume_level": 0.2},
	}

	warnings = doorbellScript["restorePreviousState"](snapshots, {master: [master, slave]})

	assert clock[0] == expectedTime
	assert all(entityId == master for entityId, _time, _actions in observed)
	assert all(len(previousActions) == 2 for _entityId, _time, previousActions in observed)
	if settles:
		assert warnings == []
	else:
		assert len(warnings) == 1
		assert "paused" in warnings[0] and master in warnings[0]


## @brief			Do not wait for a pause when the original player was playing.
def test_doesNotCheckPauseForPlayingPlayer(doorbellScript):
	player = "media_player.test"
	doorbellScript["separatePlayers"] = lambda _entities, _errors: None
	doorbellScript["restoreGroupMemberships"] = lambda _groups, _errors: set()
	doorbellScript["restorePlayerPlayback"] = lambda _snapshot, _errors: None
	doorbellScript["waitForStablePause"] = lambda _entity: pytest.fail("Unexpected pause check")
	snapshots = {player: {"entity_id": player, "group_role": "solo", "state": "playing"}}

	assert doorbellScript["restorePreviousState"](snapshots, {}) == []


## @brief			Attempt to unjoin a slave even when its member list is incomplete.
def test_separatesSlaveWithoutMembers(doorbellScript, playbackScript):
	player = "media_player.test"
	actions = []
	doorbellScript["getGroupRole"] = lambda _entity: "slave"
	doorbellScript["getGroupMembers"] = lambda _entity: []
	doorbellScript["service"] = types.SimpleNamespace(
		call=lambda domain, action, **kwargs: actions.append((domain, action, kwargs))
	)
	playbackScript["service"] = doorbellScript["service"]
	doorbellScript["waitForGroupSolo"] = lambda _entity, _timeout: None

	assert doorbellScript["separatePlayers"]([player], []) == []
	assert actions == [("media_player", "unjoin", {"entity_id": player, "blocking": True})]


## @brief			Do not form a temporary group when separation is unconfirmed.
def test_stopsDoorbellWhenSeparationIsUnconfirmed(doorbellScript):
	doorbellScript["separatePlayers"] = lambda _entities, _errors: ["Separation timed out"]
	doorbellScript["service"] = types.SimpleNamespace(
		call=lambda *_args, **_kwargs: pytest.fail("Unexpected service call")
	)

	with pytest.raises(RuntimeError, match="Could not safely separate"):
		doorbellScript["playTemporaryDoorbell"](
			["media_player.one", "media_player.two"],
			["media_player.one", "media_player.two"],
			"http://example.test/sound", 1, 10, 25,
		)


## @brief				Report attempted restorations and preserve partial-failure warnings.
# @param doorbellScript	Doorbell service globals.
# @param restoreErrors	Simulated group or player restoration errors.
@pytest.mark.parametrize(
	"restoreErrors",
	[[], ["Group restoration failed"], ["Player volume restoration failed"]],
)
def test_reportsAttemptedRestorations(doorbellScript, restoreErrors):
	master = "media_player.master"
	slave = "media_player.slave"
	groups = {master: [master, slave]}
	snapshots = {
		master: {"entity_id": master, "state": "paused"},
		slave: {"entity_id": slave, "state": "paused"},
	}
	doorbellScript["doorbellLock"] = types.SimpleNamespace(
		acquire=lambda **_kwargs: True, release=lambda: None
	)
	doorbellScript["validateSelectedPlayers"] = lambda *_args: None
	doorbellScript["validatePreviousGroupMembers"] = lambda *_args: None
	doorbellScript["collectPreviousGroups"] = lambda _players: groups
	doorbellScript["getGroupRole"] = lambda _entity: "solo"
	doorbellScript["validateRestorablePlayback"] = lambda _snapshots: None
	doorbellScript["playTemporaryDoorbell"] = lambda *_args: None
	doorbellScript["restorePreviousState"] = lambda _snapshots, _groups: restoreErrors
	doorbellScript["task"] = types.SimpleNamespace(
		create=lambda _func, entity, _role: types.SimpleNamespace(
			result=lambda: {"snapshot": snapshots[entity], "error": None}
		),
		wait=lambda _tasks: None,
	)
	doorbellScript["log"] = types.SimpleNamespace(info=lambda *_args: None)

	result = doorbellScript["wiim_doorbell"](
		[master, slave], "http://example.test/sound"
	)

	assert result["groups_restore_attempted"] == [master]
	assert result["player_states_restore_attempted"] == 2
	assert result["warnings"] == restoreErrors
	assert "groups_restored" not in result
	assert "player_states_restored" not in result


## @brief			Wait for real playback and retry a pause that did not take effect.
@pytest.mark.parametrize(
	("scenario", "expectedActions"),
	[("success", [2]), ("retry", [2, 5]), ("transient_pause", [2, 5])],
)
def test_waitsForAmazonPlaybackBeforePausing(playbackScript, scenario, expectedActions):
	clock = [0]
	actions = []

	## @brief		Simulate delayed playback and an optional failed pause.
	# @param _ip	Unused device address.
	# @return		Simulated WiiM playback status.
	def deviceStatus(_ip):
		if clock[0] < 2:
			return "load"
		if scenario == "transient_pause" and actions and clock[0] == 3:
			return "pause"
		if not actions or (scenario != "success" and len(actions) < 2):
			return "play"
		return "pause"

	## @brief			Record pause attempts at the simulated time.
	# @param domain		Home Assistant service domain.
	# @param action		Home Assistant service action.
	# @param kwargs		Service arguments.
	def callService(domain, action, **kwargs):
		assert (domain, action) == ("media_player", "media_pause")
		actions.append(clock[0])

	playbackScript["time"] = types.SimpleNamespace(monotonic=lambda: clock[0])
	playbackScript["task"] = types.SimpleNamespace(
		sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds)
	)
	playbackScript["service"] = types.SimpleNamespace(call=callService)
	playbackScript["getWiiMPlaybackStatus"] = deviceStatus
	snapshot = {
		"entity_id": "media_player.test", "ip_address": "192.168.1.10",
		"state": "paused", "source": "Amazon", "native_queue": {"index": 1},
	}
	warnings = []

	playbackScript["restorePlayerTransportState"](snapshot, warnings, queueRestored=True)

	assert actions == expectedActions
	assert clock[0] == expectedActions[-1] + 4
	assert warnings == []


## @brief			Report a start timeout or status error while still attempting a pause.
@pytest.mark.parametrize("unavailable", [False, True])
def test_warnsWhenAmazonPlaybackCannotBeConfirmed(playbackScript, unavailable):
	clock = [0]
	actions = []

	## @brief		Simulate an unavailable device or one still loading.
	# @param _ip	Unused device address.
	# @return		The loading status when the device is available.
	# @throws		RuntimeError when the device is unavailable.
	def deviceStatus(_ip):
		if unavailable:
			raise RuntimeError("Status unavailable")
		return "load"

	playbackScript["time"] = types.SimpleNamespace(monotonic=lambda: clock[0])
	playbackScript["task"] = types.SimpleNamespace(
		sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds)
	)
	playbackScript["service"] = types.SimpleNamespace(
		call=lambda _domain, action, **_kwargs: actions.append(action)
	)
	playbackScript["getWiiMPlaybackStatus"] = deviceStatus
	playbackScript["log"] = types.SimpleNamespace(error=lambda *_args: None)
	snapshot = {
		"entity_id": "media_player.test", "ip_address": "192.168.1.10",
		"state": "paused", "source": "Amazon", "native_queue": {"index": 1},
	}
	warnings = []

	playbackScript["restorePlayerTransportState"](snapshot, warnings, queueRestored=True)

	assert actions == ["media_pause"]
	assert len(warnings) == 1
	assert "playback" in warnings[0].lower()
	assert clock[0] == (0 if unavailable else 15)


## @brief			Preserve immediate pause for other sources and unrestored queues.
@pytest.mark.parametrize(
	("source", "queueRestored", "nativeQueue"),
	[("Radio", True, True), ("Amazon", False, True), ("Amazon", True, False)],
)
def test_keepsOtherPausePathsUnchanged(playbackScript, source, queueRestored, nativeQueue):
	actions = []
	playbackScript["service"] = types.SimpleNamespace(
		call=lambda _domain, action, **_kwargs: actions.append(action)
	)
	snapshot = {
		"entity_id": "media_player.test", "state": "paused", "source": source,
		"native_queue": {"index": 1} if nativeQueue else None,
	}
	warnings = []

	playbackScript["restorePlayerTransportState"](snapshot, warnings, queueRestored)

	assert actions == ["media_pause"]
	assert warnings == []


## @brief			Stop retrying and warn when the player keeps playing.
def test_warnsWhenBothAmazonPauseAttemptsFail(playbackScript):
	clock = [0]
	actions = []
	playbackScript["time"] = types.SimpleNamespace(monotonic=lambda: clock[0])
	playbackScript["task"] = types.SimpleNamespace(
		sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds)
	)
	playbackScript["service"] = types.SimpleNamespace(
		call=lambda _domain, _action, **_kwargs: actions.append(clock[0])
	)
	playbackScript["getWiiMPlaybackStatus"] = lambda _ip: "play"
	playbackScript["log"] = types.SimpleNamespace(error=lambda *_args: None)
	snapshot = {
		"entity_id": "media_player.test", "ip_address": "192.168.1.10",
		"state": "paused", "source": "Amazon", "native_queue": {"index": 1},
	}
	warnings = []

	playbackScript["restorePlayerTransportState"](snapshot, warnings, queueRestored=True)

	assert actions == [0, 3]
	assert clock[0] == 15
	assert len(warnings) == 1
	assert "playback" in warnings[0].lower()


## @brief			Reject a missing or invalid device playback status.
@pytest.mark.parametrize("response", [b'{}', b'{"status": null}', b'not json'])
def test_rejectsInvalidDevicePlaybackStatus(playbackScript, monkeypatch, response):
	monkeypatch.setattr("urllib.request.urlopen", lambda *_args, **_kwargs: io.BytesIO(response))

	with pytest.raises(RuntimeError, match="playback status"):
		playbackScript["getWiiMPlaybackStatus"]("192.168.1.10")


## @brief			Read the status from the WiiM device's player-status response.
def test_readsDevicePlaybackStatus(playbackScript, monkeypatch):
	requests = []

	## @brief			Record the status request and return a simulated response.
	# @param url		Device API URL.
	# @param kwargs		Request options.
	# @return			JSON response stream.
	def requestStatus(url, **kwargs):
		requests.append((url, kwargs["timeout"]))
		return io.BytesIO(b'{"status": "load"}')

	monkeypatch.setattr("urllib.request.urlopen", requestStatus)
	assert playbackScript["getWiiMPlaybackStatus"]("192.168.1.10") == "load"
	assert requests == [("https://192.168.1.10/httpapi.asp?command=getPlayerStatusEx", 10)]


## @brief			Keep Pyscript validation outside the native status executor.
def test_executorDoesNotCallPyscriptHelpers(playbackScript, monkeypatch):
	async def pyscriptValidate(_ip):
		raise AssertionError("A native executor must not call a Pyscript function")

	playbackScript["validateLocalIPv4"] = pyscriptValidate
	monkeypatch.setattr(
		"urllib.request.urlopen", lambda *_args, **_kwargs: io.BytesIO(b'{"status":"play"}')
	)
	assert playbackScript["readWiiMPlaybackStatus"]("192.168.1.10") == "play"


## @brief			Surface device connection failures as playback status errors.
def test_reportsDevicePlaybackConnectionFailure(playbackScript, monkeypatch):
	def failRequest(*_args, **_kwargs):
		raise urllib.error.URLError("unavailable")

	monkeypatch.setattr("urllib.request.urlopen", failRequest)
	with pytest.raises(RuntimeError, match="Could not read WiiM playback status"):
		playbackScript["getWiiMPlaybackStatus"]("192.168.1.10")


## @brief			Reject an invalid address before starting a device status request.
def test_rejectsInvalidDeviceAddress(playbackScript, monkeypatch):
	monkeypatch.setattr("urllib.request.urlopen", lambda *_args, **_kwargs: pytest.fail("Unexpected request"))
	with pytest.raises(RuntimeError, match="player address is invalid"):
		playbackScript["getWiiMPlaybackStatus"]("127.0.0.1")
