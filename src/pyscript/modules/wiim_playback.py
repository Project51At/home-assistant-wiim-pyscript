## @file		src/pyscript/modules/wiim_playback.py
# @brief		Shared WiiM playback snapshot and restoration helpers.
# @details		Supports best-effort recovery after temporary playback changes.

"""Shared WiiM playback snapshot and restoration helpers."""

import time

from wiim_common import validateLocalIPv4, validateWiiMEntity
from wiim_group import getGroupMaster, getGroupRole, waitForGroupMembers, waitForGroupSolo
from wiim_queue import captureQueueSnapshot, restoreQueueSnapshot


## @brief		Read the playback status directly from a WiiM player.
# @param ip		Local IP address of the WiiM player.
# @return		Player status such as play, pause, or load.
# @throws		RuntimeError when the player status cannot be read.
def getWiiMPlaybackStatus(ip: str) -> str:
	"""Read the device status rather than Home Assistant's optimistic state."""
	try:
		address = validateLocalIPv4(ip)
	except ValueError as exc:
		raise RuntimeError("WiiM player address is invalid.") from exc
	return readWiiMPlaybackStatus(address)


## @brief		Read the playback status using a validated local player address.
# @param ip		Validated local IP address of the WiiM player.
# @return		Player status such as play, pause, or load.
# @throws		RuntimeError when the player status cannot be read.
@pyscript_executor
def readWiiMPlaybackStatus(ip: str) -> str:
	"""Read device status in a native executor without calling Pyscript functions."""
	import json
	import ssl
	import urllib.error
	import urllib.request

	try:
		with urllib.request.urlopen(
			f"https://{ip}/httpapi.asp?command=getPlayerStatusEx",
			context=ssl._create_unverified_context(),
			timeout=10,
		) as response:
			status = json.load(response)["status"]
		if not isinstance(status, str) or not status:
			raise ValueError("Invalid playback status")
		return status
	except (urllib.error.URLError, TimeoutError) as exc:
		raise RuntimeError("Could not read WiiM playback status.") from exc
	except (KeyError, TypeError, ValueError) as exc:
		raise RuntimeError("WiiM playback status is invalid.") from exc


## @brief		Capture the WiiM-native queue and current queue index.
# @param ip		Local IP address of the WiiM player.
# @return		QueueContext snapshot containing the saved queue and current index.
# @throws		RuntimeError when the current WiiM queue cannot be read or validated.
@pyscript_executor
def captureWiiMQueueSnapshot(ip: str):
	"""Read QueueContext before the doorbell replaces the player's queue."""
	import asyncio
	import xml.etree.ElementTree as elementTree

	from async_upnp_client.exceptions import UpnpError
	from pywiim.upnp import UpnpClient

	async def readQueue():
		client = await UpnpClient.create(ip, f"http://{ip}:49152/description.xml")
		try:
			try:
				response = await client.async_call_action(
					"play_queue", "BrowseQueue", {"QueueName": "CurrentQueue"}
				)
			except UpnpError as exc:
				raise RuntimeError(f"BrowseQueue(CurrentQueue) failed: {exc}") from exc
			context = response.get("QueueContext")
			if not context:
				raise RuntimeError("BrowseQueue(CurrentQueue) returned no QueueContext.")
			root = elementTree.fromstring(context)
			tracks = root.find("Tracks")
			name = root.findtext("ListName")
			if tracks is None or len(tracks) == 0:
				raise RuntimeError("The WiiM QueueContext contains no tracks.")
			indexResponse = await client.async_call_action(
				"play_queue", "GetQueueIndex", {"QueueName": "CurrentQueue"}
			)
			queueIndex = int(indexResponse.get("CurrentIndex", 1))
			if not 1 <= queueIndex <= len(tracks):
				raise RuntimeError(
					f"CurrentIndex {queueIndex} is outside the queue length {len(tracks)}."
				)
			return {
				"context": context,
				"name": name or "CurrentQueue",
				"index": queueIndex,
				"track_count": len(tracks),
			}
		finally:
			await client.close()

	return asyncio.run(readQueue())


