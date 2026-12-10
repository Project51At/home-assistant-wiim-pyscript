## @file			test/unit/test_integration_test_tools.py
# @brief			Tests for integration queue readiness and report generation.
# @details			Uses synthetic states and reports without contacting Home Assistant.

"""Tests for integration test helpers."""

import importlib.util
import sys
import xml.etree.ElementTree as elementTree
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

integrationDir = Path(__file__).resolve().parents[1] / "integration"


## @brief			Load an integration test module from its path.
# @param name		Module name.
# @param path		Module path.
# @return			Loaded module.
def loadModule(name, path):
	spec = importlib.util.spec_from_file_location(name, path)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


## @brief			Poll until the source, track and queue length have all settled.
def test_waitsForCompleteAmazonQueue(monkeypatch):
	services = loadModule("integration_services", integrationDir / "test_wiim_services.py")
	states = [
		{"state": "playing", "attributes": {"source": "Network", "queue_count": 4, "queue_position": 1}},
		{"state": "playing", "attributes": {"source": "Amazon", "queue_count": 2, "queue_position": 1}},
		{"state": "playing", "attributes": {"source": "Amazon", "queue_count": 4, "queue_position": 1}},
	]
	requested = []

	## @brief		Return the next synthetic state.
	def fakeRequest(method, path):
		requested.append(path)
		return states[len(requested) - 1]

	monkeypatch.setattr(services, "haRequest", fakeRequest)
	monkeypatch.setattr(services.time, "sleep", lambda _: None)
	assert services.waitForAmazonQueue("media_player.test", 1, 4, "Not ready") == states[-1]
	assert len(requested) == 3


## @brief			A queue that never reaches the requested source still fails.
def test_rejectsUnreadyAmazonQueue(monkeypatch):
	services = loadModule("integration_services", integrationDir / "test_wiim_services.py")
	state = {"state": "playing", "attributes": {"source": "Network", "queue_count": 4, "queue_position": 1}}
	clock = iter((0, 26))
	with monkeypatch.context() as scoped:
		scoped.setattr(services, "haRequest", lambda method, path: state)
		scoped.setattr(services.time, "monotonic", lambda: next(clock))
		with pytest.raises(AssertionError, match="Not ready"):
			services.waitForAmazonQueue("media_player.test", 1, 4, "Not ready")


## @brief			Require both change permission and the dedicated doorbell opt-in.
@pytest.mark.parametrize(
	("allowChanges", "doorbellOptIn", "skipped"),
	[("0", "0", True), ("1", "0", True), ("0", "1", True), ("1", "1", False)],
)
def test_doorbellRequiresBothOptIns(monkeypatch, allowChanges, doorbellOptIn, skipped):
	monkeypatch.setenv("WIIM_TEST_ALLOW_CHANGES", allowChanges)
	monkeypatch.setenv("WIIM_TEST_DOORBELL", doorbellOptIn)
	services = loadModule("integration_services", integrationDir / "test_wiim_services.py")
	marks = services.TestWiiMDoorbellRestoration.pytestmark
	assert any(mark.name == "skipif" and mark.args[0] == skipped for mark in marks)


## @brief			Match restored grouping, volume and paused Amazon queue.
@pytest.mark.parametrize(
	("field", "value"),
	[
		("group_role", "solo"),
		("group_members", ["media_player.source"]),
		("volume_level", 0.9),
		("source", "Radio"),
		("queue_count", 3),
		("queue_position", 2),
	],
)
def test_doorbellRestorationRejectsChangedState(field, value):
	services = loadModule("integration_services", integrationDir / "test_wiim_services.py")
	before = {
		"state": "paused",
		"attributes": {
			"group_role": "master",
			"group_members": ["media_player.source", "media_player.target"],
			"volume_level": 0.25,
			"source": "Amazon",
			"queue_count": 4,
			"queue_position": 1,
		},
	}
	after = deepcopy(before)
	assert services.matchesDoorbellRestoration(before, after, True)
	after["attributes"][field] = value
	assert not services.matchesDoorbellRestoration(before, after, True)


