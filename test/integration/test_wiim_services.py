## @file			test/integration/test_wiim_services.py
# @brief			Integration tests for the WiiM Pyscript services against a live Home Assistant.
# @details			Required environment variables:
#	HA_URL					Base URL of Home Assistant, e.g. http://192.168.199.90:8123
#	HA_TOKEN				Long-lived access token
#
# Optional:
#	WIIM_TEST_ALLOW_CHANGES	1 also runs tests that change player groups or playback.
#	WIIM_TEST_SOURCE_PLAYER	Player (entity_id) that plays the Amazon Music playlist.
# The queue is stored by test/integration/tools/wiim_playlist.py and restored on the source
# player before every transfer.
#	WIIM_TEST_TARGET_PLAYER	Player (entity_id) the playlist is transferred to.
#	WIIM_TEST_VOLUME		Target volume in percent (default 20).
#	WIIM_TEST_DOORBELL		1 enables the doorbell restoration test when changes are allowed.
#	WIIM_TEST_DOORBELL_MEDIA	Short audio URL or media-source ID reachable by the players.
#	WIIM_TEST_RADIO			1 enables the radio transfer test when changes are allowed.
#	WIIM_TEST_RADIO_AUTO_PREPARE	1 automatically prepares the radio scenario.
#	WIIM_TEST_RADIO_URI		Direct HTTP(S) radio stream URL.
#	WIIM_TEST_RADIO_MIME		Audio MIME type of the radio stream.
#	WIIM_TEST_GENERAL_QUEUE	1 enables the non-Amazon queue transfer test when changes are allowed.
#	WIIM_TEST_REASSIGN		1 enables the reassign test when changes are allowed.
#	WIIM_TEST_REASSIGN_MEMBERS	Comma-separated entity IDs of the entire prepared group.
# The Amazon transfer test needs WIIM_TEST_ALLOW_CHANGES, source and target.
#
# Without HA_URL and HA_TOKEN the whole module is skipped. By default every test
# either only reads state or calls a service with input that is rejected before
# any player is touched. Test names keep the test_ prefix required by pytest.

"""Integration tests for the WiiM Pyscript services against a live Home Assistant."""

import html
import importlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as elementTree
from pathlib import Path

import pytest

sourceDir = Path(__file__).resolve().parents[2] / "src"
if str(sourceDir) not in sys.path:
	sys.path.insert(0, str(sourceDir))

from pyscript.modules.wiim_common import soap, validateLocalIPv4

scriptsDir = Path(__file__).resolve().parent / "tools"

haUrl = os.environ.get("HA_URL", "").rstrip("/")
haToken = os.environ.get("HA_TOKEN", "")
allowChanges = os.environ.get("WIIM_TEST_ALLOW_CHANGES") == "1"
transferSource = os.environ.get("WIIM_TEST_SOURCE_PLAYER", "")
transferTarget = os.environ.get("WIIM_TEST_TARGET_PLAYER", "")
transferVolume = int(os.environ.get("WIIM_TEST_VOLUME") or 20)
doorbellOptIn = os.environ.get("WIIM_TEST_DOORBELL") == "1"
doorbellMedia = os.environ.get("WIIM_TEST_DOORBELL_MEDIA", "")
doorbellAutoPrepare = os.environ.get("WIIM_TEST_DOORBELL_AUTO_PREPARE") == "1"
doorbellMembers = os.environ.get("WIIM_TEST_DOORBELL_MEMBERS", "")
radioOptIn = os.environ.get("WIIM_TEST_RADIO") == "1"
radioAutoPrepare = os.environ.get("WIIM_TEST_RADIO_AUTO_PREPARE") == "1"
radioUri = os.environ.get("WIIM_TEST_RADIO_URI", "")
radioMime = os.environ.get("WIIM_TEST_RADIO_MIME", "")
generalQueueOptIn = os.environ.get("WIIM_TEST_GENERAL_QUEUE") == "1"
generalQueueAutoPrepare = os.environ.get("WIIM_TEST_GENERAL_QUEUE_AUTO_PREPARE") == "1"
reassignOptIn = os.environ.get("WIIM_TEST_REASSIGN") == "1"
reassignAutoPrepare = os.environ.get("WIIM_TEST_REASSIGN_AUTO_PREPARE") == "1"
reassignMembers = os.environ.get("WIIM_TEST_REASSIGN_MEMBERS", "")

pytestmark = pytest.mark.skipif(
	not (haUrl and haToken),
	reason="Set HA_URL and HA_TOKEN to run integration tests against Home Assistant",
)

pyscriptServices = [
	"wiim_doorbell",
	"wiim_stop_reassign_device",
	"wiim_transfer",
	"wiim_transfer_amazon",
	"wiim_unjoin_all",
]
missingPlayer = "media_player.wiim_integration_test_missing"
MEDIA_PLAYER_TURN_ON = 128
MEDIA_PLAYER_PLAY = 16384


## @brief			HTTP error answer from Home Assistant.
class HaError(Exception):
	"""HTTP error answer from Home Assistant."""

	## @brief			Store the HTTP status and body.
	# @param status		HTTP status code.
	# @param body		Response body text.
	def __init__(self, status, body):
		super().__init__(f"HTTP {status}: {body}")
		self.status = status
		self.body = body


