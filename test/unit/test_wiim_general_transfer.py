## @file			test/unit/test_wiim_general_transfer.py
# @brief			Offline tests for radio, dispatch and general WiiM queue transfers.
# @details			Uses simulated player responses and isolated dependency stubs.

import io
import html
import json
import pathlib
import sys
import types
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from unittest.mock import AsyncMock, patch

import pytest

from wiim_test_support import loadScript

path = pathlib.Path(__file__).parents[2] / "src" / "pyscript" / "scripts" / "wiim" / "wiim_transfer.py"
namespace = loadScript(path)

class FakeDevice:
    def __init__(self):
        self.started = False
        self.actions = []
        self.target_reads = 0
        self.grouped = False
        self.volume = 16
        self.source_vendor = "newTuneIn"
        self.target_uri = ""
        self.artwork = "http://example.test/cover.jpg"
        self.target_artwork = self.artwork
        self.source_status = "play"
        self.progress = True
        self.source_uri = "http://example.test/radio"
        self.artwork_delay = 0
        self.target_metadata_reads = 0
        self.track_metadata = ('<DIDL-Lite><item><class>object.item.audioItem.audioBroadcast</class>'
                               '<res protocolInfo="http-get:*:audio/mpeg:*"/></item></DIDL-Lite>')

    def urlopen(self, request, context=None, timeout=None):
        url = request if isinstance(request, str) else request.full_url
        source = "192.168.1.40" in url
        if isinstance(request, str):
            command = url.split("command=", 1)[1]
            if command == "getStatusEx":
                value = {"group": "1" if self.grouped else "0"}
            elif command == "multiroom:getSlaveList":
                value = {"slaves": 0}
            elif command == "getPlayerStatusEx":
                if self.started and not source:
                    self.target_reads += 1
                value = {
                    "status": self.source_status if source else ("play" if self.started else "stop"),
                    "vendor": self.source_vendor if source else "",
                    "vol": str(self.volume),
                    "mute": "0",
                    "curpos": str(self.target_reads * 1000 if self.progress else 0),
                }
            elif command == "getMetaInfo":
                if not source:
                    self.target_metadata_reads += 1
                value = {"metaData": {
                    "title": "Current track",
                    "subtitle": "Station",
                    "albumArtURI": (
                        self.artwork if source else
                        "" if self.target_metadata_reads <= self.artwork_delay else self.target_artwork
                    ),
                }}
            elif command.startswith("setPlayerCmd:"):
                action = command.split(":", 1)[1]
                if source:
                    self.actions.append(action)
                    self.source_status = action
                return io.BytesIO(b"OK")
            else:
                raise AssertionError(command)
            return io.BytesIO(json.dumps(value).encode())
        action = request.headers["Soapaction"].strip('"').split("#")[1]
        data = ET.fromstring(request.data)
        if action == "SetAVTransportURI":
            self.target_uri = data.find(".//CurrentURI").text
            metadata = ET.fromstring(data.find(".//CurrentURIMetaData").text)
            assert metadata.findtext(".//{urn:schemas-upnp-org:metadata-1-0/upnp/}albumArtURI") == self.artwork
        elif action == "Play":
            self.started = True
        elif action != "GetPositionInfo":
            raise AssertionError(action)
        uri = self.source_uri if source else self.target_uri
        metadata = self.track_metadata
        return io.BytesIO(
            f"<Envelope><Body><TrackURI>{uri}</TrackURI><TrackMetaData>{html.escape(metadata)}</TrackMetaData></Body></Envelope>".encode()
        )


## @brief			Run a radio transfer against simulated players.
# @param fake		Simulated player.
# @param action		Source action after the transfer.
# @return			Transfer result.
def runRadio(fake, action="stop"):
	with patch.object(urllib.request, "urlopen", fake.urlopen), patch("time.sleep"):
		return namespace["transferRadio"]("192.168.1.40", "192.168.1.41", action, "play")


## @brief			Copy artwork and stop the source after target progress.
def test_radioCopiesArtworkAndStopsAfterProgress():
	fake = FakeDevice()
	result = runRadio(fake)
	assert set(result) == {
		"source_stopped", "sourceAction", "targetAction", "type", "station",
		"artwork_transferred", "target_position_ms", "note",
	}
	assert result["artwork_transferred"]
	assert fake.target_reads >= 2
	assert fake.actions == ["stop"]