## @brief			Run the doorbell integration scenario against synthetic player states.
def test_doorbellScenarioChecksAllOriginalGroupMembers(monkeypatch):
	services = loadModule("integration_services", integrationDir / "test_wiim_services.py")
	source = "media_player.source"
	target = "media_player.target"
	extra = "media_player.extra"
	members = [source, target, extra]
	states = {
		source: {
			"state": "paused",
			"attributes": {
				"group_role": "master", "group_members": members, "volume_level": 0.25,
				"source": "Amazon", "queue_count": 4, "queue_position": 1,
			},
		},
		target: {"state": "paused", "attributes": {"group_role": "slave", "volume_level": 0.3}},
		extra: {"state": "paused", "attributes": {"group_role": "slave", "volume_level": 0.4}},
	}
	monkeypatch.setattr(services, "transferSource", source)
	monkeypatch.setattr(services, "transferTarget", target)
	monkeypatch.setattr(services, "doorbellMedia", "http://example.test/sound")
	monkeypatch.setattr(
		services, "haRequest", lambda method, path: deepcopy(states[path.rsplit("/", 1)[-1]])
	)
	calls = []

	## @brief			Return a successful synthetic doorbell response.
	def fakeCall(name, **kwargs):
		calls.append((name, kwargs))
		return {"warnings": [], "groups_restore_attempted": [source]}

	checked = []

	## @brief			Check the requested condition against the synthetic restored state.
	def fakeWait(entityId, condition, message, timeout):
		checked.append(entityId)
		assert condition(states[entityId]), message

	monkeypatch.setattr(services, "callService", fakeCall)
	monkeypatch.setattr(services, "waitForState", fakeWait)
	services.TestWiiMDoorbellRestoration().test_restoresPausedAmazonGroup()
	assert calls[0][0] == "wiim_doorbell"
	assert calls[0][1]["players"] == [source, target]
	assert checked == members


## @brief			Do not start a doorbell when the prepared queue is not paused.
def test_doorbellRejectsUnpreparedPlayback(monkeypatch):
	services = loadModule("integration_services", integrationDir / "test_wiim_services.py")
	source = "media_player.source"
	target = "media_player.target"
	monkeypatch.setattr(services, "transferSource", source)
	monkeypatch.setattr(services, "transferTarget", target)
	monkeypatch.setattr(services, "doorbellMedia", "http://example.test/sound")
	monkeypatch.setattr(services, "haRequest", lambda method, path: {
		"state": "playing",
		"attributes": {"group_role": "master", "group_members": [source, target]},
	})
	calls = []
	monkeypatch.setattr(services, "callService", lambda *args, **kwargs: calls.append(args))
	with pytest.raises(AssertionError, match="Pause an Amazon queue"):
		services.TestWiiMDoorbellRestoration().test_restoresPausedAmazonGroup()
	assert calls == []


## @brief			Require both change permission and the dedicated radio opt-in.
@pytest.mark.parametrize(
	("allowChanges", "radioOptIn", "skipped"),
	[("0", "0", True), ("1", "0", True), ("0", "1", True), ("1", "1", False)],
)
def test_radioRequiresBothOptIns(monkeypatch, allowChanges, radioOptIn, skipped):
	monkeypatch.setenv("WIIM_TEST_ALLOW_CHANGES", allowChanges)
	monkeypatch.setenv("WIIM_TEST_RADIO", radioOptIn)
	services = loadModule("integration_services", integrationDir / "test_wiim_services.py")
	marks = services.TestWiiMRadioTransfer.pytestmark
	assert any(mark.name == "skipif" and mark.args[0] == skipped for mark in marks)


