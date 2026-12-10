## @file			test/unit/test_wiim_queue_transfer.py
# @brief			Offline tests for Amazon queue transfers.
# @details			Uses a simulated WiiM API and isolated Home Assistant stubs.

import io
import json
import pathlib
import threading
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from unittest.mock import Mock, patch

import pytest


scriptPath = pathlib.Path(__file__).parents[2] / "src" / "pyscript" / "scripts" / "wiim" / "wiim_transfer_amazon.py"

from wiim_test_support import loadScript

namespace = loadScript(scriptPath)
transfer = namespace["transferQueueAmazon"]
playlist = ET.Element("PlayList")
ET.SubElement(playlist, "ListName").text = "Test queue"
info = ET.SubElement(playlist, "ListInfo")
ET.SubElement(info, "SearchUrl").text = "https://example.test/queue"
tracksNode = ET.SubElement(playlist, "Tracks")
for index in range(1, 21):
    track = ET.SubElement(tracksNode, f"Track{index}")
    ET.SubElement(track, "Id").text = f"track-{index}"
    ET.SubElement(track, "URL").text = f"https://example.test/track-{index}"
queue_context = ET.tostring(playlist, encoding="unicode")
tracks = list(tracksNode)
track_id = tracks[18].findtext("Id")
name = playlist.findtext("ListName")


class FakeDevice:
    def __init__(self):
        self.started = False
        self.stopped = False
        self.created = False
        self.source_status = "play"
        self.source_vendor = "Prime"
        self.target_vendor = "Prime"
        self.source_status_changed = False
        self.empty_queue = False
        self.source_actions = []
        self.progress = True
        self.mismatch = False
        self.source_changed = False
        self.grouped = False
        self.ungrouped = False
        self.fault = False
        self.target_reads = 0

    def urlopen(self, request, context=None, timeout=None):
        url = request if isinstance(request, str) else request.full_url
        source = "192.168.10.41" in url
        if isinstance(request, str):
            command = url.split("command=", 1)[1]
            if command == "getStatusEx":
                body = {"group": "1" if self.grouped else "0"}
            elif command == "multiroom:Ungroup":
                self.grouped = False
                self.ungrouped = True
                return io.BytesIO(b"OK")
            elif command == "multiroom:getSlaveList":
                body = {"slaves": 0}
            elif command == "getPlayerStatusEx":
                body = {
                    "status": ("stop" if self.started and self.source_status_changed else self.source_status)
                    if source else ("play" if self.started else "stop"),
                    "vendor": self.source_vendor if source else self.target_vendor,
                    "vol": "18",
                    "mute": "0",
                }
            elif command in ("setPlayerCmd:stop", "setPlayerCmd:pause", "setPlayerCmd:play"):
                if not source:
                    assert command == "setPlayerCmd:stop"
                    self.started = False
                    return io.BytesIO(b"OK")
                assert self.started and self.target_reads >= 2
                self.source_status = command.split(":", 1)[1]
                self.source_actions.append(self.source_status)
                self.stopped = self.source_status == "stop"
                return io.BytesIO(b"OK")
            else:
                raise AssertionError(command)
            return io.BytesIO(json.dumps(body).encode())

        request_root = ET.fromstring(request.data)
        action = list(list(request_root)[0])[0]
        action_name = action.tag.split("}")[-1]
        if action_name == "CreateQueue":
            self.created = True
            assert action.findtext("QueueContext") == queue_context
            if self.fault:
                raise urllib.error.HTTPError(url, 500, "error", {}, io.BytesIO(b"SOAP fault 501"))
            response = ""
        elif action_name == "BrowseQueue":
            result = queue_context
            if source and self.empty_queue:
                root = ET.fromstring(result)
                root.find("Tracks").clear()
                result = ET.tostring(root, encoding="unicode")
            if not source and self.mismatch:
                result = result.replace(track_id, "DIFFERENT")
            from html import escape
            response = f"<QueueContext>{escape(result)}</QueueContext>"
        elif action_name == "GetQueueIndex":
            response = "<CurrentIndex>19</CurrentIndex>"
        elif action_name == "GetPositionInfo":
            current_id = "CHANGED" if source and self.started and self.source_changed else track_id
            if not source:
                self.target_reads += 1
            seconds = self.target_reads if not source and self.progress else 0
            metadata = f"<DIDL><id>{current_id}</id><title>Test</title></DIDL>"
            from html import escape
            response = (
                "<Track>19</Track>"
                f"<TrackMetaData>{escape(metadata)}</TrackMetaData>"
                f"<RelTime>00:00:{seconds:02d}</RelTime>"
            )
        elif action_name == "GetTransportInfo":
            response = "<CurrentTransportState>PLAYING</CurrentTransportState>"
        elif action_name == "PlayQueueWithIndex":
            assert not source
            assert not self.grouped
            assert action.findtext("QueueName") == name
            assert action.findtext("Index") == "19"
            self.started = True
            response = ""
        else:
            raise AssertionError(action_name)
        return io.BytesIO(
            ('<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body>'
             f"<Response>{response}</Response></s:Body></s:Envelope>").encode()
        )

