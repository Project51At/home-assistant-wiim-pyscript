## @file			test/unit/test_wiim_queue.py
# @brief			Test shared WiiM queue helpers offline.
# @details			Uses synthetic Home Assistant service calls.

"""Offline tests for the WiiM queue module."""

import importlib
from unittest.mock import Mock

import pytest

from pyscript.modules import wiim_queue


## @brief			Import the queue module without a Home Assistant installation.
def test_importsWiiMQueue():
	importlib.import_module("pyscript.modules.wiim_queue")


## @brief				Restore the correct item using a saved HA queue position or media ID.
# @param monkeypatch	Pytest patching fixture.
# @param mediaContentId	Saved media ID, possibly missing or not present in the queue.
# @param queuePosition	One-based HA queue position.
# @param expectedIndex	Expected zero-based play_queue index.
@pytest.mark.parametrize(
	("mediaContentId", "queuePosition", "expectedIndex"),
	[
		("", 1, 0), ("", 2, 1), ("", 3, 2),
		("http://example.test/missing", 1, 0),
		("http://example.test/missing", 2, 1),
		("http://example.test/missing", 3, 2),
		("http://example.test/third", 1, 2),
		("", 0, 0), ("", -1, 0), ("", None, 0), ("", "invalid", 0), ("", 99, 2),
	],
)
def test_restoresSavedQueuePosition(monkeypatch, mediaContentId, queuePosition, expectedIndex):
	service = Mock()
	monkeypatch.setattr(wiim_queue, "service", service, raising=False)
	queue = [{"url": f"http://example.test/{name}"} for name in ("first", "second", "third")]

	result = wiim_queue.restoreQueueSnapshot(
		"media_player.test", queue, mediaContentId, queuePosition
	)

	service.call.assert_any_call(
		"wiim", "play_queue", entity_id="media_player.test",
		queue_position=expectedIndex, blocking=True,
	)
	assert result["queue_position"] == expectedIndex