## @brief			Read the current index from the WiiM-native queue.
# @param ip			Local IP address of the WiiM player.
# @param queueName	WiiM queue name to inspect.
# @return			Current queue index as a 1-based integer.
@pyscript_executor
def getWiiMQueueIndex(ip: str, queueName: str = "CurrentQueue"):
	"""Read the active WiiM queue index without relying on HA queue attributes."""
	import asyncio

	from pywiim.upnp import UpnpClient

	async def readQueueIndex():
		client = await UpnpClient.create(ip, f"http://{ip}:49152/description.xml")
		try:
			response = await client.async_call_action(
				"play_queue", "GetQueueIndex", {"QueueName": queueName}
			)
			return int(response["CurrentIndex"])
		finally:
			await client.close()

	return asyncio.run(readQueueIndex())


## @brief				Restore a saved WiiM-native queue.
# @param ip				Local IP address of the WiiM player.
# @param queueSnapshot	Unmodified QueueContext and 1-based queue index to restore.
# @return				Restoration result and queue details.
@pyscript_executor
def restoreWiiMQueueSnapshot(ip: str, queueSnapshot: dict) -> dict:
	"""Rebuild a WiiM-native queue from the original, unmodified QueueContext."""
	import asyncio

	from pywiim.upnp import UpnpClient

	async def restoreQueue():
		upnp = await UpnpClient.create(ip, f"http://{ip}:49152/description.xml")
		try:
			# Preserve the saved ListName; the integration selects the active CurrentQueue.
			await upnp.async_call_action(
				"play_queue",
				"CreateQueue",
				{"QueueContext": queueSnapshot["context"]},
			)
			return {
				"restored": True,
				"track_count": queueSnapshot["track_count"],
				"requested_queue_index": queueSnapshot["index"],
				"queue_name": "CurrentQueue",
			}
		finally:
			await upnp.close()

	return asyncio.run(restoreQueue())


## @brief				Read the active WiiM queue and transport positions.
# @param ip				Local IP address of the WiiM player.
# @return				1-based queue index and transport track number.
@pyscript_executor
def getWiiMQueuePlaybackPosition(ip: str) -> dict:
	"""Read both WiiM position reports for verifying a queue start."""
	import asyncio

	from pywiim.upnp import UpnpClient

	async def readPosition():
		upnp = await UpnpClient.create(ip, f"http://{ip}:49152/description.xml")
		try:
			indexResponse = await upnp.async_call_action(
				"play_queue", "GetQueueIndex", {"QueueName": "CurrentQueue"}
			)
			positionInfo = await upnp.get_position_info()
			return {
				"current_queue_index": int(indexResponse.get("CurrentIndex", 0)),
				"transport_track": int(positionInfo.get("Track", 0)),
			}
		finally:
			await upnp.close()

	return asyncio.run(readPosition())


## @brief			Capture one WiiM player's playback and volume state.
# @param entityId	WiiM media player entity ID.
# @param groupRole	Player role before the temporary group is created.
# @return			Snapshot containing state, queue, metadata and volume.
def capturePlayerSnapshot(entityId: str, groupRole: str) -> dict:
	"""Capture current media, queue, volume, and playback mode for one player."""
	attributes = state.getattr(entityId) or {}
	playerState = state.get(entityId)
	if playerState in ("unknown", "unavailable", None):
		raise ValueError(f"WiiM player {entityId} is not available.")

	snapshot = {
		"entity_id": entityId,
		"ip_address": attributes.get("ip_address"),
		"state": playerState,
		"group_role": groupRole,
		"volume_level": attributes.get("volume_level"),
		"media_content_id": attributes.get("media_content_id"),
		"media_content_type": attributes.get("media_content_type"),
		"media_position": attributes.get("media_position"),
		"source": attributes.get("source"),
		"source_list": attributes.get("source_list") or [],
		"shuffle": attributes.get("shuffle"),
		"repeat": attributes.get("repeat"),
		"queue_position": attributes.get("queue_position"),
		"queue": None,
		"native_queue": None,
		"queue_error": None,
	}

	# A group shares its queue, so capture it only from the master or a solo player.
	if groupRole != "slave":
		queueErrors = []
		ip = attributes.get("ip_address")
		capabilities = attributes.get("capabilities") or {}
		queueBrowse = attributes.get("queue_browse", capabilities.get("queue_browse", False))
		canBrowseNativeQueue = bool(ip) and (
			playerState in ("playing", "paused") or queueBrowse
		)
		if canBrowseNativeQueue:
			try:
				snapshot["native_queue"] = captureWiiMQueueSnapshot(ip)
				log.info(
					"WiiM doorbell saved queue on %s at track %s/%s",
					entityId,
					snapshot["native_queue"]["index"],
					snapshot["native_queue"]["track_count"],
				)
			except Exception as exc:
				queueErrors.append(str(exc))

		# Amazon queues may be browsable through WiiM UPnP even when HA does not
		# expose queue browsing for the currently selected source.
		if not snapshot["native_queue"] and queueBrowse:
			try:
				response = captureQueueSnapshot(entityId)
				snapshot["queue"] = response.get("queue")
				snapshot["queue_available"] = bool(response.get("available"))
			except Exception as exc:
				queueErrors.append(str(exc))
		if not snapshot["native_queue"] and not snapshot.get("queue") and queueErrors:
			snapshot["queue_error"] = "; ".join(queueErrors)
	return snapshot