## @brief			Call the Home Assistant REST API.
# @param method		HTTP method.
# @param path		Path below the Home Assistant base URL.
# @param payload	Optional JSON body.
# @param timeout	Maximum request time in seconds.
# @return			Decoded JSON response, or None for an empty body.
# @throws			HaError when Home Assistant answers with an HTTP error.
def haRequest(method, path, payload=None, timeout=120):
	"""Call the Home Assistant REST API and return the decoded JSON body."""
	data = json.dumps(payload).encode() if payload is not None else None
	request = urllib.request.Request(
		f"{haUrl}{path}",
		data=data,
		method=method,
		headers={
			"Authorization": f"Bearer {haToken}",
			"Content-Type": "application/json",
		},
	)
	try:
		with urllib.request.urlopen(request, timeout=timeout) as response:
			body = response.read().decode()
	except urllib.error.HTTPError as exc:
		raise HaError(exc.code, exc.read().decode(errors="replace")) from exc
	return json.loads(body) if body else None


## @brief				Call a pyscript service and return its service response.
# @param name			Service name below the pyscript domain.
# @param requestTimeout	Maximum request time in seconds.
# @param data			Service data.
# @return				Service response.
def callService(name, *, requestTimeout=120, **data):
	"""Call a pyscript service and return its service response."""
	result = haRequest(
		"POST", f"/api/services/pyscript/{name}?return_response", data, timeout=requestTimeout
	)
	return result.get("service_response")


## @brief			Assert that a service call fails.
# @details			Home Assistant reports a raised ValueError or RuntimeError as an HTTP error.
# @param name		Service name below the pyscript domain.
# @param data		Service data.
def assertRejected(name, **data):
	"""Assert the service fails with an HTTP error."""
	with pytest.raises(HaError) as excinfo:
		callService(name, **data)
	assert excinfo.value.status in (400, 500)


## @brief				Poll an entity until a condition holds.
# @details				Players update their Home Assistant state with a delay.
# @param entityId		Entity ID to poll.
# @param condition		Function that receives the state and returns True when satisfied.
# @param message		Message for the assertion error.
# @param timeout		Maximum wait in seconds.
# @return				The state that satisfied the condition.
# @throws				AssertionError when the condition does not hold in time.
def waitForState(entityId, condition, message="Condition not met", timeout=25):
	"""Poll an entity until condition(state) holds."""
	deadline = time.monotonic() + timeout
	while True:
		state = haRequest("GET", f"/api/states/{entityId}")
		if condition(state):
			return state
		if time.monotonic() > deadline:
			raise AssertionError(f"{message}: {entityId} is {state['state']} {state['attributes'].get('queue_position')}")
		time.sleep(1)


## @brief			Wait for an Amazon queue to be ready at the requested track.
# @param entityId	Entity ID of the player.
# @param index		Expected 1-based queue position.
# @param count		Expected queue length.
# @param message	Timeout message.
# @return			The state that satisfies all queue conditions.
def waitForAmazonQueue(entityId, index, count, message):
	return waitForState(
		entityId,
		lambda state: state["state"] == "playing"
		and state["attributes"].get("source") == "Amazon"
		and state["attributes"].get("queue_count") == count
		and state["attributes"].get("queue_position") == index,
		message,
	)


## @brief			Check a player's restored grouping, volume and paused master queue.
# @param before		Player state before the doorbell.
# @param after		Current player state.
# @param isMaster	Whether this player owned the original Amazon queue.
# @return			True when the relevant state has been restored.
def matchesDoorbellRestoration(before, after, isMaster):
	previous = before["attributes"]
	current = after["attributes"]
	volume = current.get("volume_level")
	if (
		current.get("group_role") != previous["group_role"]
		or not isinstance(volume, (int, float))
		or not abs(volume - previous["volume_level"]) <= 0.02
	):
		return False
	if not isMaster:
		return True
	return (
		after["state"] == "paused"
		and current.get("source") == previous["source"]
		and current.get("queue_count") == previous["queue_count"]
		and current.get("queue_position") == previous["queue_position"]
		and set(current.get("group_members") or ()) == set(previous["group_members"])
	)


## @brief			Read the current WiiM transport URI and metadata through UPnP.
# @param ip			Validated local player address.
# @return			Tuple of current track URI and metadata.
# @throws			RuntimeError when the player does not expose a current track URI.
def readRadioTrack(ip):
	response = soap(
		ip, "urn:schemas-upnp-org:service:AVTransport:1", "GetPositionInfo", {"InstanceID": 0}
	)
	uri = response.findtext(".//{*}TrackURI")
	if not uri:
		raise RuntimeError("The player did not expose a current track URI.")
	return uri, response.findtext(".//{*}TrackMetaData")