## @brief			Prepare only the selected players and start the configured radio broadcast.
@pytest.mark.parametrize(("features", "wakeAction"), [(128, "turn_on"), (16384, "media_play")])
def test_preparesConfiguredRadioScenario(monkeypatch, features, wakeAction):
	services = loadModule("integration_services", integrationDir / "test_wiim_services.py")
	source = "media_player.source"
	target = "media_player.target"
	uri = "https://example.test/stream?one=1&two=2"
	monkeypatch.setattr(services, "transferSource", source)
	monkeypatch.setattr(services, "transferTarget", target)
	monkeypatch.setattr(services, "transferVolume", 20)
	monkeypatch.setattr(services, "radioUri", uri)
	monkeypatch.setattr(services, "radioMime", "audio/mpeg")
	states = {
		source: {"state": "idle", "attributes": {"group_role": "master", "ip_address": "192.168.1.11"}},
		target: {"state": "off", "attributes": {
			"group_role": "slave", "ip_address": "192.168.1.12", "supported_features": features,
		}},
	}
	calls = []

	## @brief		Emulate Home Assistant player state changes.
	def fakeRequest(method, path, payload=None):
		if method == "GET":
			return deepcopy(states[path.rsplit("/", 1)[-1]])
		calls.append((path, payload))
		player = states[payload["entity_id"]]
		if path.endswith("/turn_on") or path.endswith("/media_play"):
			player["state"] = "idle"
		elif path.endswith("/unjoin"):
			player["attributes"]["group_role"] = "solo"
		return []

	transport = []
	metadata = {}
	statuses = iter(("load", "play"))
	monkeypatch.setitem(
		sys.modules, "wiim_playlist",
		SimpleNamespace(playerStatus=lambda ip: next(statuses)),
	)
	monkeypatch.setattr(services.time, "sleep", lambda _: None)

	## @brief		Emulate UPnP transport actions and expose the requested radio metadata.
	def fakeSoap(ip, service, action, arguments):
		transport.append((ip, action, arguments))
		if action == "SetAVTransportURI":
			metadata["value"] = arguments["CurrentURIMetaData"]
			root = elementTree.fromstring(metadata["value"])
			assert root.findtext(".//{*}class").endswith("audioBroadcast")
			assert root.find(".//{*}res").get("protocolInfo") == "http-get:*:audio/mpeg:*"
			assert root.findtext(".//{*}res") == uri
		elif action == "Play":
			states[source]["state"] = "playing"
		elif action == "GetPositionInfo":
			response = elementTree.Element("response")
			elementTree.SubElement(response, "TrackURI").text = "https://example.test/redirected-stream"
			elementTree.SubElement(response, "TrackMetaData").text = metadata["value"]
			return response
		return elementTree.Element("response")

	monkeypatch.setattr(services, "haRequest", fakeRequest)
	monkeypatch.setattr(services, "soap", fakeSoap)
	services.prepareRadioScenario()
	assert [(path.rsplit("/", 1)[-1], data["entity_id"]) for path, data in calls] == [
		(wakeAction, target), ("unjoin", target), ("volume_set", target),
		("unjoin", source), ("volume_set", source),
	]
	assert [data["volume_level"] for path, data in calls if path.endswith("/volume_set")] == [0.2, 0.2]
	assert [action for _, action, _ in transport] == [
		"SetAVTransportURI", "Play", "GetPositionInfo", "GetPositionInfo",
	]
	assert all(ip == "192.168.1.11" for ip, _, _ in transport)


## @brief			Reject invalid radio settings before changing any player.
@pytest.mark.parametrize(
	("uri", "mime", "volume"),
	[("", "audio/mpeg", 20), ("https://example.test/stream", "text/html", 20),
		("https://example.test/stream", "audio/mpeg", 101)],
)
def test_radioPreparationRejectsInvalidSettings(monkeypatch, uri, mime, volume):
	services = loadModule("integration_services", integrationDir / "test_wiim_services.py")
	monkeypatch.setattr(services, "transferSource", "media_player.source")
	monkeypatch.setattr(services, "transferTarget", "media_player.target")
	monkeypatch.setattr(services, "transferVolume", volume)
	monkeypatch.setattr(services, "radioUri", uri)
	monkeypatch.setattr(services, "radioMime", mime)
	monkeypatch.setattr(services, "haRequest", lambda *args, **kwargs: pytest.fail("Unexpected HA call"))
	with pytest.raises(ValueError):
		services.prepareRadioScenario()