## @brief			Keep the source playing when requested.
def test_radioKeepLeavesSourcePlaying():
	fake = FakeDevice()
	runRadio(fake, "keep")
	assert fake.actions == []
	assert fake.source_status == "play"


## @brief			Retry delayed artwork before stopping the source.
def test_radioRetriesDelayedArtwork():
	fake = FakeDevice()
	fake.artwork_delay = 2
	result = runRadio(fake)
	assert fake.target_metadata_reads == 3
	assert result["artwork_transferred"]
	assert fake.actions == ["stop"]


## @brief			Reject malformed stream metadata before playback.
def test_radioRejectsInvalidMetadata():
	fake = FakeDevice()
	fake.track_metadata = "<broken"
	with pytest.raises(RuntimeError, match="invalid stream metadata XML"):
		runRadio(fake)
	assert not fake.started
	assert fake.actions == []


## @brief			Identify the UPnP action when its request fails.
@pytest.mark.parametrize("error", [urllib.error.URLError("connection failed"), TimeoutError("timed out")])
def test_radioReportsUpnpNetworkFailure(error):
	fake = FakeDevice()
	original = fake.urlopen

	def failSoap(request, context=None, timeout=None):
		if not isinstance(request, str):
			raise error
		return original(request, context=context, timeout=timeout)

	with patch.object(urllib.request, "urlopen", failSoap), patch("time.sleep"):
		with pytest.raises(RuntimeError, match="GetPositionInfo connection failed"):
			namespace["transferRadio"]("192.168.1.40", "192.168.1.41", "stop", "play")
	assert not fake.started
	assert fake.actions == []


## @brief			Identify the device and command when its HTTP API fails.
def test_radioReportsHttpApiFailure():
	with patch.object(urllib.request, "urlopen", side_effect=TimeoutError("timed out")):
		with pytest.raises(RuntimeError, match="192.168.1.40 getPlayerStatusEx failed"):
			namespace["transferRadio"]("192.168.1.40", "192.168.1.41", "stop", "play")


## @brief			Keep the source if progress or artwork is not confirmed.
@pytest.mark.parametrize(("attribute", "value"), [("progress", False), ("target_artwork", "")])
def test_radioKeepsSourceWithoutConfirmation(attribute, value):
	fake = FakeDevice()
	setattr(fake, attribute, value)
	with pytest.raises(RuntimeError):
		runRadio(fake)
	assert fake.actions == []


## @brief			Track whether the target and source commands have been attempted.
@pytest.mark.parametrize("failSourceAction", [False, True])
def test_tracksRadioTransferCommands(failSourceAction):
	fake = FakeDevice()
	progress = {}
	original = fake.urlopen

	def request(request, context=None, timeout=None):
		if failSourceAction and isinstance(request, str) and "setPlayerCmd:stop" in request:
			if "192.168.1.40" in request:
				raise urllib.error.URLError("source command failed")
		return original(request, context=context, timeout=timeout)

	with patch.object(urllib.request, "urlopen", request), patch("time.sleep"):
		if failSourceAction:
			with pytest.raises(RuntimeError, match="source command failed"):
				namespace["transferRadio"](
					"192.168.1.40", "192.168.1.41", "stop", "play", progress
				)
		else:
			namespace["transferRadio"](
				"192.168.1.40", "192.168.1.41", "stop", "play", progress
			)

	assert progress == {"target_action_started": True, "source_action_started": True}


## @brief			Do not report a source command before playback is confirmed.
def test_tracksRadioFailureBeforeSourceCommand():
	fake = FakeDevice()
	fake.progress = False
	progress = {}
	with patch.object(urllib.request, "urlopen", fake.urlopen), patch("time.sleep"):
		with pytest.raises(RuntimeError, match="Target playback"):
			namespace["transferRadio"](
				"192.168.1.40", "192.168.1.41", "stop", "play", progress
			)
	assert progress == {"target_action_started": True}


## @brief			Reject non-broadcast metadata before playback.
def test_radioRejectsNonBroadcastMetadata():
	fake = FakeDevice()
	fake.track_metadata = fake.track_metadata.replace("audioBroadcast", "musicTrack")
	with pytest.raises(RuntimeError, match="not identified as a radio"):
		runRadio(fake)
	assert not fake.started
	assert fake.actions == []