## @brief			Read and validate the current WiiM queue and track position.
# @param ip			Validated local player address.
# @return			Queue track URIs, 1-based position and presence of an Amazon search URL.
# @throws			RuntimeError when the queue or position cannot be verified.
def readGeneralQueue(ip):
	queueService = "urn:schemas-wiimu-com:service:PlayQueue:1"
	response = soap(ip, queueService, "BrowseQueue", {"QueueName": "CurrentQueue"})
	context = response.findtext(".//{*}QueueContext")
	if not context:
		raise RuntimeError("The player did not expose a queue context.")
	try:
		root = elementTree.fromstring(context)
	except elementTree.ParseError as exc:
		raise RuntimeError("The player returned invalid queue XML.") from exc
	tracks = root.find("Tracks")
	if tracks is None or not len(tracks):
		raise RuntimeError("The player did not expose any queue tracks.")
	uris = [track.findtext("URL") for track in tracks]
	if not all(uris):
		raise RuntimeError("The player returned a queue with missing track URIs.")
	indexResponse = soap(ip, queueService, "GetQueueIndex", {"QueueName": "CurrentQueue"})
	position = soap(
		ip, "urn:schemas-upnp-org:service:AVTransport:1", "GetPositionInfo", {"InstanceID": 0}
	)
	try:
		index = int(indexResponse.findtext(".//{*}CurrentIndex"))
		trackIndex = int(position.findtext(".//{*}Track"))
	except (TypeError, ValueError) as exc:
		raise RuntimeError("The player did not expose valid queue positions.") from exc
	if not 1 <= index <= len(uris) or index != trackIndex:
		raise RuntimeError("The player queue positions do not agree.")
	if position.findtext(".//{*}TrackURI") != uris[index - 1]:
		raise RuntimeError("The current track does not match the queue position.")
	return {"uris": uris, "index": index, "hasSearchUrl": bool(root.findtext("./ListInfo/SearchUrl"))}


## @brief			Make selected players standalone and apply the configured volume.
# @param entityIds	Ordered distinct player entity IDs.
# @return			Validated local addresses by player.
def prepareStandalonePlayers(entityIds):
	if not entityIds or len(set(entityIds)) != len(entityIds) or any(
		not entityId.startswith("media_player.") for entityId in entityIds
	):
		raise ValueError("Configure distinct media players")
	if not 0 <= transferVolume <= 100:
		raise ValueError("Configure a volume between 0 and 100")

	players = {}
	for entityId in entityIds:
		player = haRequest("GET", f"/api/states/{entityId}")
		attributes = player["attributes"]
		if player["state"] in (None, "unknown", "unavailable"):
			raise RuntimeError("All test players must be available")
		if attributes.get("group_role") not in ("solo", "master", "slave"):
			raise RuntimeError("A test player's group role is unknown")
		features = attributes.get("supported_features", 0)
		if player["state"] == "off" and (
			not isinstance(features, int) or not features & (MEDIA_PLAYER_TURN_ON | MEDIA_PLAYER_PLAY)
		):
			raise RuntimeError("An off test player supports neither turn on nor playback")
		players[entityId] = validateLocalIPv4(attributes.get("ip_address"))
	if len(set(players.values())) != len(players):
		raise ValueError("The test players must use different addresses")

	for entityId in entityIds:
		player = haRequest("GET", f"/api/states/{entityId}")
		if player["state"] == "off":
			features = player["attributes"].get("supported_features", 0)
			if not isinstance(features, int) or not features & (MEDIA_PLAYER_TURN_ON | MEDIA_PLAYER_PLAY):
				raise RuntimeError("An off test player supports neither turn on nor playback")
			action = "turn_on" if features & MEDIA_PLAYER_TURN_ON else "media_play"
			haRequest("POST", f"/api/services/media_player/{action}", {"entity_id": entityId})
			player = waitForState(
				entityId, lambda state: state["state"] not in ("off", "unknown", "unavailable"),
				"Test player did not turn on", timeout=60,
			)
		if player["attributes"].get("group_role") != "solo":
			haRequest("POST", "/api/services/media_player/unjoin", {"entity_id": entityId})
			waitForState(
				entityId,
				lambda state: state["attributes"].get("group_role") == "solo"
				and not set(state["attributes"].get("group_members") or []) - {entityId},
				"Test player remained grouped", timeout=60,
			)
		haRequest(
			"POST", "/api/services/media_player/volume_set",
			{"entity_id": entityId, "volume_level": transferVolume / 100},
		)
	return players


## @brief			Prepare the configured standalone players and start the configured radio stream.
def prepareRadioScenario():
	parsed = urllib.parse.urlsplit(radioUri)
	if (
		parsed.scheme not in ("http", "https")
		or not parsed.hostname
		or parsed.username is not None
		or parsed.password is not None
		or any(character.isspace() for character in radioUri)
	):
		raise ValueError("Configure a direct HTTP(S) radio stream URL without credentials")
	if not re.fullmatch(r"audio/[A-Za-z0-9.+-]+", radioMime):
		raise ValueError("Configure a valid audio MIME type for the radio stream")
	players = prepareStandalonePlayers([transferTarget, transferSource])

	metadata = (
		'<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
		'xmlns:dc="http://purl.org/dc/elements/1.1/" '
		'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">'
		'<item id="0" parentID="0" restricted="1">'
		"<dc:title>Integration Test Radio</dc:title>"
		"<upnp:class>object.item.audioItem.audioBroadcast</upnp:class>"
		f'<res protocolInfo="http-get:*:{html.escape(radioMime, quote=True)}:*">'
		f"{html.escape(radioUri)}</res></item></DIDL-Lite>"
	)
	service = "urn:schemas-upnp-org:service:AVTransport:1"
	soap(players[transferSource], service, "SetAVTransportURI", {
		"InstanceID": 0, "CurrentURI": radioUri, "CurrentURIMetaData": metadata,
	})
	soap(players[transferSource], service, "Play", {"InstanceID": 0, "Speed": 1})
	waitForState(
		transferSource, lambda state: state["state"] == "playing",
		"Radio source did not start playing", timeout=60,
	)
	if str(scriptsDir) not in sys.path:
		sys.path.insert(0, str(scriptsDir))
	wiimPlaylist = importlib.import_module("wiim_playlist")

	deadline = time.monotonic() + 60
	while True:
		response = soap(players[transferSource], service, "GetPositionInfo", {"InstanceID": 0})
		uri = response.findtext(".//{*}TrackURI")
		trackMetadata = response.findtext(".//{*}TrackMetaData")
		if uri and trackMetadata:
			root = elementTree.fromstring(trackMetadata)
			if (
				root.findtext(".//{*}class", "").lower().endswith("audiobroadcast")
				and (uri == radioUri or root.findtext(".//{*}res") == radioUri)
				and wiimPlaylist.playerStatus(players[transferSource]) == "play"
			):
				return
		if time.monotonic() >= deadline:
			raise AssertionError("The configured radio stream did not become ready")
		time.sleep(1)