## @brief			Automatically prepare radio only when the profile enables it.
def test_radioScenarioRunsAutomaticPreparation(monkeypatch):
	services = loadModule("integration_services", integrationDir / "test_wiim_services.py")
	monkeypatch.setattr(services, "radioAutoPrepare", True)

	## @brief		Stop before the transfer after confirming that preparation was called.
	def fakePrepare():
		raise RuntimeError("Preparation invoked")

	monkeypatch.setattr(services, "prepareRadioScenario", fakePrepare)
	with pytest.raises(RuntimeError, match="Preparation invoked"):
		services.TestWiiMRadioTransfer().test_transfersRadioToStandalonePlayer()


## @brief			Prepare the saved Amazon queue in the requested group and pause when required.
@pytest.mark.parametrize("paused", [False, True])
def test_preparesAmazonTestGroup(monkeypatch, paused):
	services = loadModule("integration_services", integrationDir / "test_wiim_services.py")
	source = "media_player.source"
	target = "media_player.target"
	members = [source, target]
	monkeypatch.setattr(services, "transferSource", source)
	calls = []
	statuses = iter(("play", "pause", "pause"))
	playlist = SimpleNamespace(
		playlistFile=lambda: SimpleNamespace(is_file=lambda: True),
		trackCount=lambda: 3,
		restore=lambda entityId, index: calls.append(("restore", entityId, index)),
		playerStatus=lambda ip: next(statuses),
	)
	monkeypatch.setattr(services, "playlistTools", lambda: playlist)
	monkeypatch.setattr(services, "prepareStandalonePlayers", lambda ids: {
		entityId: "192.168.1.11" for entityId in ids
	})
	monkeypatch.setattr(services, "waitForState", lambda *args, **kwargs: None)
	monkeypatch.setattr(
		services, "waitForAmazonQueue",
		lambda entityId, index, count, message: calls.append(("ready", entityId, index, count)),
	)

	## @brief		Record group and pause actions without contacting Home Assistant.
	def fakeRequest(method, path, payload=None):
		if method == "GET":
			return {"state": "paused"}
		calls.append((path.rsplit("/", 1)[-1], payload))

	monkeypatch.setattr(services, "haRequest", fakeRequest)
	if paused:
		clock = iter((0, 0, 2, 3, 6))
		monkeypatch.setattr(services.time, "monotonic", lambda: next(clock))
		monkeypatch.setattr(services.time, "sleep", lambda _: None)
	services.prepareAmazonGroup(members, paused)
	assert calls[0] == ("join", {"entity_id": source, "group_members": [target]})
	assert ("restore", source, 1) in calls
	assert ("ready", source, 1, 3) in calls
	assert len([call for call in calls if call[0] == "media_pause"]) == (2 if paused else 0)


## @brief			A missing Amazon queue must fail before any player changes.
def test_rejectsAmazonPreparationWithoutSavedQueue(monkeypatch):
	services = loadModule("integration_services", integrationDir / "test_wiim_services.py")
	monkeypatch.setattr(services, "transferSource", "media_player.source")
	monkeypatch.setattr(
		services, "playlistTools",
		lambda: SimpleNamespace(playlistFile=lambda: SimpleNamespace(is_file=lambda: False)),
	)
	monkeypatch.setattr(
		services, "prepareStandalonePlayers", lambda ids: pytest.fail("Unexpected player changes")
	)
	with pytest.raises(RuntimeError, match="Save an Amazon test queue"):
		services.prepareAmazonGroup(["media_player.source", "media_player.target"], True)