## @brief			Capture one player's snapshot without aborting a parallel capture batch.
# @param entityId	WiiM media player entity ID.
# @param groupRole	Player role before the temporary group is created.
# @return			Snapshot result or a formatted capture error.
def capturePlayerSnapshotResult(entityId: str, groupRole: str) -> dict:
	"""Return either the player's snapshot or its capture error for task collection."""
	try:
		return {"snapshot": capturePlayerSnapshot(entityId, groupRole), "error": None}
	except Exception as exc:
		return {"snapshot": None, "error": f"Could not snapshot {entityId}: {exc}"}


## @brief			Ensure active playback can be restored before replacing any queue.
# @param snapshots	Player snapshots captured before the temporary group is created.
# @return			None when every playing or paused player has a recoverable media state.
def validateRestorablePlayback(snapshots: dict):
	"""Fail before playback changes when an active queue could not be captured."""
	unrestorable = []
	for entityId, snapshot in snapshots.items():
		# The saved group master owns the queue shared by its original slaves.
		if snapshot.get("group_role") == "slave":
			continue
		if snapshot.get("state") not in ("playing", "paused"):
			continue
		hasNativeQueue = bool(snapshot.get("native_queue"))
		hasHAQueue = bool(snapshot.get("queue"))
		hasCurrentMedia = bool(snapshot.get("media_content_id"))
		isAmazonSource = "amazon" in str(snapshot.get("source") or "").casefold()
		if (isAmazonSource and not hasNativeQueue) or not (
			hasNativeQueue or hasHAQueue or hasCurrentMedia
		):
			unrestorable.append(entityId)
	if unrestorable:
		players = ", ".join(unrestorable)
		raise RuntimeError(
			f"Cannot safely replace playback because the current queue could not be saved for: {players}."
		)


## @brief				Run a Home Assistant action while collecting restore errors.
# @param errors			List that receives formatted action errors.
# @param label			Description of the attempted restoration action.
# @param domain			Home Assistant action domain.
# @param action			Home Assistant action name.
# @param parameters		Action parameters.
# @return				True when the action completed successfully.
def runRestoreAction(errors: list, label: str, domain: str, action: str, **parameters):
	"""Run one restore action without preventing later restore steps."""
	try:
		service.call(domain, action, blocking=True, **parameters)
		return True
	except Exception as exc:
		error = f"{label}: {exc}"
		errors.append(error)
		log.error("WiiM doorbell restore failed: %s", error)
		return False