## @brief			Load the existing test playlist helper.
# @return			Playlist helper module.
def playlistTools():
	if str(scriptsDir) not in sys.path:
		sys.path.insert(0, str(scriptsDir))
	return importlib.import_module("wiim_playlist")


## @brief			Prepare a standalone source with the profile's saved non-Amazon queue.
def prepareGeneralQueueScenario():
	playlist = playlistTools()
	path = playlist.generalPlaylistFile()
	if not path.is_file():
		raise RuntimeError("Save a non-Amazon test queue before automatic preparation")
	root = elementTree.fromstring(path.read_text(encoding="utf-8"))
	tracks = root.find("Tracks")
	if (
		tracks is None or len(tracks) < 2 or root.findtext("./ListInfo/SearchUrl")
		or not root.findtext("ListName")
	):
		raise ValueError("The saved general queue must contain at least two non-Amazon tracks")
	uris = [track.findtext("URL") for track in tracks]
	if not all(uris) or any(not track.findtext("Metadata") for track in tracks):
		raise ValueError("The saved general queue contains an incomplete track")
	players = prepareStandalonePlayers([transferTarget, transferSource])
	playlist.restore(transferSource, 1, path)
	waitForState(
		transferSource, lambda state: state["state"] == "playing",
		"General queue source did not start playing", timeout=60,
	)
	deadline = time.monotonic() + 60
	lastError = None
	while True:
		try:
			queue = readGeneralQueue(players[transferSource])
		except RuntimeError as exc:
			lastError = exc
		else:
			if not queue["hasSearchUrl"] and queue["uris"] == uris and queue["index"] == 1:
				return
			lastError = None
		if time.monotonic() >= deadline:
			raise RuntimeError("The restored general queue does not match the saved test queue") from lastError
		time.sleep(1)


## @brief			Prepare an Amazon-playing or paused group for a selected scenario.
# @param members	All configured group members, including source.
# @param paused		Whether the source must be paused after restoration.
def prepareAmazonGroup(members, paused):
	if (
		len(members) < 2 or len(set(members)) != len(members)
		or transferSource not in members
		or any(not entityId.startswith("media_player.") for entityId in members)
	):
		raise ValueError("Configure distinct group members including the source")
	playlist = playlistTools()
	if not playlist.playlistFile().is_file():
		raise RuntimeError("Save an Amazon test queue before automatic preparation")
	count = playlist.trackCount()
	if count < 1:
		raise ValueError("The saved Amazon test queue is empty")
	others = [entityId for entityId in members if entityId != transferSource]
	players = prepareStandalonePlayers(others + [transferSource])
	haRequest(
		"POST", "/api/services/media_player/join",
		{"entity_id": transferSource, "group_members": others},
	)
	waitForState(
		transferSource,
		lambda state: state["attributes"].get("group_role") == "master"
		and set(state["attributes"].get("group_members") or []) == set(members),
		"Amazon test group did not form", timeout=60,
	)
	for entityId in others:
		waitForState(
			entityId, lambda state: state["attributes"].get("group_role") == "slave",
			"Amazon test group member did not join", timeout=60,
		)
	playlist.restore(transferSource, 1)
	waitForAmazonQueue(transferSource, 1, count, "Amazon test queue did not start")
	if not paused:
		return
	haRequest("POST", "/api/services/media_player/media_pause", {"entity_id": transferSource})
	deadline = time.monotonic() + 15
	pausedSince = None
	retried = False
	pauseRequestedAt = time.monotonic()
	while True:
		deviceStatus = playlist.playerStatus(players[transferSource])
		state = haRequest("GET", f"/api/states/{transferSource}")
		now = time.monotonic()
		if deviceStatus == "pause" and state["state"] == "paused":
			pausedSince = now if pausedSince is None else pausedSince
			if now - pausedSince >= 3:
				return
		else:
			pausedSince = None
		if not retried and deviceStatus == "play" and now - pauseRequestedAt >= 2:
			haRequest("POST", "/api/services/media_player/media_pause", {"entity_id": transferSource})
			retried = True
		if now >= deadline:
			raise RuntimeError("The Amazon test queue did not remain paused")
		time.sleep(1)