## @brief				Prepare isolated service and entity stubs for dispatch tests.
# @param monkeypatch	Pytest patching fixture.
# @return				Simulated services.
@pytest.fixture
def services(monkeypatch):
	class Services:
		def __init__(self):
			self.calls = []

		def call(self, *args, **kwargs):
			self.calls.append((args, kwargs))
			return {"playlist": "test"}

	class Log:
		def info(self, *args):
			pass

		def debug(self, *args):
			pass

	result = Services()
	addresses = {"source": "192.168.1.40", "target": "192.168.1.41"}
	for key, value in {
		"service": result,
		"log": Log(),
		"validateWiiMEntity": lambda entity, registry: addresses[entity],
	}.items():
		monkeypatch.setitem(namespace, key, value)
	return result


## @brief			Delegate Amazon queues to the Amazon transfer service.
def test_dispatchesAmazonToExistingService(services):
	with patch.dict(namespace, {"identifySource": lambda ip: "amazon_queue"}):
		result = namespace["wiim_transfer"]("source", "target")
	assert result["playlist"] == "test"
	assert services.calls[0][0] == ("pyscript", "wiim_transfer_amazon")
	assert services.calls[0][1]["blocking"]
	assert services.calls[0][1]["source"] == "source"
	assert services.calls[0][1]["target"] == "target"


## @brief			Forward the optional recovery setting to the Amazon service.
def test_dispatchesAmazonRecoveryOption(services):
	with patch.dict(namespace, {"identifySource": lambda _ip: "amazon_queue"}):
		namespace["wiim_transfer"]("source", "target", restoreTargetOnFailure=True)
	assert services.calls[0][1]["restoreTargetOnFailure"] is True


## @brief			Expose recovery as a separate optional boolean service field.
def test_exposesRecoveryServiceField():
	fields = json.loads(namespace["wiim_transfer"].__doc__.removeprefix("yaml"))["fields"]
	assert fields["restoreTargetOnFailure"]["selector"] == {"boolean": {}}
	assert fields["restoreTargetOnFailure"]["default"] is False
	assert fields["targetAction"]["selector"]["select"]["options"] == ["play"]


## @brief				Recover only when a target command preceded a failed transfer.
# @param services		Simulated services.
# @param playbackScript	Playback module globals.
# @param sourceStarted	Whether the source command was already attempted.
@pytest.mark.parametrize("sourceStarted", [False, True])
@pytest.mark.parametrize("kind", ["radio", "queue"])
def test_recoversFailedTransfer(services, playbackScript, sourceStarted, kind):
	restored = []
	saved = {"snapshot": "synthetic"}
	playbackScript["captureTransferTarget"] = lambda *_args: saved
	playbackScript["restoreTransferTarget"] = lambda item: restored.append(item) or []

	def failTransfer(_source, _target, _sourceAction, _targetAction, progress):
		progress["target_action_started"] = True
		if sourceStarted:
			progress["source_action_started"] = True
		raise RuntimeError("transfer failed")

	with patch.dict(namespace, {
		"identifySource": lambda _ip: kind,
		"transferRadio" if kind == "radio" else "transferQueue": failTransfer,
	}):
		with pytest.raises(RuntimeError, match="transfer failed"):
			namespace["wiim_transfer"]("source", "target", restoreTargetOnFailure=True)
	assert restored == ([] if sourceStarted else [saved])


## @brief			Do not start a transfer when target snapshot capture fails.
def test_rejectsUnsavableTargetBeforeTransfer(services, playbackScript):
	def failCapture(*_args):
		raise RuntimeError("snapshot unavailable")

	playbackScript["captureTransferTarget"] = failCapture
	with patch.dict(namespace, {
		"identifySource": lambda _ip: "radio",
		"transferRadio": lambda *_args: pytest.fail("Unexpected transfer"),
	}):
		with pytest.raises(RuntimeError, match="snapshot unavailable"):
			namespace["wiim_transfer"]("source", "target", restoreTargetOnFailure=True)


## @brief			Reject an unsupported playback source.
def test_rejectsUnsupportedSource(services):
	with patch.dict(namespace, {"identifySource": lambda ip: "Other"}):
		with pytest.raises(RuntimeError, match="Unsupported WiiM playback kind"):
			namespace["wiim_transfer"]("source", "target")
	assert services.calls == []