## @brief			Each enabled automatic scenario starts its own preparation before its test.
@pytest.mark.parametrize("scenario", ["doorbell", "general", "reassign"])
def test_scenarioInvokesItsAutomaticPreparation(monkeypatch, scenario):
	services = loadModule("integration_services", integrationDir / "test_wiim_services.py")
	source = "media_player.source"
	target = "media_player.target"
	monkeypatch.setattr(services, "transferSource", source)
	monkeypatch.setattr(services, "transferTarget", target)
	monkeypatch.setattr(services, "doorbellMedia", "http://example.test/sound")
	monkeypatch.setattr(services, "doorbellMembers", f"{source},{target}")
	monkeypatch.setattr(services, "reassignMembers", f"{source},{target},media_player.third")

	## @brief		Stop before running the live test.
	def fakePrepare(*args):
		raise RuntimeError("Preparation invoked")

	if scenario == "doorbell":
		monkeypatch.setattr(services, "doorbellAutoPrepare", True)
		monkeypatch.setattr(services, "prepareAmazonGroup", fakePrepare)
		test = services.TestWiiMDoorbellRestoration().test_restoresPausedAmazonGroup
	elif scenario == "general":
		monkeypatch.setattr(services, "generalQueueAutoPrepare", True)
		monkeypatch.setattr(services, "prepareGeneralQueueScenario", fakePrepare)
		test = services.TestWiiMGeneralQueueTransfer().test_transfersCompleteGeneralQueue
	else:
		monkeypatch.setattr(services, "reassignAutoPrepare", True)
		monkeypatch.setattr(services, "prepareAmazonGroup", fakePrepare)
		test = services.TestWiiMReassign().test_reassignsPlayingGroup
	with pytest.raises(RuntimeError, match="Preparation invoked"):
		test()


## @brief			Reject a restored general queue that differs from the saved test queue.
@pytest.mark.parametrize("matching", [True, False])
def test_preparesAndVerifiesGeneralQueue(monkeypatch, tmp_path, matching):
	services = loadModule("integration_services", integrationDir / "test_wiim_services.py")
	source = "media_player.source"
	target = "media_player.target"
	monkeypatch.setattr(services, "transferSource", source)
	monkeypatch.setattr(services, "transferTarget", target)
	path = tmp_path / "general_playlist.xml"
	path.write_text(
		"<Queue><ListName>Example</ListName><Tracks>"
		"<Track><URL>one</URL><Metadata>one</Metadata></Track>"
		"<Track><URL>two</URL><Metadata>two</Metadata></Track></Tracks></Queue>",
		encoding="utf-8",
	)
	restored = []
	monkeypatch.setattr(services, "playlistTools", lambda: SimpleNamespace(
		generalPlaylistFile=lambda: path,
		restore=lambda entityId, index, saved: restored.append((entityId, index, saved)),
	))
	monkeypatch.setattr(services, "prepareStandalonePlayers", lambda ids: {source: "192.168.1.11"})
	monkeypatch.setattr(services, "waitForState", lambda *args, **kwargs: None)
	monkeypatch.setattr(services, "readGeneralQueue", lambda ip: {
		"uris": ["one", "two"] if matching else ["other", "two"],
		"index": 1, "hasSearchUrl": False,
	})
	if matching:
		services.prepareGeneralQueueScenario()
	else:
		clock = iter((0, 61))
		monkeypatch.setattr(services.time, "monotonic", lambda: next(clock))
		with pytest.raises(RuntimeError, match="does not match"):
			services.prepareGeneralQueueScenario()
	assert restored == [(source, 1, path)]