## @brief			Restore a saved queue or fall back to its current media.
# @param snapshot	Player snapshot captured before the temporary grouping.
# @param errors		List that receives restoration errors.
# @return			True when the saved queue was restored.
def restoreQueueOrMedia(snapshot: dict, errors: list) -> bool:
	"""Restore the queue when possible, otherwise restore the saved source or track."""
	entityId = snapshot["entity_id"]
	nativeQueue = snapshot.get("native_queue")
	queue = snapshot.get("queue")
	restoredQueue = False
	nativeQueueRestoreFailed = False
	if nativeQueue:
		try:
			result = restoreWiiMQueueSnapshot(snapshot["ip_address"], nativeQueue)
			restoredQueue = bool(result.get("restored"))
			shouldStart = snapshot.get("state") in ("playing", "paused")
			if restoredQueue and shouldStart:
				currentQueueIndex = 0
				transportTrack = 0
				haQueuePosition = 0
				for attempt in range(3):
					# Reissue the same selection only while WiiM has not reached the saved track.
					service.call(
						"wiim",
						"play_queue",
						entity_id=entityId,
						queue_position=nativeQueue["index"] - 1,
						blocking=True,
					)
					for positionCheck in range(6):
						positionResult = getWiiMQueuePlaybackPosition(snapshot["ip_address"])
						currentQueueIndex = positionResult["current_queue_index"]
						transportTrack = positionResult["transport_track"]
						haQueuePosition = int((state.getattr(entityId) or {}).get("queue_position", 0))
						if (
							currentQueueIndex == nativeQueue["index"]
							and transportTrack == nativeQueue["index"]
							and haQueuePosition == nativeQueue["index"]
						):
							break
						if positionCheck < 5:
							task.sleep(0.25)
					if (
						currentQueueIndex == nativeQueue["index"]
						and transportTrack == nativeQueue["index"]
						and haQueuePosition == nativeQueue["index"]
					):
						break
				result.update(
					{
						"restored": (
							currentQueueIndex == nativeQueue["index"]
							and transportTrack == nativeQueue["index"]
							and haQueuePosition == nativeQueue["index"]
						),
						"current_queue_index": currentQueueIndex,
						"transport_track": transportTrack,
						"ha_queue_position": haQueuePosition,
					}
				)
				restoredQueue = bool(result.get("restored"))
			if restoredQueue:
				nativeQueue["restore_queue_name"] = result.get("queue_name")
				log.info(
					"WiiM doorbell restored queue on %s: name=%s requested=%s current_queue=%s transport_track=%s of %s",
					entityId,
					result.get("queue_name"),
					result.get("requested_queue_index"),
					result.get("current_queue_index"),
					result.get("transport_track"),
					result.get("track_count"),
				)
			if not restoredQueue:
				nativeQueueRestoreFailed = True
				errors.append(
					f"Could not restore WiiM queue {result.get('queue_name')} on {entityId} at track "
					f"{result.get('requested_queue_index')}: WiiM reports queue index "
					f"{result.get('current_queue_index')} and transport track "
					f"{result.get('transport_track')} (HA queue position "
					f"{result.get('ha_queue_position')})."
				)
		except Exception as exc:
			nativeQueueRestoreFailed = True
			errors.append(f"Could not restore WiiM queue on {entityId}: {exc}")

	if not restoredQueue and not nativeQueueRestoreFailed and isinstance(queue, list) and queue:
		try:
			result = restoreQueueSnapshot(
				entityId,
				queue,
				snapshot.get("media_content_id") or "",
				snapshot.get("queue_position") or 0,
			)
			restoredQueue = bool(result.get("restored"))
			if not restoredQueue:
				errors.append(f"Could not restore queue on {entityId}: {result.get('reason', 'unknown reason')}")
		except Exception as exc:
			errors.append(f"Could not restore queue on {entityId}: {exc}")

	if not restoredQueue and not nativeQueueRestoreFailed and snapshot.get("media_content_id"):
		mediaType = snapshot.get("media_content_type") or "music"
		runRestoreAction(
			errors,
			f"Could not restore current media on {entityId}",
			"media_player",
			"play_media",
			entity_id=entityId,
			media={"media_content_id": snapshot["media_content_id"], "media_content_type": mediaType},
		)
	elif (
		not restoredQueue
		and not nativeQueueRestoreFailed
		and snapshot.get("state") not in ("idle", "off", "standby")
		and snapshot.get("source")
		and snapshot.get("source") in snapshot.get("source_list", [])
	):
		runRestoreAction(
			errors,
			f"Could not restore source on {entityId}",
			"media_player",
			"select_source",
			entity_id=entityId,
			source=snapshot["source"],
		)

	if isinstance(queue, list) and queue and not restoredQueue:
		errors.append(f"The original queue for {entityId} could not be rebuilt; current media fallback was used.")
	if (
		not restoredQueue
		and not nativeQueue
		and not (isinstance(queue, list) and queue)
		and snapshot.get("state") in ("playing", "paused")
	):
		errors.append(f"The original queue for {entityId} was not available; only its current media could be restored.")
	return restoredQueue