## @brief			Check the prepared transfer players without changing their state.
# @return			Validated source and target local IP addresses.
def standaloneTransferIps():
	assert transferSource and transferTarget and transferSource != transferTarget, (
		"Set distinct WIIM_TEST_SOURCE_PLAYER and WIIM_TEST_TARGET_PLAYER"
	)
	source = haRequest("GET", f"/api/states/{transferSource}")
	target = haRequest("GET", f"/api/states/{transferTarget}")
	for entityId, player in ((transferSource, source), (transferTarget, target)):
		attributes = player["attributes"]
		members = attributes.get("group_members") or []
		assert attributes.get("group_role") == "solo" and not set(members) - {entityId}, (
			"Both test players must be standalone before the transfer"
		)
		assert player["state"] not in (None, "unknown", "unavailable"), (
			"Both test players must be available"
		)
	assert source["state"] == "playing", "Start playback on the source player"
	sourceIp = validateLocalIPv4(source["attributes"].get("ip_address"))
	targetIp = validateLocalIPv4(target["attributes"].get("ip_address"))
	assert sourceIp != targetIp, "The test players must use different addresses"
	return sourceIp, targetIp


## @brief			Wait for both standalone transfer players to report playback.
def waitForStandaloneTransferPlayback():
	for entityId in (transferSource, transferTarget):
		waitForState(
			entityId,
			lambda player: player["state"] == "playing"
			and player["attributes"].get("group_role") == "solo",
			"Transfer player did not remain standalone and playing",
			timeout=60,
		)


## @brief			Available WiiM players, excluding the derived group master entities.
# @return			List of entity IDs; the tests are skipped with fewer than two players.
@pytest.fixture(scope="module")
def wiimPlayers():
	"""Available WiiM players, excluding the derived group master entities."""
	players = [
		state["entity_id"]
		for state in haRequest("GET", "/api/states")
		if state["entity_id"].startswith("media_player.")
		and "group_master" not in state["entity_id"]
		and state["attributes"].get("ip_address")
		and state["state"] != "unavailable"
	]
	if len(players) < 2:
		pytest.skip("At least two available WiiM players are required")
	return players


## @brief				Verify a test left playback state and group membership untouched.
# @param wiimPlayers	Available WiiM players.
@pytest.fixture
def unchangedPlayers(wiimPlayers):
	"""Verify a test left playback state and group membership untouched."""

	## @brief			Read state, group role and group members of every player.
	# @return			Mapping of entity ID to the read values.
	def snapshot():
		result = {}
		for entityId in wiimPlayers:
			state = haRequest("GET", f"/api/states/{entityId}")
			attributes = state["attributes"]
			result[entityId] = (
				state["state"],
				attributes.get("group_role"),
				tuple(attributes.get("group_members") or ()),
			)
		return result

	before = snapshot()
	yield
	assert snapshot() == before


## @brief			The scripts are loaded by Pyscript and registered as services.
class TestServiceRegistration:
	"""The scripts are loaded by Pyscript and registered as services."""

	## @brief			Every WiiM service is registered.
	def test_allServicesRegistered(self):
		services = haRequest("GET", "/api/services")
		pyscript = next(entry for entry in services if entry["domain"] == "pyscript")
		for name in pyscriptServices:
			assert name in pyscript["services"], f"pyscript.{name} is not registered"

	## @brief			The service descriptions contain the required fields.
	def test_servicesDescribeRequiredFields(self):
		services = haRequest("GET", "/api/services")
		pyscript = next(entry for entry in services if entry["domain"] == "pyscript")["services"]
		assert {"source", "target"} <= set(pyscript["wiim_transfer"]["fields"])
		assert {"source", "target"} <= set(pyscript["wiim_transfer_amazon"]["fields"])
		assert "master_node" in pyscript["wiim_stop_reassign_device"]["fields"]
		assert {"players", "media_file"} <= set(pyscript["wiim_doorbell"]["fields"])


## @brief			Invalid doorbell input is rejected before any player is changed.
class TestWiiMDoorbellValidation:
	"""Invalid doorbell input is rejected before any player is changed."""

	media = "http://example.invalid/doorbell.mp3"

	## @brief			A doorbell needs at least two players.
	def test_requiresTwoPlayers(self, wiimPlayers, unchangedPlayers):
		assertRejected("wiim_doorbell", players=[wiimPlayers[0]], media_file=self.media)

	## @brief			A blank media file is rejected.
	def test_rejectsEmptyMediaFile(self, wiimPlayers, unchangedPlayers):
		assertRejected("wiim_doorbell", players=wiimPlayers[:2], media_file=" ")

	## @brief			Values outside the documented ranges are rejected.
	@pytest.mark.parametrize(
		"field, value",
		[
			("repeat_count", 0),
			("repeat_count", 21),
			("playback_timeout", 5),
			("playback_timeout", 3601),
			("volume_percent", -1),
			("volume_percent", 101),
		],
	)
	def test_rejectsOutOfRangeValues(self, wiimPlayers, unchangedPlayers, field, value):
		assertRejected(
			"wiim_doorbell",
			players=wiimPlayers[:2],
			media_file=self.media,
			**{field: value},
		)

	## @brief			An unknown player is rejected.
	def test_rejectsUnknownPlayer(self, wiimPlayers, unchangedPlayers):
		assertRejected(
			"wiim_doorbell",
			players=[wiimPlayers[0], missingPlayer],
			media_file=self.media,
		)