## @brief				Provide an isolated simulated player and network connection.
# @param monkeypatch	Pytest patching fixture.
# @return				Simulated player.
@pytest.fixture
def device(monkeypatch):
	player = FakeDevice()
	monkeypatch.setattr(urllib.request, "urlopen", player.urlopen)
	monkeypatch.setattr("time.sleep", lambda _: None)
	return player


## @brief				Run an Amazon queue transfer against the simulated players.
# @param sourceAction	Source action after the transfer.
# @param targetAction	Target action after the transfer.
# @return				Transfer result.
def runTransfer(sourceAction="stop", targetAction="play"):
	return transfer("192.168.10.41", "192.168.10.40", threading.Lock(), sourceAction, targetAction)


## @brief			Stop the source only after the target progresses.
def test_stopsSourceAfterTargetProgress(device):
	result = runTransfer()
	assert device.stopped
	assert set(result) == {
		"source_stopped", "sourceAction", "targetAction", "playlist", "track_count",
		"queue_index", "track_id", "title", "source_position_before_action",
		"target_position", "note",
	}
	assert result["track_id"] == track_id
	assert result["track_count"] == len(tracks)


## @brief			Accept English entity fields in the service call.
def test_acceptsEnglishEntityFields(device):
	class Log:
		def info(self, *args):
			pass

	addresses = {"source": "192.168.10.41", "target": "192.168.10.40"}
	prepared = {"playlist": "test", "queue_index": 1}
	prepareTransfer = Mock(return_value=prepared)
	startTransfer = Mock()
	confirmTransfer = Mock(return_value={"source_stopped": True})
	with patch.dict(namespace, {
		"log": Log(),
		"validateWiiMEntity": lambda entity, registry: addresses[entity],
		"transferQueueAmazon": prepareTransfer,
		"startTransferQueueAmazon": startTransfer,
		"confirmTransferQueueAmazon": confirmTransfer,
	}):
		result = namespace["wiim_transfer_amazon"](source="source", target="target")
	assert result["source_stopped"]
	prepareTransfer.assert_called_once_with(
		addresses["source"], addresses["target"], namespace["transferLock"], "keep", "play",
		lockAlreadyHeld=True, deferPlayback=True,
	)
	startTransfer.assert_called_once_with(addresses["target"], "test", 1)
	confirmTransfer.assert_called_once_with(addresses["source"], addresses["target"], prepared, "stop")


## @brief				Recover an Amazon target after preparation fails.
# @param playbackScript	Playback module globals.
def test_recoversFailedAmazonPreparation(playbackScript):
	addresses = {"source": "192.168.10.41", "target": "192.168.10.40"}
	saved = {"snapshot": "synthetic"}
	restored = []
	playbackScript["captureTransferTarget"] = lambda *_args: saved
	playbackScript["restoreTransferTarget"] = lambda item: restored.append(item) or []

	def failPreparation(*_args, **kwargs):
		kwargs["transferProgress"]["target_action_started"] = True
		raise RuntimeError("preparation failed")

	with patch.dict(namespace, {
		"validateWiiMEntity": lambda entity, _registry: addresses[entity],
		"transferQueueAmazon": failPreparation,
	}):
		with pytest.raises(RuntimeError, match="preparation failed.*recovery was attempted"):
			namespace["wiim_transfer_amazon"]("source", "target", restoreTargetOnFailure=True)
	assert restored == [saved]


## @brief			Expose recovery as a separate optional Amazon service field.
def test_exposesAmazonRecoveryServiceField():
	fields = json.loads(namespace["wiim_transfer_amazon"].__doc__.removeprefix("yaml"))["fields"]
	assert fields["restoreTargetOnFailure"]["selector"] == {"boolean": {}}
	assert fields["restoreTargetOnFailure"]["default"] is False
	assert fields["targetAction"]["selector"]["select"]["options"] == ["play"]


## @brief				Do not recover when an Amazon source action may have succeeded.
# @param playbackScript	Playback module globals.
def test_doesNotRecoverAfterAmazonSourceCommand(playbackScript):
	addresses = {"source": "192.168.10.41", "target": "192.168.10.40"}
	playbackScript["captureTransferTarget"] = lambda *_args: {}
	playbackScript["restoreTransferTarget"] = lambda _saved: pytest.fail("Unexpected recovery")

	def prepare(*_args, **kwargs):
		kwargs["transferProgress"]["target_action_started"] = True
		return {"playlist": "test", "queue_index": 1}

	def failConfirmation(*_args, **kwargs):
		kwargs["transferProgress"]["source_action_started"] = True
		raise RuntimeError("source confirmation failed")

	with patch.dict(namespace, {
		"validateWiiMEntity": lambda entity, _registry: addresses[entity],
		"transferQueueAmazon": prepare,
		"startTransferQueueAmazon": lambda *_args: None,
		"confirmTransferQueueAmazon": failConfirmation,
	}):
		with pytest.raises(RuntimeError, match="source command may have taken effect"):
			namespace["wiim_transfer_amazon"]("source", "target", restoreTargetOnFailure=True)