## @brief			Pause a restored Amazon queue after the WiiM player starts playback.
# @param snapshot	Player snapshot captured before the temporary grouping.
# @param errors		List receiving any playback or pause warnings.
def restoreAmazonPause(snapshot: dict, errors: list):
	"""Wait for device playback and retry one pause if the first does not take effect."""
	entityId = snapshot["entity_id"]
	deadline = time.monotonic() + 15
	pausedSince = None
	lastPause = None
	attempts = 0
	while True:
		try:
			playbackStatus = getWiiMPlaybackStatus(snapshot.get("ip_address"))
		except RuntimeError as exc:
			error = f"Could not verify WiiM playback on {entityId}: {exc}"
			errors.append(error)
			log.error("WiiM doorbell restore failed: %s", error)
			if not attempts:
				runRestoreAction(
					errors, f"Could not pause {entityId}", "media_player", "media_pause",
					entity_id=entityId,
				)
			return
		now = time.monotonic()
		if playbackStatus == "pause" and attempts:
			if pausedSince is None:
				pausedSince = now
			if now - pausedSince >= 3:
				return
		else:
			pausedSince = None
		if now >= deadline:
			break
		if (
			playbackStatus == "play"
			and attempts < 2
			and (lastPause is None or now - lastPause >= 3)
		):
			if not runRestoreAction(
				errors, f"Could not pause {entityId}", "media_player", "media_pause",
				entity_id=entityId,
			):
				return
			attempts += 1
			lastPause = time.monotonic()
		remaining = deadline - time.monotonic()
		if remaining <= 0:
			break
		task.sleep(min(1, remaining))

	error = f"Could not confirm paused Amazon playback on {entityId} after restoring the queue."
	errors.append(error)
	log.error("WiiM doorbell restore failed: %s", error)
	if not attempts:
		runRestoreAction(
			errors, f"Could not pause {entityId}", "media_player", "media_pause",
			entity_id=entityId,
		)


## @brief				Restore a player's transport state and playback position.
# @param snapshot		Player snapshot captured before the temporary grouping.
# @param errors			List that receives restoration errors.
# @return				None after attempting transport-state restoration.
# @param queueRestored	True when queue restoration already started the saved track.
def restorePlayerTransportState(snapshot: dict, errors: list, queueRestored: bool = False):
	"""Restore playing, paused, stopped, and saved track-position state."""
	entityId = snapshot["entity_id"]
	previousState = snapshot.get("state")
	if previousState == "playing":
		# PlayQueueWithIndex already starts a successfully restored queue at its saved track.
		if not queueRestored:
			runRestoreAction(errors, f"Could not resume {entityId}", "media_player", "media_play", entity_id=entityId)
		position = snapshot.get("media_position")
		if position is not None:
			runRestoreAction(
				errors,
				f"Could not restore playback position on {entityId}",
				"media_player",
				"media_seek",
				entity_id=entityId,
				seek_position=position,
			)
	elif previousState == "paused":
		if (
			queueRestored
			and snapshot.get("native_queue")
			and "amazon" in str(snapshot.get("source") or "").casefold()
		):
			restoreAmazonPause(snapshot, errors)
		else:
			runRestoreAction(errors, f"Could not pause {entityId}", "media_player", "media_pause", entity_id=entityId)
	elif previousState == "off":
		runRestoreAction(errors, f"Could not turn off {entityId}", "media_player", "turn_off", entity_id=entityId)
	elif previousState in ("idle", "standby") and state.get(entityId) in ("playing", "paused"):
		runRestoreAction(errors, f"Could not stop {entityId}", "media_player", "media_stop", entity_id=entityId)


## @brief			Restore a player's shuffle and repeat settings.
# @param snapshot	Player snapshot captured before the temporary grouping.
# @param errors		List that receives restoration errors.
# @return			None after attempting mode restoration.
def restorePlaybackModes(snapshot: dict, errors: list):
	"""Restore saved shuffle and repeat settings when available."""
	entityId = snapshot["entity_id"]
	attributes = state.getattr(entityId) or {}
	shuffle = snapshot.get("shuffle")
	if isinstance(shuffle, bool) and attributes.get("shuffle") != shuffle:
		runRestoreAction(
			errors,
			f"Could not restore shuffle on {entityId}",
			"media_player",
			"shuffle_set",
			entity_id=entityId,
			shuffle=shuffle,
		)
	repeat = snapshot.get("repeat")
	if repeat in ("off", "one", "all") and attributes.get("repeat") != repeat:
		runRestoreAction(
			errors,
			f"Could not restore repeat mode on {entityId}",
			"media_player",
			"repeat_set",
			entity_id=entityId,
			repeat=repeat,
		)


