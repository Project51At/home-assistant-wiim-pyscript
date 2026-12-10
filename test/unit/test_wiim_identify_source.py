## @file			test/unit/test_wiim_identify_source.py
# @brief			Tests for playback classification from radio metadata and queue structure.
# @details			Uses synthetic HTTP and SOAP responses without a Home Assistant installation.

"""Tests for WiiM playback classification."""

import html
import io
import json
from pathlib import Path

import pytest

from wiim_test_support import loadScript

scriptPath = Path(__file__).resolve().parents[2] / "src" / "pyscript" / "scripts" / "wiim" / "wiim_transfer.py"


## @brief			Distinguish radio, native Amazon queues and other queues by their metadata.
@pytest.mark.parametrize(
	("mediaClass", "searchUrl", "expected"),
	[
		("object.item.audioItem.audioBroadcast", "", "radio"),
		("object.item.audioItem.musicTrack", "https://example.test/search", "amazon_queue"),
		("object.item.audioItem.musicTrack", "", "queue"),
	],
)
def test_classifiesPlaybackFromStructure(monkeypatch, mediaClass, searchUrl, expected):
	namespace = loadScript(scriptPath)
	actions = []

	## @brief			Return synthetic player status and UPnP responses.
	def fakeUrlopen(request, context=None, timeout=None):
		if isinstance(request, str):
			return io.BytesIO(json.dumps({"status": "play", "vendor": "OtherService"}).encode())
		action = request.headers["Soapaction"].strip('"').split("#")[-1]
		actions.append(action)
		if action == "GetPositionInfo":
			metadata = f"<DIDL><class>{mediaClass}</class></DIDL>"
			body = f"<TrackMetaData>{html.escape(metadata)}</TrackMetaData>"
		elif action == "BrowseQueue":
			queue = (
				f"<PlayList><ListInfo><SearchUrl>{searchUrl}</SearchUrl></ListInfo>"
				"<Tracks><Track1><Id>track-1</Id><URL>https://example.test/track</URL></Track1></Tracks>"
				"</PlayList>"
			)
			body = f"<QueueContext>{html.escape(queue)}</QueueContext>"
		else:
			raise AssertionError(f"Unexpected UPnP action: {action}")
		return io.BytesIO(f"<Envelope><Body>{body}</Body></Envelope>".encode())

	monkeypatch.setattr("urllib.request.urlopen", fakeUrlopen)
	assert namespace["identifySource"]("192.168.10.41") == expected
	assert ("BrowseQueue" in actions) == (expected != "radio")
