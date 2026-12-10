## @file			test/unit/test_wiim_playback.py
# @brief			Test transfer target snapshots and safe recovery.
# @details			Uses synthetic group states without Home Assistant.

"""Offline tests for shared WiiM playback recovery."""

from types import SimpleNamespace

import pytest


## @brief				Capture a target master without including the source in its group.
# @param playbackScript	Playback module globals.
def test_rejectsSourceInTargetMasterGroup(playbackScript):
	source = "media_player.source"
	target = "media_player.target"
	attributes = {"group_role": "master", "group_members": [target, source]}
	playbackScript["state"] = SimpleNamespace(getattr=lambda _entity: attributes)
	playbackScript["getGroupMaster"] = lambda _entity: target
	playbackScript["getGroupRole"] = lambda entity: "master" if entity == target else "slave"
	playbackScript["validateWiiMEntity"] = lambda *_args: None
	playbackScript["capturePlayerSnapshot"] = lambda *_args: pytest.fail("Unexpected snapshot")

	with pytest.raises(RuntimeError, match="source belongs to the target master's group"):
		playbackScript["captureTransferTarget"](source, target, object())


## @brief				Reject missing or inconsistent group information before transfer.
# @param playbackScript	Playback module globals.
# @param attributes		Target attributes.
@pytest.mark.parametrize(
	"attributes",
	[
		{},
		{"group_role": "solo", "group_members": ["media_player.other"]},
		{"group_role": "slave", "group_members": []},
	],
)
def test_rejectsUnclearTargetGroup(playbackScript, attributes):
	playbackScript["state"] = SimpleNamespace(getattr=lambda _entity: attributes)
	playbackScript["getGroupMaster"] = lambda _entity: None
	with pytest.raises(RuntimeError):
		playbackScript["captureTransferTarget"]("media_player.source", "media_player.target", object())


## @brief				Capture solo, slave and master targets without changing players.
# @param playbackScript	Playback module globals.
# @param role			Original target group role.
@pytest.mark.parametrize("role", ["solo", "slave", "master"])
def test_capturesTargetAndGroup(playbackScript, role):
	target = "media_player.target"
	master = "media_player.master" if role == "slave" else target
	members = [master, target] if role == "slave" else [target, "media_player.other"]
	states = {
		target: {"group_role": role, "group_members": None if role == "solo" else members},
	}
	if role != "solo":
		states[master] = {"group_role": "master", "group_members": members}
	playbackScript["state"] = SimpleNamespace(getattr=lambda entity: states.get(entity))
	playbackScript["getGroupMaster"] = lambda _entity: master
	playbackScript["getGroupRole"] = lambda entity: "master" if entity == master else "slave"
	playbackScript["validateWiiMEntity"] = lambda *_args: None
	snapshot = {"entity_id": target, "group_role": role, "state": "idle"}
	playbackScript["capturePlayerSnapshot"] = lambda _target, _role: snapshot

	saved = playbackScript["captureTransferTarget"]("media_player.source", target, object())

	assert saved["snapshot"] == snapshot
	assert saved["group"] == (None if role == "solo" else {"master": master, "members": members})


## @brief				Reject target playback states without a supported restoration path.
# @param playbackScript	Playback module globals.
def test_rejectsUnrestorablePlaybackState(playbackScript):
	target = "media_player.target"
	playbackScript["state"] = SimpleNamespace(getattr=lambda _entity: {"group_role": "solo"})
	playbackScript["capturePlayerSnapshot"] = lambda _target, _role: {
		"entity_id": target, "group_role": "solo", "state": "buffering",
	}
	with pytest.raises(RuntimeError, match="playback state cannot be restored"):
		playbackScript["captureTransferTarget"]("media_player.source", target, object())


## @brief				Rejoin a detached target without rebuilding its previous group.
# @param playbackScript	Playback module globals.
# @param otherMembers	Other members remaining with the group master.
@pytest.mark.parametrize("otherMembers", [[], ["media_player.other"]])
def test_rejoinsDetachedTarget(playbackScript, otherMembers):
	master = "media_player.master"
	target = "media_player.target"
	members = [master, target] + otherMembers
	states = {
		target: {"group_role": "solo", "group_members": None},
		master: {
			"group_role": "master" if otherMembers else "solo",
			"group_members": [master] + otherMembers if otherMembers else None,
		},
	}
	calls = []
	playbackScript["state"] = SimpleNamespace(getattr=lambda entity: states[entity])
	playbackScript["waitForGroupSolo"] = lambda _entity, _timeout: None
	playbackScript["service"] = SimpleNamespace(call=lambda *args, **kwargs: calls.append((args, kwargs)))
	playbackScript["waitForGroupMembers"] = lambda *args, **kwargs: calls.append((args, kwargs))
	saved = {
		"snapshot": {"entity_id": target, "group_role": "slave"},
		"group": {"master": master, "members": members},
	}

	assert playbackScript["restoreTransferTarget"](saved) == []
	assert calls == [
		(("media_player", "join"), {"entity_id": master, "group_members": [target], "blocking": True}),
		((master, members, 45), {"exact": True}),
	]


## @brief				Do not overwrite a group changed by another operation.
# @param playbackScript	Playback module globals.
def test_refusesToRejoinChangedGroup(playbackScript):
	master = "media_player.master"
	target = "media_player.target"
	states = {
		target: {"group_role": "solo"},
		master: {"group_role": "master", "group_members": [master, "media_player.new"]},
	}
	playbackScript["state"] = SimpleNamespace(getattr=lambda entity: states[entity])
	playbackScript["waitForGroupSolo"] = lambda _entity, _timeout: None
	playbackScript["service"] = SimpleNamespace(call=lambda *_args, **_kwargs: pytest.fail("Unexpected join"))
	saved = {
		"snapshot": {"entity_id": target, "group_role": "slave"},
		"group": {"master": master, "members": [master, target]},
	}
	with pytest.raises(RuntimeError, match="previous group changed"):
		playbackScript["restoreTransferTarget"](saved)