## @brief			Restore one player's previous playback state and queue.
# @param snapshot	Player snapshot captured before the temporary grouping.
# @param errors		List that receives restoration errors.
# @return			None after attempting playback restoration.
def restorePlayerPlayback(snapshot: dict, errors: list):
	"""Run the queue/media, transport-state, and mode restoration steps."""
	queueRestored = restoreQueueOrMedia(snapshot, errors)
	restorePlayerTransportState(snapshot, errors, queueRestored)
	restorePlaybackModes(snapshot, errors)
	nativeQueue = snapshot.get("native_queue")
	if queueRestored and nativeQueue:
		try:
			finalIndex = getWiiMQueueIndex(
				snapshot["ip_address"], nativeQueue.get("restore_queue_name", nativeQueue["name"])
			)
			finalTitle = (state.getattr(snapshot["entity_id"]) or {}).get("media_title")
			log.info(
				"WiiM doorbell final restored queue on %s reports track %s/%s (%s)",
				snapshot["entity_id"],
				finalIndex,
				nativeQueue["track_count"],
				finalTitle,
			)
		except Exception as exc:
			log.warning("WiiM doorbell could not verify the final queue index on %s: %s", snapshot["entity_id"], exc)


## @brief			Wait for a restored player to remain paused.
# @param entityId	WiiM player whose paused state should be restored.
# @throws			TimeoutError if sampled states are not paused for three seconds.
def waitForStablePause(entityId: str):
	"""Confirm paused state in one-second samples over three seconds, within fifteen seconds."""
	deadline = time.monotonic() + 15
	pausedSince = None
	while True:
		now = time.monotonic()
		if state.get(entityId) == "paused":
			if pausedSince is None:
				pausedSince = now
			if now - pausedSince >= 3:
				return
		else:
			pausedSince = None
		if now >= deadline:
			raise TimeoutError(f"Timed out waiting for {entityId} to remain paused.")
		task.sleep(min(1, deadline - now))


## @brief				Capture a transfer target and its complete original group.
# @param source			Source player entity ID.
# @param target			Target player entity ID.
# @param registry		Home Assistant entity registry.
# @return				Target playback snapshot and its original group, if any.
# @throws				RuntimeError when the original state cannot be safely captured.
def captureTransferTarget(source: str, target: str, registry) -> dict:
	"""Capture enough state for a best-effort transfer rollback."""
	attributes = state.getattr(target) or {}
	role = attributes.get("group_role")
	members = attributes.get("group_members")
	if role == "solo":
		if members is not None and (
			not isinstance(members, (list, tuple, set))
			or any(member != target for member in members)
		):
			raise RuntimeError(f"Target group state is inconsistent for {target}.")
		group = None
	elif role in ("master", "slave"):
		master = getGroupMaster(target)
		masterAttributes = state.getattr(master) if master else None
		members = masterAttributes.get("group_members") if masterAttributes else None
		if not isinstance(members, (list, tuple, set)):
			raise RuntimeError(f"Could not capture the complete target group for {target}.")
		members = list(members)
		if len(set(members)) < 2 or master not in members or target not in members:
			raise RuntimeError(f"Could not capture the complete target group for {target}.")
		for member in members:
			validateWiiMEntity(member, registry)
			expectedRole = "master" if member == master else "slave"
			if getGroupRole(member) != expectedRole:
				raise RuntimeError(f"Target group roles are inconsistent for {member}.")
		if role == "master" and source in members:
			raise RuntimeError("The source belongs to the target master's group; transfer is unsafe.")
		group = {"master": master, "members": members}
	else:
		raise RuntimeError(f"Target group role is unknown for {target}.")
	snapshot = capturePlayerSnapshot(target, role)
	if role != "slave" and snapshot.get("state") not in ("playing", "paused", "idle", "off", "standby"):
		raise RuntimeError(f"Target playback state cannot be restored for {target}.")
	validateRestorablePlayback({target: snapshot})
	return {"snapshot": snapshot, "group": group}