## @brief			Track command phases in the native Amazon transfer path.
def test_tracksAmazonTransferCommands(device):
	progress = {}
	transfer("192.168.10.41", "192.168.10.40", threading.Lock(), "stop", "play",
		transferProgress=progress)
	assert progress == {"target_action_started": True, "source_action_started": True}


## @brief			Mark the source command before Amazon confirmation sends it.
def test_tracksAmazonConfirmationSourceCommand(device, monkeypatch):
	device.started = True
	original = device.urlopen

	def failSource(request, context=None, timeout=None):
		if isinstance(request, str) and "192.168.10.41" in request and "setPlayerCmd:stop" in request:
			raise urllib.error.URLError("source command failed")
		return original(request, context=context, timeout=timeout)

	monkeypatch.setattr(urllib.request, "urlopen", failSource)
	prepared = {
		"queue_index": 19, "track_id": track_id,
		"search_url": "https://example.test/queue",
		"tracks": [(track.findtext("Id"), track.findtext("URL")) for track in tracks],
	}
	progress = {"target_action_started": True}
	with pytest.raises(RuntimeError, match="source command failed"):
		namespace["confirmTransferQueueAmazon"](
			"192.168.10.41", "192.168.10.40", prepared, "stop", progress
		)
	assert progress["source_action_started"] is True


## @brief			Reject a stopped source without changing the target.
def test_rejectsStoppedSourceBeforeTargetChanges(device):
	device.source_status = "stop"
	with pytest.raises(RuntimeError, match="source is not playing"):
		runTransfer()
	assert not device.created
	assert not device.started
	assert not device.source_actions


## @brief			Leave the source playing if target playback is not Amazon.
def test_keepsSourceForNonAmazonTarget(device):
	device.target_vendor = "OtherService"
	with pytest.raises(RuntimeError, match="Target playback was not confirmed"):
		runTransfer()
	assert device.started
	assert not device.source_actions


## @brief			Reject an empty queue without changing playback.
def test_rejectsEmptyQueueWithoutChangingDevices(device):
	device.empty_queue = True
	with pytest.raises(RuntimeError, match="Queue on .* is empty"):
		runTransfer()
	assert not device.started
	assert not device.source_actions


## @brief			Do not apply a source action if playback changes.
def test_sourceStatusChangeDoesNotApplySourceAction(device):
	device.source_status_changed = True
	with pytest.raises(RuntimeError, match="Playback changed"):
		runTransfer()
	assert device.source_actions == []


## @brief			Apply the selected source action after target playback starts.
@pytest.mark.parametrize("action", ["pause", "keep", "play"])
def test_appliesSelectedSourceAction(device, action):
	result = runTransfer(sourceAction=action)
	assert device.source_actions == ([] if action == "keep" else [action])
	assert device.source_status == ("pause" if action == "pause" else "play")
	assert not result["source_stopped"]
	assert result["sourceAction"] == action


## @brief			Reject invalid actions before changing the target.
@pytest.mark.parametrize(("sourceAction", "targetAction"), [("bad", "play"), ("stop", "bad")])
def test_rejectsInvalidActionsBeforeTargetChanges(device, sourceAction, targetAction):
	with pytest.raises(ValueError, match="Invalid .* action"):
		runTransfer(sourceAction, targetAction)
	assert not device.started
	assert not device.source_actions


## @brief			Reject a copied queue that differs from the source.
def test_rejectsMismatchingQueue(device):
	device.mismatch = True
	with pytest.raises(RuntimeError, match="copied queue does not match"):
		runTransfer()
	assert not device.started
	assert not device.stopped


## @brief			Keep the source playing if the target does not progress.
def test_keepsSourceWhenTargetDoesNotProgress(device):
	device.progress = False
	with pytest.raises(RuntimeError, match="Target playback was not confirmed"):
		runTransfer()
	assert device.started
	assert not device.stopped


## @brief			Keep the source playing if its current track changes.
def test_keepsSourceWhenTrackChanges(device):
	device.source_changed = True
	with pytest.raises(RuntimeError, match="Playback changed"):
		runTransfer()
	assert not device.stopped


## @brief			Ungroup the target before playback.
def test_ungroupsTargetBeforePlayback(device):
	device.grouped = True
	runTransfer()
	assert device.ungrouped
	assert device.started


## @brief			Report a SOAP fault without stopping the source.
def test_reportsSoapFaultWithoutStoppingSource(device):
	device.fault = True
	with pytest.raises(RuntimeError, match="HTTP 500.*SOAP fault 501"):
		runTransfer()
	assert not device.stopped