## @brief			Dispatch a general queue to the queue transfer.
def test_dispatchesPlexQueue(services):
	with patch.dict(namespace, {
		"identifySource": lambda ip: "queue",
		"transferQueue": lambda *args: {"type": "plex"},
	}):
		assert namespace["wiim_transfer"](source="source", target="target")["type"] == "plex"


## @brief			Reject a missing response from the delegated service.
def test_rejectsMissingServiceResponse(services):
	services.call = lambda *args, **kwargs: None
	with patch.dict(namespace, {"identifySource": lambda ip: "amazon_queue"}):
		with pytest.raises(RuntimeError, match="did not return a result"):
			namespace["wiim_transfer"]("source", "target")


## @brief			Identify which endpoint failed entity validation.
@pytest.mark.parametrize("missing", ["source", "target"])
def test_reportsMissingEndpoint(services, missing):
	def validate(entity, registry):
		if entity == missing:
			raise ValueError(f"{entity} not found")
		return "192.168.1.40"

	with patch.dict(namespace, {"validateWiiMEntity": validate}):
		with pytest.raises(ValueError, match=f"{missing} not found"):
			namespace["wiim_transfer"]("source", "target")


## @brief			Reject overlapping transfer operations.
def test_rejectsConcurrentTransfer(services):
	lock = namespace["transferLock"]
	lock.acquire()
	try:
		with pytest.raises(RuntimeError, match="already in progress"):
			namespace["wiim_transfer"]("source", "target")
	finally:
		lock.release()


## @brief			Simulated player state and dependencies for queue transfer tests.
class FakePlex:
	## @brief				Initialize the player and isolate imported dependencies.
	# @param monkeypatch	Pytest patching fixture.
	def __init__(self, monkeypatch):
		class UpnpError(Exception):
			pass

		self.UpnpError = UpnpError
		exceptions = types.ModuleType("async_upnp_client.exceptions")
		exceptions.UpnpError = UpnpError
		asyncUpnp = types.ModuleType("async_upnp_client")
		asyncUpnp.exceptions = exceptions
		pywiim = types.ModuleType("pywiim")
		upnp = types.ModuleType("pywiim.upnp")
		upnp.UpnpClient = types.SimpleNamespace(create=None)
		pywiim.upnp = upnp
		pywiim.Player = None
		pywiim.WiiMClient = None
		modules = {
			"async_upnp_client": asyncUpnp,
			"async_upnp_client.exceptions": exceptions,
			"pywiim": pywiim,
			"pywiim.upnp": upnp,
		}
		for key, value in modules.items():
			monkeypatch.setitem(sys.modules, key, value)
		self.uri = "http://example.test/track"
		self.art = "http://example.test/art"
		self.metadata = (
			'<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
			'xmlns:dc="http://purl.org/dc/elements/1.1/" '
			'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">'
			'<item><dc:title>Track</dc:title><upnp:artist>Artist</upnp:artist>'
			f'<upnp:albumArtURI>{self.art}</upnp:albumArtURI></item></DIDL-Lite>'
		)
		self.items = [(self.uri, self.metadata)]
		self.copied = []
		self.source_status = "play"
		self.started = False
		self.progress = 0
		self.image = self.art
		self.no_queue = False
		self.changed_metadata = False
		self.actions = []

	def queue(self, items):
		root = ET.Element("PlayList")
		tracks = ET.SubElement(root, "Tracks")
		for i, (uri, metadata) in enumerate(items):
			node = ET.SubElement(tracks, f"Track{i + 1}")
			ET.SubElement(node, "URL").text = uri
			ET.SubElement(node, "Metadata").text = metadata
		return ET.tostring(root, encoding="unicode")

	def urlopen(self, request, context=None, timeout=None):
		source = "192.168.1.40" in request
		command = request.split("command=", 1)[1]
		if command == "getStatusEx":
			result = {"group": "0"}
		elif command == "multiroom:getSlaveList":
			result = {"slaves": 0}
		elif command == "getPlayerStatusEx":
			if self.started and not source:
				self.progress += 1
			result = {
				"status": self.source_status if source else ("play" if self.started else "stop"),
				"vendor": "Plex" if source else "",
				"vol": "16",
				"mute": "0",
				"curpos": str(self.progress * 1000),
			}
		elif command == "getMetaInfo":
			result = {"metaData": {"albumArtURI": self.image}}
		elif command.startswith("setPlayerCmd:"):
			if source:
				self.source_status = command.split(":", 1)[1]
				self.actions.append(self.source_status)
			return io.BytesIO(b"OK")
		else:
			raise AssertionError(command)
		return io.BytesIO(json.dumps(result).encode())

	def runPlex(self, progress=None):
		import pywiim
		import pywiim.upnp
		import asyncio

		fake = self

		class Upnp:
			def __init__(self, source):
				self.source = source

			async def close(self):
				pass

			async def get_position_info(self):
				return {"Track": 1, "TrackURI": fake.uri, "TrackMetaData": fake.metadata}

			async def async_call_action(self, service, action, arguments):
				if action == "BrowseQueue":
					if self.source and fake.no_queue:
						raise fake.UpnpError("No queue")
					return {"QueueContext": fake.queue(fake.items if self.source else fake.copied)}
				if action == "GetQueueIndex":
					return {"CurrentIndex": 1}
				if action == "SetAVTransportURI":
					return {}
				if action == "Play":
					fake.started = True
					return {}
				raise AssertionError(action)

		class Client:
			def __init__(self, ip):
				pass

			async def close(self):
				pass

		class Player:
			def __init__(self, client, upnp_client):
				pass

			async def clear_playlist(self):
				fake.copied = []

			async def add_to_queue(self, uri, metadata):
				if fake.changed_metadata:
					metadata = metadata.replace(fake.art, "http://example.test/wrong")
				fake.copied.append((uri, metadata))

			async def play_queue(self, index):
				fake.started = True

		async def create(ip, url):
			return Upnp(ip == "192.168.1.40")

		with (
			patch.object(urllib.request, "urlopen", self.urlopen),
			patch.object(pywiim.upnp.UpnpClient, "create", create),
			patch.object(pywiim, "Player", Player),
			patch.object(pywiim, "WiiMClient", Client),
			patch.object(asyncio, "sleep", new_callable=AsyncMock),
		):
			return namespace["transferQueue"](
				"192.168.1.40", "192.168.1.41", "stop", "play", progress
			)