## @brief			Restore a paused Amazon queue and its original group after a doorbell.
@pytest.mark.skipif(
	not (allowChanges and doorbellOptIn),
	reason="Set WIIM_TEST_ALLOW_CHANGES=1 and WIIM_TEST_DOORBELL=1",
)
class TestWiiMDoorbellRestoration:
	"""Exercise doorbell restoration only when explicitly opted in."""

	## @brief			Compare the original group, volume and paused Amazon queue after playback.
	def test_restoresPausedAmazonGroup(self):
		assert transferSource and transferTarget and transferSource != transferTarget, (
			"Set distinct WIIM_TEST_SOURCE_PLAYER and WIIM_TEST_TARGET_PLAYER"
		)
		assert doorbellMedia, "Set WIIM_TEST_DOORBELL_MEDIA to a short playable audio file"
		if doorbellAutoPrepare:
			members = [member.strip() for member in doorbellMembers.split(",")]
			if transferTarget not in members:
				raise ValueError("Doorbell test group must include the target player")
			prepareAmazonGroup(members, True)
		master = haRequest("GET", f"/api/states/{transferSource}")
		attributes = master["attributes"]
		members = attributes.get("group_members")
		assert attributes.get("group_role") == "master" and isinstance(members, list), (
			"Source must be the master of the prepared test group"
		)
		assert transferSource in members and transferTarget in members, (
			"Both selected players must belong to the prepared test group"
		)
		assert master["state"] == "paused" and attributes.get("source") == "Amazon", (
			"Pause an Amazon queue on the group master before running this test"
		)
		count = attributes.get("queue_count")
		position = attributes.get("queue_position")
		assert isinstance(count, int) and isinstance(position, int) and 1 <= position <= count, (
			"The paused Amazon queue must expose a valid count and position"
		)
		snapshots = {transferSource: master}
		for entityId in members:
			if entityId != transferSource:
				snapshots[entityId] = haRequest("GET", f"/api/states/{entityId}")
		for entityId, snapshot in snapshots.items():
			role = "master" if entityId == transferSource else "slave"
			assert snapshot["attributes"].get("group_role") == role, (
				"All prepared group members must report their expected roles"
			)
			assert isinstance(snapshot["attributes"].get("volume_level"), (int, float)), (
				"All prepared group members must report their volume"
			)

		result = callService(
			"wiim_doorbell",
			requestTimeout=300,
			players=[transferSource, transferTarget],
			media_file=doorbellMedia,
			repeat_count=1,
			playback_timeout=30,
			volume_percent=transferVolume,
		)
		assert isinstance(result, dict), "Doorbell did not return a service response"
		assert not result["warnings"], "Doorbell reported restoration warnings"
		assert transferSource in result["groups_restore_attempted"]
		for entityId, snapshot in snapshots.items():
			waitForState(
				entityId,
				lambda current, before=snapshot, isMaster=entityId == transferSource:
					matchesDoorbellRestoration(before, current, isMaster),
				"Doorbell did not restore the player",
				timeout=60,
			)


## @brief			Invalid transfer requests fail without touching playback.
class TestWiiMPlaybackTransferValidation:
	"""Invalid transfer requests fail without touching playback."""

	## @brief			An unknown source action is rejected.
	def test_rejectsInvalidSourceAction(self, wiimPlayers, unchangedPlayers):
		assertRejected(
			"wiim_transfer",
			source=wiimPlayers[0],
			target=wiimPlayers[1],
			sourceAction="explode",
		)

	## @brief			An unsupported target action is rejected.
	def test_rejectsInvalidTargetAction(self, wiimPlayers, unchangedPlayers):
		assertRejected(
			"wiim_transfer",
			source=wiimPlayers[0],
			target=wiimPlayers[1],
			targetAction="pause",
		)

	## @brief			Source and target must differ.
	def test_rejectsSameSourceAndTarget(self, wiimPlayers, unchangedPlayers):
		assertRejected("wiim_transfer", source=wiimPlayers[0], target=wiimPlayers[0])

	## @brief			An unknown target is rejected.
	def test_rejectsUnknownTarget(self, wiimPlayers, unchangedPlayers):
		assertRejected("wiim_transfer", source=wiimPlayers[0], target=missingPlayer)


## @brief			Transfer a prepared radio stream between standalone WiiM players.
@pytest.mark.skipif(
	not (allowChanges and radioOptIn),
	reason="Set WIIM_TEST_ALLOW_CHANGES=1 and WIIM_TEST_RADIO=1",
)
class TestWiiMRadioTransfer:
	"""Exercise the radio transfer only when explicitly opted in."""

	## @brief			Confirm both players play the same stream while the source stays active.
	def test_transfersRadioToStandalonePlayer(self):
		if radioAutoPrepare:
			prepareRadioScenario()
		sourceIp, targetIp = standaloneTransferIps()
		sourceUri, metadata = readRadioTrack(sourceIp)
		assert metadata, "The source must expose radio metadata"
		try:
			mediaClass = elementTree.fromstring(metadata).findtext(".//{*}class", "").lower()
		except elementTree.ParseError as exc:
			raise AssertionError("The source radio metadata is invalid XML") from exc
		assert mediaClass.endswith("audiobroadcast"), "The source must be playing radio"

		result = callService(
			"wiim_transfer", source=transferSource, target=transferTarget, sourceAction="keep"
		)
		assert isinstance(result, dict), "Radio transfer did not return a service response"
		assert result["type"] == "tunein" and result["sourceAction"] == "keep"
		assert result["target_position_ms"] > 0
		waitForStandaloneTransferPlayback()
		deadline = time.monotonic() + 30
		while True:
			currentSourceUri, _ = readRadioTrack(sourceIp)
			if currentSourceUri != sourceUri:
				raise AssertionError("The source radio stream changed during the transfer")
			targetUri, _ = readRadioTrack(targetIp)
			if targetUri == sourceUri:
				break
			if time.monotonic() >= deadline:
				raise AssertionError("The target did not start the source radio stream")
			time.sleep(1)