## @brief			Accept matching radio streams and reject a different target stream.
@pytest.mark.parametrize("sameStream", [True, False])
def test_radioScenarioChecksActualStreams(monkeypatch, sameStream):
	services = loadModule("integration_services", integrationDir / "test_wiim_services.py")
	source = "media_player.source"
	target = "media_player.target"
	sourceIp = "192.168.1.11"
	targetIp = "192.168.1.12"
	states = {
		source: {"state": "playing", "attributes": {"group_role": "solo", "ip_address": sourceIp}},
		target: {"state": "idle", "attributes": {"group_role": "solo", "ip_address": targetIp}},
	}
	monkeypatch.setattr(services, "transferSource", source)
	monkeypatch.setattr(services, "transferTarget", target)
	monkeypatch.setattr(services, "radioAutoPrepare", False)
	monkeypatch.setattr(
		services, "haRequest", lambda method, path: deepcopy(states[path.rsplit("/", 1)[-1]])
	)
	metadata = "<item><class>object.item.audioItem.audioBroadcast</class></item>"
	readIps = []

	## @brief			Return the same synthetic stream on both players.
	def fakeTrack(ip):
		readIps.append(ip)
		uri = (
			"https://example.test/other"
			if ip == targetIp and not sameStream else "https://example.test/stream"
		)
		return (uri, metadata)

	## @brief			Return a successful radio transfer response.
	def fakeCall(name, **kwargs):
		assert name == "wiim_transfer"
		assert kwargs["sourceAction"] == "keep"
		return {"type": "tunein", "sourceAction": "keep", "target_position_ms": 1000}

	monkeypatch.setattr(services, "readRadioTrack", fakeTrack)
	monkeypatch.setattr(services, "callService", fakeCall)
	monkeypatch.setattr(services, "waitForState", lambda *args, **kwargs: None)
	clock = iter((0, 31))
	monkeypatch.setattr(services.time, "monotonic", lambda: next(clock))
	if sameStream:
		services.TestWiiMRadioTransfer().test_transfersRadioToStandalonePlayer()
	else:
		with pytest.raises(AssertionError, match="target did not start"):
			services.TestWiiMRadioTransfer().test_transfersRadioToStandalonePlayer()
	assert readIps == [sourceIp, sourceIp, targetIp]


## @brief			Reject a grouped target before any radio transfer.
def test_radioRejectsGroupedTarget(monkeypatch):
	services = loadModule("integration_services", integrationDir / "test_wiim_services.py")
	source = "media_player.source"
	target = "media_player.target"
	monkeypatch.setattr(services, "transferSource", source)
	monkeypatch.setattr(services, "transferTarget", target)
	monkeypatch.setattr(services, "haRequest", lambda method, path: {
		"state": "playing", "attributes": {"group_role": "slave", "ip_address": "192.168.1.11"},
	})
	calls = []
	monkeypatch.setattr(services, "callService", lambda *args, **kwargs: calls.append(args))
	with pytest.raises(AssertionError, match="standalone"):
		services.TestWiiMRadioTransfer().test_transfersRadioToStandalonePlayer()
	assert calls == []


## @brief			Require both change permission and the dedicated general queue opt-in.
@pytest.mark.parametrize(
	("allowChanges", "queueOptIn", "skipped"),
	[("0", "0", True), ("1", "0", True), ("0", "1", True), ("1", "1", False)],
)
def test_generalQueueRequiresBothOptIns(monkeypatch, allowChanges, queueOptIn, skipped):
	monkeypatch.setenv("WIIM_TEST_ALLOW_CHANGES", allowChanges)
	monkeypatch.setenv("WIIM_TEST_GENERAL_QUEUE", queueOptIn)
	services = loadModule("integration_services", integrationDir / "test_wiim_services.py")
	marks = services.TestWiiMGeneralQueueTransfer.pytestmark
	assert any(mark.name == "skipif" and mark.args[0] == skipped for mark in marks)


## @brief			Verify a complete queue and reject fallback or differing target tracks.
@pytest.mark.parametrize("outcome", ["queue", "fallback", "different"])
def test_generalQueueScenarioVerifiesCompleteQueue(monkeypatch, outcome):
	services = loadModule("integration_services", integrationDir / "test_wiim_services.py")
	source = "media_player.source"
	target = "media_player.target"
	sourceIp = "192.168.1.11"
	targetIp = "192.168.1.12"
	states = {
		source: {"state": "playing", "attributes": {"group_role": "solo", "ip_address": sourceIp}},
		target: {"state": "idle", "attributes": {"group_role": "solo", "ip_address": targetIp}},
	}
	monkeypatch.setattr(services, "transferSource", source)
	monkeypatch.setattr(services, "transferTarget", target)
	monkeypatch.setattr(
		services, "haRequest", lambda method, path: deepcopy(states[path.rsplit("/", 1)[-1]])
	)
	metadata = "<item><class>object.item.audioItem.musicTrack</class></item>"
	monkeypatch.setattr(services, "readRadioTrack", lambda ip: ("https://example.test/one", metadata))
	sourceQueue = {
		"uris": ["https://example.test/one", "https://example.test/two"],
		"index": 1, "hasSearchUrl": False,
	}

	## @brief			Return a synthetic source or target queue.
	def fakeQueue(ip):
		queue = deepcopy(sourceQueue)
		if ip == targetIp and outcome == "different":
			queue["uris"][1] = "https://example.test/other"
		return queue

	## @brief			Simulate a full queue transfer or single-track fallback.
	def fakeCall(name, **kwargs):
		assert name == "wiim_transfer"
		assert kwargs["sourceAction"] == "keep"
		return {
			"type": "queue", "sourceAction": "keep", "track_count": 2,
			"transfer": "track" if outcome == "fallback" else "queue",
		}

	monkeypatch.setattr(services, "readGeneralQueue", fakeQueue)
	monkeypatch.setattr(services, "callService", fakeCall)
	monkeypatch.setattr(services, "waitForState", lambda *args, **kwargs: None)
	if outcome == "queue":
		services.TestWiiMGeneralQueueTransfer().test_transfersCompleteGeneralQueue()
	else:
		with pytest.raises(AssertionError):
			services.TestWiiMGeneralQueueTransfer().test_transfersCompleteGeneralQueue()