## @brief				Provide isolated player and UPnP stubs for queue transfers.
# @param monkeypatch	Pytest patching fixture.
# @return				Simulated player and transfer helpers.
@pytest.fixture
def plex(monkeypatch):
	return FakePlex(monkeypatch)


## @brief			Transfer queue and artwork before stopping the source.
def test_plexTransfersQueueAndArtwork(plex):
	result = plex.runPlex()
	assert set(result) == {
		"source_stopped", "sourceAction", "targetAction", "type", "transfer",
		"track_count", "title", "artwork_transferred", "note",
	}
	assert result["transfer"] == "queue"
	assert plex.copied == plex.items
	assert plex.actions == ["stop"]
	assert result["artwork_transferred"]


## @brief			Track both command phases during a general queue transfer.
def test_tracksGeneralQueueCommands(plex):
	progress = {}
	plex.runPlex(progress)
	assert progress == {"target_action_started": True, "source_action_started": True}


## @brief			Fall back to the current track when there is no queue.
def test_plexFallsBackToCurrentTrack(plex):
	plex.no_queue = True
	result = plex.runPlex()
	assert result["transfer"] == "track"
	assert plex.actions == ["stop"]


## @brief			Reject an incomplete queue without stopping the source.
def test_plexRejectsIncompleteQueue(plex):
	plex.items = [(plex.uri, "")]
	with pytest.raises(RuntimeError, match="incomplete track"):
		plex.runPlex()
	assert not plex.started
	assert plex.actions == []


## @brief			Keep the source playing if copied artwork changes.
def test_plexKeepsSourceWhenArtworkChanges(plex):
	plex.changed_metadata = True
	with pytest.raises(RuntimeError, match="metadata does not match"):
		plex.runPlex()
	assert plex.actions == []


## @brief			Keep the source playing if artwork is not confirmed.
def test_plexKeepsSourceWhenArtworkUnconfirmed(plex):
	plex.image = "http://example.test/wrong"
	with pytest.raises(RuntimeError, match="artwork was not confirmed"):
		plex.runPlex()
	assert plex.actions == []