## @brief			Transfer a complete non-Amazon queue between standalone WiiM players.
@pytest.mark.skipif(
	not (allowChanges and generalQueueOptIn),
	reason="Set WIIM_TEST_ALLOW_CHANGES=1 and WIIM_TEST_GENERAL_QUEUE=1",
)
class TestWiiMGeneralQueueTransfer:
	"""Exercise full queue transfer only when explicitly opted in."""

	## @brief			Verify every queue track and the current position on both players.
	def test_transfersCompleteGeneralQueue(self):
		if generalQueueAutoPrepare:
			prepareGeneralQueueScenario()
		sourceIp, targetIp = standaloneTransferIps()
		sourceUri, metadata = readRadioTrack(sourceIp)
		assert metadata, "The source must expose track metadata"
		try:
			mediaClass = elementTree.fromstring(metadata).findtext(".//{*}class", "").lower()
		except elementTree.ParseError as exc:
			raise AssertionError("The source track metadata is invalid XML") from exc
		assert mediaClass and not mediaClass.endswith("audiobroadcast"), (
			"The source must be playing a non-radio queue"
		)
		before = readGeneralQueue(sourceIp)
		assert not before["hasSearchUrl"] and len(before["uris"]) >= 2, (
			"Prepare a non-Amazon queue with at least two tracks"
		)
		if sourceUri != before["uris"][before["index"] - 1]:
			raise AssertionError("The source track changed before the transfer")

		result = callService(
			"wiim_transfer",
			requestTimeout=300,
			source=transferSource,
			target=transferTarget,
			sourceAction="keep",
		)
		assert isinstance(result, dict), "Queue transfer did not return a service response"
		assert result["type"] == "queue" and result["sourceAction"] == "keep"
		assert result["transfer"] == "queue", "Only the current track was transferred"
		assert result["track_count"] == len(before["uris"])
		waitForStandaloneTransferPlayback()
		sourceQueue = readGeneralQueue(sourceIp)
		targetQueue = readGeneralQueue(targetIp)
		if sourceQueue["uris"] != before["uris"] or sourceQueue["index"] != before["index"]:
			raise AssertionError("The source queue or position changed during the transfer")
		if targetQueue["uris"] != before["uris"] or targetQueue["index"] != before["index"]:
			raise AssertionError("The target queue or position does not match the source")


## @brief			Invalid Amazon queue transfer requests fail without touching playback.
class TestAmazonMusicTransferValidation:
	"""Invalid Amazon queue transfer requests fail without touching playback."""

	## @brief			Source and target must differ.
	def test_rejectsSameSourceAndTarget(self, wiimPlayers, unchangedPlayers):
		assertRejected("wiim_transfer_amazon", source=wiimPlayers[0], target=wiimPlayers[0])

	## @brief			An unknown target is rejected.
	def test_rejectsUnknownTarget(self, wiimPlayers, unchangedPlayers):
		assertRejected("wiim_transfer_amazon", source=wiimPlayers[0], target=missingPlayer)