## @brief			Read queue and transport positions, rejecting inconsistent player responses.
@pytest.mark.parametrize("mismatch", ["none", "index", "uri"])
def test_readsGeneralQueueWithConsistentPosition(monkeypatch, mismatch):
	services = loadModule("integration_services", integrationDir / "test_wiim_services.py")
	queue = (
		"<PlayList><Tracks><Track1><URL>https://example.test/one</URL></Track1>"
		"<Track2><URL>https://example.test/two</URL></Track2></Tracks></PlayList>"
	)

	## @brief			Return synthetic queue and transport SOAP responses.
	def fakeSoap(ip, service, action, arguments):
		root = elementTree.Element("response")
		if action == "BrowseQueue":
			elementTree.SubElement(root, "QueueContext").text = queue
		elif action == "GetQueueIndex":
			elementTree.SubElement(root, "CurrentIndex").text = "1"
		elif action == "GetPositionInfo":
			elementTree.SubElement(root, "Track").text = "2" if mismatch == "index" else "1"
			elementTree.SubElement(root, "TrackURI").text = (
				"https://example.test/two" if mismatch == "uri" else "https://example.test/one"
			)
		else:
			raise AssertionError("Unexpected SOAP action")
		return root

	monkeypatch.setattr(services, "soap", fakeSoap)
	if mismatch == "none":
		result = services.readGeneralQueue("192.168.1.11")
		assert result["index"] == 1
		assert result["uris"] == ["https://example.test/one", "https://example.test/two"]
	else:
		with pytest.raises(RuntimeError, match="queue position"):
			services.readGeneralQueue("192.168.1.11")


## @brief			Require both change permission and the dedicated reassign opt-in.
@pytest.mark.parametrize(
	("allowChanges", "reassignOptIn", "skipped"),
	[("0", "0", True), ("1", "0", True), ("0", "1", True), ("1", "1", False)],
)
def test_reassignRequiresBothOptIns(monkeypatch, allowChanges, reassignOptIn, skipped):
	monkeypatch.setenv("WIIM_TEST_ALLOW_CHANGES", allowChanges)
	monkeypatch.setenv("WIIM_TEST_REASSIGN", reassignOptIn)
	services = loadModule("integration_services", integrationDir / "test_wiim_services.py")
	marks = services.TestWiiMReassign.pytestmark
	assert any(mark.name == "skipif" and mark.args[0] == skipped for mark in marks)


