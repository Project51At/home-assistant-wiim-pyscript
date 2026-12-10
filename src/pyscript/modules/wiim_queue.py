## @file		src/pyscript/modules/wiim_queue.py
# @brief		Shared WiiM queue snapshot and restoration helpers.
# @details		Used by WiiM Pyscript services that temporarily replace playback.

"""Shared helpers for reading and restoring WiiM player queues."""

# UPnP queue helpers shared by queue transfer and temporary playback flows.


## @brief			Extract comparable media fields from DIDL metadata.
# @param metadata	DIDL-Lite metadata string.
# @return			Tuple of title, artist, album, and artwork.
def getMediaFields(metadata: str) -> tuple:
	"""Extract comparable track metadata fields from DIDL-Lite XML."""
	import xml.etree.ElementTree as elementTree

	root = elementTree.fromstring(metadata)
	return tuple(
		root.findtext(f".//{{*}}{field}") or ""
		for field in ("title", "artist", "album", "albumArtURI")
	)


## @brief		Validate that a media URI is a playable HTTP stream.
# @param uri	Media URI to validate.
# @return		None when the URI uses HTTP or HTTPS.
def requirePlayableUrl(uri: str):
	"""Reject URIs that cannot be sent directly to a WiiM player."""
	import urllib.parse

	parsed = urllib.parse.urlsplit(uri or "")
	if parsed.scheme not in ("http", "https") or not parsed.hostname:
		raise RuntimeError("The source did not provide a playable HTTP stream URL.")


## @brief				Parse WiiM UPnP queue XML into normalized track records.
# @param queueContext	QueueContext XML returned by the WiiM BrowseQueue action.
# @return				Track tuples containing URL, DIDL metadata, and comparable media fields.
# @param strict			Raise ValueError for malformed XML or incomplete track entries.
def parseQueueContext(queueContext: str, strict: bool = False) -> list:
	"""Parse QueueContext to (URL, DIDL metadata, comparable fields) tuples.

	An empty list means no usable queue in permissive mode. With strict=True,
	malformed XML or incomplete entries raise ValueError; an absent context remains
	an empty result so callers can distinguish unsupported queue browsing.
	"""
	import xml.etree.ElementTree as elementTree

	if not queueContext:
		return []
	try:
		root = elementTree.fromstring(queueContext)
	except elementTree.ParseError as exc:
		if strict:
			raise ValueError("WiiM QueueContext is not valid XML.") from exc
		return []
	trackNodes = root.find("Tracks")
	if trackNodes is None:
		if strict:
			raise ValueError("WiiM QueueContext has no Tracks element.")
		return []
	tracks = []
	for node in trackNodes:
		uri = node.findtext("URL")
		metadata = node.findtext("Metadata")
		if not uri or not metadata:
			if strict:
				raise ValueError("WiiM QueueContext contains a track without URL or metadata.")
			return []
		try:
			requirePlayableUrl(uri)
			fields = getMediaFields(metadata)
		except (ValueError, RuntimeError, elementTree.ParseError) as exc:
			if strict:
				raise ValueError(f"WiiM QueueContext contains an invalid track: {exc}") from exc
			return []
		tracks.append((uri, metadata, fields))
	return tracks

# Home Assistant queue snapshot and restore helpers for temporary playback.

## @brief			Extract queue items from a WiiM queue service response.
# @param response	Response returned by the WiiM get_queue action.
# @return			Queue item dictionaries, or an empty list.
def extractQueueItems(response: dict) -> list:
	"""Normalize direct and entity-keyed queue service responses."""
	if not isinstance(response, dict):
		return []
	if isinstance(response.get("queue"), list):
		return response["queue"]
	for value in response.values():
		if isinstance(value, dict) and isinstance(value.get("queue"), list):
			return value["queue"]
	return []


## @brief			Read the current WiiM queue for later restoration.
# @param player		WiiM media player entity ID.
# @return			Queue items and whether the player supports queue browsing.
def captureQueueSnapshot(player: str) -> dict:
	"""Read the current HA queue; available=False means queue browsing is unsupported.

	An available snapshot can still have an empty queue, which is different from
	queue browsing being unavailable. Device/service errors are allowed to reach
	the caller so it can report a failed snapshot separately.
	"""
	if not player or not player.startswith("media_player."):
		raise ValueError("player must be a media_player entity ID.")
	attributes = state.getattr(player)
	if attributes is None:
		raise ValueError(f"WiiM player {player} was not found in Home Assistant.")
	capabilities = attributes.get("capabilities") or {}
	queueBrowse = attributes.get("queue_browse", capabilities.get("queue_browse", False))
	if not queueBrowse:
		return {"available": False, "queue": []}
	response = service.call(
		"wiim",
		"get_queue",
		entity_id=player,
		blocking=True,
		return_response=True,
	)
	return {"available": True, "queue": extractQueueItems(response)}


## @brief			Read a playable URI from a WiiM queue item.
# @param item		Queue item returned by the WiiM integration.
# @return			Playable URI, or None when the item has no URI.
def getQueueItemUri(item: dict):
	"""Extract a media URI from the supported WiiM queue item fields."""
	if not isinstance(item, dict):
		return None
	for key in ("url", "uri", "media_content_id"):
		value = item.get(key)
		if isinstance(value, str) and value.strip():
			return value.strip()
	return None


## @brief					Restore a saved queue on a WiiM player.
# @param player				WiiM media player entity ID.
# @param queue				Queue item dictionaries captured by captureQueueSnapshot.
# @param mediaContentId		Previously playing media ID used to select its queue index.
# @param queuePosition		Previously reported one-based HA queue position as a fallback.
# @return					Restoration result and the selected queue index.
def restoreQueueSnapshot(
	player: str,
	queue: list,
	mediaContentId: str = "",
	queuePosition: int = 0,
) -> dict:
	"""Rebuild a captured queue and select its previous current item.

	Items are replayed through media_player.play_media; missing content types use
	"music". The saved HA position is one-based; the WiiM play_queue service
	expects a zero-based queue_position. The media_content_id takes precedence.
	"""
	if not player or not player.startswith("media_player."):
		raise ValueError("player must be a media_player entity ID.")
	if not isinstance(queue, list) or not queue:
		return {"restored": False, "reason": "The saved queue is empty or unavailable."}
	# Validate every item before replacing the player's current queue.
	items = []
	for item in queue:
		uri = getQueueItemUri(item)
		if not uri:
			return {"restored": False, "reason": "A saved queue item has no playable URL."}
		mediaType = item.get("media_content_type")
		items.append((uri, mediaType or "music"))

	for index, (uri, mediaType) in enumerate(items):
		service.call(
			"media_player",
			"play_media",
			entity_id=player,
			media={"media_content_id": uri, "media_content_type": mediaType},
			enqueue="replace" if index == 0 else "add",
			blocking=True,
		)

	currentIndex = 0
	for index, (uri, _) in enumerate(items):
		if mediaContentId and uri == mediaContentId:
			currentIndex = index
			break
	else:
		try:
			currentIndex = max(0, min(int(queuePosition or 0) - 1, len(items) - 1))
		except (TypeError, ValueError):
			currentIndex = 0

	service.call(
		"wiim",
		"play_queue",
		entity_id=player,
		queue_position=currentIndex,
		blocking=True,
	)
	return {"restored": True, "track_count": len(items), "queue_position": currentIndex}