## @brief				Restore a transfer target without changing unrelated groups.
# @param saved			Snapshot returned by captureTransferTarget.
# @return				Restoration warnings.
# @throws				RuntimeError when group changes make restoration unsafe.
def restoreTransferTarget(saved: dict) -> list:
	"""Attempt recovery only when current group membership is still compatible."""
	snapshot = saved["snapshot"]
	target = snapshot["entity_id"]
	group = saved["group"]
	attributes = state.getattr(target) or {}
	role = attributes.get("group_role")
	members = attributes.get("group_members")
	if snapshot["group_role"] == "slave":
		waitForGroupSolo(target, 30)
		attributes = state.getattr(target) or {}
		role = attributes.get("group_role")
		members = attributes.get("group_members")
		master = group["master"]
		expected = set(group["members"])
		if role != "solo" or (
			members is not None and (
				not isinstance(members, (list, tuple, set))
				or any(member != target for member in members)
			)
		):
			raise RuntimeError("The target group changed; target was not rejoined.")
		remaining = expected - {target}
		deadline = time.monotonic() + 15
		while True:
			masterAttributes = state.getattr(master) or {}
			masterRole = masterAttributes.get("group_role")
			masterMembers = masterAttributes.get("group_members")
			if not isinstance(masterMembers, (list, tuple, set)):
				masterMembers = [] if masterMembers is None else None
			if masterMembers is None:
				raise RuntimeError("The previous group membership is invalid; target was not rejoined.")
			masterMembers = set(masterMembers)
			if (
				(masterRole == "master" and masterMembers == remaining)
				or (remaining == {master} and masterRole == "solo" and masterMembers <= {master})
			):
				break
			if masterRole == "master" and masterMembers == expected:
				remainingTime = deadline - time.monotonic()
				if remainingTime > 0:
					task.sleep(min(1, remainingTime))
					continue
			raise RuntimeError("The previous group changed or did not settle; target was not rejoined.")
		attributes = state.getattr(target) or {}
		members = attributes.get("group_members")
		if attributes.get("group_role") != "solo" or (
			members is not None and (
				not isinstance(members, (list, tuple, set))
				or any(member != target for member in members)
			)
		):
			raise RuntimeError("The target group changed; target was not rejoined.")
		service.call(
			"media_player", "join", entity_id=master, group_members=[target], blocking=True
		)
		waitForGroupMembers(master, group["members"], 45, exact=True)
		return []

	if group is None:
		if role != "solo" or (
			members is not None and (
				not isinstance(members, (list, tuple, set))
				or any(member != target for member in members)
			)
		):
			raise RuntimeError("The target group changed; playback was not restored.")
	elif role != "master" or not isinstance(members, (list, tuple, set)) or (
		set(members) != set(group["members"])
	):
		raise RuntimeError("The target group changed; playback was not restored.")
	errors = []
	restorePlayerPlayback(snapshot, errors)
	if snapshot.get("state") == "paused":
		try:
			waitForStablePause(target)
		except TimeoutError as exc:
			errors.append(str(exc))
	return errors


## @brief				Report a transfer error and attempt safe target recovery.
# @param error			Original transfer error.
# @param progress		Flags indicating which player commands were attempted.
# @param saved			Original target snapshot.
# @throws				RuntimeError containing the original error and recovery outcome.
def recoverTransferFailure(error: Exception, progress: dict, saved: dict):
	"""Preserve the transfer error while reporting a best-effort recovery."""
	if not progress.get("target_action_started"):
		raise RuntimeError(f"Transfer failed before changing the target: {error}") from error
	if progress.get("source_action_started"):
		raise RuntimeError(
			f"Transfer failed: {error}; target recovery was not attempted because "
			"the source command may have taken effect."
		) from error
	try:
		warnings = restoreTransferTarget(saved)
	except Exception as exc:
		warnings = [str(exc)]
	if warnings:
		log.error("WiiM transfer target recovery failed: %s", warnings)
		raise RuntimeError(
			f"Transfer failed: {error}; target recovery warnings: {'; '.join(warnings)}"
		) from error
	raise RuntimeError(f"Transfer failed: {error}; target recovery was attempted.") from error