## @brief				Do not assume stale grouped data confirms target recovery.
# @param playbackScript	Playback module globals.
def test_waitsForDetachedTargetBeforeRejoining(playbackScript):
	target = "media_player.target"
	playbackScript["state"] = SimpleNamespace(getattr=lambda _entity: {"group_role": "slave"})

	def failWait(_entity, _timeout):
		raise TimeoutError("Target separation was not confirmed")

	playbackScript["waitForGroupSolo"] = failWait
	playbackScript["service"] = SimpleNamespace(call=lambda *_args, **_kwargs: pytest.fail("Unexpected join"))
	saved = {
		"snapshot": {"entity_id": target, "group_role": "slave"},
		"group": {"master": "media_player.master", "members": ["media_player.master", target]},
	}
	with pytest.raises(TimeoutError, match="separation was not confirmed"):
		playbackScript["restoreTransferTarget"](saved)


## @brief				Wait for a delayed group-master update before rejoining the target.
# @param playbackScript	Playback module globals.
def test_waitsForPreviousGroupToSettle(playbackScript):
	master = "media_player.master"
	target = "media_player.target"
	clock = [0]
	calls = []

	def attributes(entity):
		if entity == target:
			return {"group_role": "solo"}
		if clock[0] < 2:
			return {"group_role": "master", "group_members": [master, target]}
		return {"group_role": "solo"}

	playbackScript["state"] = SimpleNamespace(getattr=attributes)
	playbackScript["time"] = SimpleNamespace(monotonic=lambda: clock[0])
	playbackScript["task"] = SimpleNamespace(
		sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds)
	)
	playbackScript["waitForGroupSolo"] = lambda _entity, _timeout: None
	playbackScript["waitForGroupMembers"] = lambda *_args, **_kwargs: None
	playbackScript["service"] = SimpleNamespace(call=lambda *args, **kwargs: calls.append((args, kwargs)))
	saved = {
		"snapshot": {"entity_id": target, "group_role": "slave"},
		"group": {"master": master, "members": [master, target]},
	}

	assert playbackScript["restoreTransferTarget"](saved) == []
	assert clock[0] == 2
	assert calls[0][0] == ("media_player", "join")


## @brief				Restore playback for solo players and unchanged group masters.
# @param playbackScript	Playback module globals.
# @param grouped		Whether the target was a group master.
@pytest.mark.parametrize("grouped", [False, True])
def test_restoresTargetPlayback(playbackScript, grouped):
	target = "media_player.target"
	members = [target, "media_player.other"]
	role = "master" if grouped else "solo"
	snapshot = {"entity_id": target, "group_role": role}
	saved = {"snapshot": snapshot, "group": {"members": members} if grouped else None}
	playbackScript["state"] = SimpleNamespace(getattr=lambda _entity: {
		"group_role": role, "group_members": members if grouped else None,
	})
	restored = []
	playbackScript["restorePlayerPlayback"] = lambda item, _errors: restored.append(item)

	assert playbackScript["restoreTransferTarget"](saved) == []
	assert restored == [snapshot]


## @brief				Report when restored paused playback does not remain paused.
# @param playbackScript	Playback module globals.
def test_warnsWhenRestoredPauseIsUnconfirmed(playbackScript):
	target = "media_player.target"
	saved = {"snapshot": {"entity_id": target, "group_role": "solo", "state": "paused"}, "group": None}
	playbackScript["state"] = SimpleNamespace(getattr=lambda _entity: {"group_role": "solo"})
	playbackScript["restorePlayerPlayback"] = lambda _snapshot, _errors: None

	def failPause(_entity):
		raise TimeoutError("Pause did not settle")

	playbackScript["waitForStablePause"] = failPause
	assert playbackScript["restoreTransferTarget"](saved) == ["Pause did not settle"]


## @brief				Preserve original errors and never roll back an uncertain source action.
# @param playbackScript	Playback module globals.
# @param progress		Commands attempted before the simulated failure.
# @param restores		Whether recovery is expected.
@pytest.mark.parametrize(
	("progress", "restores"),
	[({}, False), ({"target_action_started": True}, True),
	 ({"target_action_started": True, "source_action_started": True}, False)],
)
def test_recoversOnlyBeforeSourceAction(playbackScript, progress, restores):
	attempts = []
	playbackScript["restoreTransferTarget"] = lambda saved: attempts.append(saved) or []
	saved = {"saved": True}
	with pytest.raises(RuntimeError, match="original failure"):
		playbackScript["recoverTransferFailure"](RuntimeError("original failure"), progress, saved)
	assert attempts == ([saved] if restores else [])


## @brief				Include both transfer and recovery failures in the raised error.
# @param playbackScript	Playback module globals.
def test_reportsRecoveryFailure(playbackScript):
	def failRecovery(_saved):
		raise RuntimeError("recovery failed")

	playbackScript["restoreTransferTarget"] = failRecovery
	playbackScript["log"] = SimpleNamespace(error=lambda *_args: None)
	with pytest.raises(RuntimeError, match="original failure.*recovery failed"):
		playbackScript["recoverTransferFailure"](
			RuntimeError("original failure"), {"target_action_started": True}, {}
		)