## @brief			wiim_transfer_amazon moves a really playing Amazon Music queue to another player.
@pytest.mark.skipif(
	not (allowChanges and transferSource and transferTarget),
	reason="Set WIIM_TEST_ALLOW_CHANGES=1, WIIM_TEST_SOURCE_PLAYER and WIIM_TEST_TARGET_PLAYER",
)
class TestAmazonMusicTransfer:
	"""wiim_transfer_amazon moves a really playing Amazon Music queue to another player."""

	## @brief				Transfer the saved playlist from a given track with a given source action.
	# @details				The saved playlist is started on the source at a different track for every run.
	# The target must play the same queue, track number and volume afterwards, and the source must
	# end in the state that belongs to the source action.
	# @param position		Which track to start with: first, second, middle or last.
	# @param sourceAction	Source action: stop, pause, keep or play.
	@pytest.mark.parametrize(
		("position", "sourceAction"),
		[("first", "stop"), ("second", "pause"), ("middle", "keep"), ("last", "play")],
	)
	def test_transferKeepsQueueAndTrackNumber(self, position, sourceAction):
		sys.path.insert(0, str(scriptsDir))
		import wiim_playlist

		if not wiim_playlist.playlistFile().is_file():
			sourceState = haRequest("GET", f"/api/states/{transferSource}")
			if sourceState["state"] != "playing":
				pytest.skip(f"No saved playlist and {transferSource} is not playing (wiim_playlist.py save)")
			wiim_playlist.save(transferSource)
		count = wiim_playlist.trackCount()
		index = {"first": 1, "second": 2, "middle": count // 2, "last": count}[position]

		wiim_playlist.restore(transferSource, index)
		sourceAttributes = waitForAmazonQueue(
			transferSource,
			index,
			count,
			"Source did not start the Amazon queue at the requested track",
		)["attributes"]
		queueCount = sourceAttributes["queue_count"]

		haRequest(
			"POST",
			"/api/services/media_player/volume_set",
			{"entity_id": transferTarget, "volume_level": transferVolume / 100},
		)
		result = callService(
			"wiim_transfer_amazon",
			source=transferSource,
			target=transferTarget,
			sourceAction=sourceAction,
		)
		assert result

		targetState = waitForAmazonQueue(
			transferTarget,
			index,
			queueCount,
			f"Target does not play track {index} of the transferred queue",
		)
		assert targetState["attributes"].get("volume_level") == pytest.approx(transferVolume / 100, abs=0.02)
		assert result["sourceAction"] == sourceAction
		# stop leaves the source idle, pause paused, keep and play leave it playing.
		expected = {"stop": "idle", "pause": "paused", "keep": "playing", "play": "playing"}[sourceAction]
		waitForState(
			transferSource,
			lambda state: state["state"] == expected,
			f"{transferSource} should be {expected} after sourceAction={sourceAction}",
		)


## @brief			Invalid stop/reassign requests fail without touching players.
class TestStopReassignValidation:
	"""Invalid stop/reassign requests fail without touching players."""

	## @brief			An entity that is not a media player is rejected.
	def test_rejectsNonMediaPlayer(self, unchangedPlayers):
		assertRejected("wiim_stop_reassign_device", master_node="light.not_a_player")

	## @brief			An unknown player is rejected.
	def test_rejectsUnknownPlayer(self, unchangedPlayers):
		assertRejected("wiim_stop_reassign_device", master_node=missingPlayer)


## @brief			Reassign a prepared playing WiiM group to a remaining member.
@pytest.mark.skipif(
	not (allowChanges and reassignOptIn),
	reason="Set WIIM_TEST_ALLOW_CHANGES=1 and WIIM_TEST_REASSIGN=1",
)
class TestWiiMReassign:
	"""Exercise reassign only for the explicitly listed group."""

	## @brief			Confirm the former master turns off and the remaining group keeps playing.
	def test_reassignsPlayingGroup(self):
		configuredMembers = [member.strip() for member in reassignMembers.split(",")]
		assert (
			transferSource
			and len(configuredMembers) >= 3
			and all(member.startswith("media_player.") for member in configuredMembers)
			and len(set(configuredMembers)) == len(configuredMembers)
			and transferSource in configuredMembers
		), "Set the source and at least three distinct WIIM_TEST_REASSIGN_MEMBERS"
		if reassignAutoPrepare:
			prepareAmazonGroup(configuredMembers, False)
		master = haRequest("GET", f"/api/states/{transferSource}")
		attributes = master["attributes"]
		members = attributes.get("group_members")
		assert attributes.get("group_role") == "master" and isinstance(members, list), (
			"The source must be the prepared group master"
		)
		if len(members) != len(configuredMembers) or set(members) != set(configuredMembers):
			raise AssertionError("The group members do not match the explicitly configured players")
		assert master["state"] == "playing" and attributes.get("source") == "Amazon", (
			"Start an Amazon queue on the prepared group master"
		)
		count = attributes.get("queue_count")
		position = attributes.get("queue_position")
		assert isinstance(count, int) and isinstance(position, int) and 1 <= position <= count, (
			"The Amazon queue must expose a valid count and position"
		)
		addresses = set()
		for entityId in members:
			player = master if entityId == transferSource else haRequest(
				"GET", f"/api/states/{entityId}"
			)
			role = "master" if entityId == transferSource else "slave"
			assert player["attributes"].get("group_role") == role, (
				"All prepared group members must report their expected roles"
			)
			assert player["state"] not in (None, "unknown", "unavailable"), (
				"All prepared group members must be available"
			)
			addresses.add(validateLocalIPv4(player["attributes"].get("ip_address")))
		assert len(addresses) == len(members), "Group players must use distinct local addresses"

		result = callService(
			"wiim_stop_reassign_device", requestTimeout=300, master_node=transferSource
		)
		assert isinstance(result, dict), "Reassign did not return a service response"
		remaining = set(members) - {transferSource}
		newMaster = result["new_master"]
		if newMaster not in remaining:
			raise AssertionError("Reassign did not select a former group member as the new master")
		assert result["group_rebuilt"] and result["player_turned_off"]
		waitForState(
			transferSource,
			lambda player: player["state"] == "off"
			and player["attributes"].get("group_role") in (None, "solo"),
			"Former master did not turn off and leave the group",
			timeout=60,
		)
		waitForState(
			newMaster,
			lambda player: player["state"] == "playing"
			and player["attributes"].get("group_role") == "master"
			and set(player["attributes"].get("group_members") or ()) == remaining
			and player["attributes"].get("source") == "Amazon"
			and player["attributes"].get("queue_count") == count
			and player["attributes"].get("queue_position") == position,
			"New master did not play the expected queue in the rebuilt group",
			timeout=60,
		)
		for entityId in remaining - {newMaster}:
			waitForState(
				entityId,
				lambda player: player["attributes"].get("group_role") == "slave",
				"Remaining player did not join the rebuilt group",
				timeout=60,
			)


## @brief			wiim_unjoin_all dissolves every WiiM group.
@pytest.mark.skipif(not allowChanges, reason="Set WIIM_TEST_ALLOW_CHANGES=1 to change player groups")
class TestUnjoinAll:
	"""wiim_unjoin_all dissolves every WiiM group."""

	## @brief			After the call every player is solo and the response is consistent.
	def test_unjoinAllLeavesPlayersIndependent(self, wiimPlayers):
		result = callService("wiim_unjoin_all")

		assert result["total_players_found"] == len(result["players_list"])
		assert set(wiimPlayers) <= set(result["players_list"])
		assert not [player for player in result["players_list"] if "group_master" in player]
		assert result["players_unjoined"] <= result["total_players_found"]
		for entityId in wiimPlayers:
			state = haRequest("GET", f"/api/states/{entityId}")
			assert state["attributes"].get("group_role") in (None, "solo")