## @brief			Verify the remaining group and queue after a synthetic reassign.
@pytest.mark.parametrize("outcome", ["success", "wrong_queue", "wrong_group"])
def test_reassignScenarioChecksGroupAndPlayback(monkeypatch, outcome):
	services = loadModule("integration_services", integrationDir / "test_wiim_services.py")
	source = "media_player.source"
	first = "media_player.first"
	second = "media_player.second"
	members = [source, first, second]
	states = {
		source: {
			"state": "playing",
			"attributes": {
				"group_role": "master", "group_members": members, "ip_address": "192.168.1.11",
				"source": "Amazon", "queue_count": 4, "queue_position": 1,
			},
		},
		first: {"state": "playing", "attributes": {"group_role": "slave", "ip_address": "192.168.1.12"}},
		second: {"state": "playing", "attributes": {"group_role": "slave", "ip_address": "192.168.1.13"}},
	}
	restored = {
		source: {"state": "off", "attributes": {"group_role": "solo"}},
		first: {
			"state": "playing",
			"attributes": {
				"group_role": "master", "group_members": [first, second],
				"source": "Amazon", "queue_count": 4, "queue_position": 1,
			},
		},
		second: {"state": "playing", "attributes": {"group_role": "slave"}},
	}
	if outcome == "wrong_queue":
		restored[first]["attributes"]["queue_position"] = 2
	if outcome == "wrong_group":
		restored[first]["attributes"]["group_members"] = [first]
	monkeypatch.setattr(services, "transferSource", source)
	monkeypatch.setattr(services, "reassignMembers", ",".join(members))
	monkeypatch.setattr(
		services, "haRequest", lambda method, path: deepcopy(states[path.rsplit("/", 1)[-1]])
	)
	calls = []

	## @brief			Return a synthetic successful reassign response.
	def fakeCall(name, **kwargs):
		calls.append((name, kwargs))
		return {"new_master": first, "group_rebuilt": True, "player_turned_off": True}

	## @brief			Verify conditions against synthetic post-reassign states.
	def fakeWait(entityId, condition, message, timeout):
		assert condition(restored[entityId]), message

	monkeypatch.setattr(services, "callService", fakeCall)
	monkeypatch.setattr(services, "waitForState", fakeWait)
	if outcome == "success":
		services.TestWiiMReassign().test_reassignsPlayingGroup()
	else:
		with pytest.raises(AssertionError):
			services.TestWiiMReassign().test_reassignsPlayingGroup()
	assert calls[0][0] == "wiim_stop_reassign_device"
	assert calls[0][1]["master_node"] == source


## @brief			Reject an unexpected group member before any reassign operation.
def test_reassignRejectsUnexpectedMember(monkeypatch):
	services = loadModule("integration_services", integrationDir / "test_wiim_services.py")
	source = "media_player.source"
	monkeypatch.setattr(services, "transferSource", source)
	monkeypatch.setattr(
		services, "reassignMembers", ",".join([source, "media_player.one", "media_player.two"])
	)
	monkeypatch.setattr(services, "haRequest", lambda method, path: {
		"state": "playing",
		"attributes": {
			"group_role": "master",
			"group_members": [source, "media_player.one", "media_player.unexpected"],
		},
	})
	calls = []
	monkeypatch.setattr(services, "callService", lambda *args, **kwargs: calls.append(args))
	with pytest.raises(AssertionError, match="group members"):
		services.TestWiiMReassign().test_reassignsPlayingGroup()
	assert calls == []


## @brief			Summarize passed, failed, errored and skipped tests without private details.
def test_writesTestStatuses(tmp_path):
	report = loadModule("integration_report", integrationDir.parent / "tools" / "wiim_test_report.py")
	xmlPath = tmp_path / "results.xml"
	textPath = tmp_path / "report.txt"
	xmlPath.write_text(
		'<testsuites><testsuite><testcase classname="suite" name="pass"/>'
		'<testcase classname="suite" name="fail"><failure>private detail</failure></testcase>'
		'<testcase classname="suite" name="error"><error/></testcase>'
		'<testcase classname="suite" name="skip"><skipped/></testcase>'
		'</testsuite></testsuites>',
		encoding="utf-8",
	)
	report.writeReport(xmlPath, textPath, 1)
	text = textPath.read_text(encoding="utf-8")
	assert "Pytest exit code: 1" in text
	assert "PASSED: suite::pass" in text
	assert "FAILED: suite::fail" in text
	assert "ERROR: suite::error" in text
	assert "SKIPPED: suite::skip" in text
	assert "passed: 1, failed: 1, error: 1, skipped: 1" in text
	assert "private detail" not in text
