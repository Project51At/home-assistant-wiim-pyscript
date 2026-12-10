## @file		src/pyscript/scripts/wiim/wiim_doorbell.py
# @brief		Play a doorbell file to a temporary WiiM speaker group.
# @details		Saves playback queues, current media state, group membership,
# player state, and per-player volume before creating the temporary group.
# Restores the previous groups and playback after the requested repetitions.
# Device status uses HTTPS without certificate or hostname verification. UPnP queue operations
# use unencrypted HTTP on port 49152. Device identity and UPnP traffic are not protected from
# network attackers; use only on a trusted network. See README.md for the tested limitations.
#
# @code{.yaml}
# action: pyscript.wiim_doorbell
# data:
#   players:
#     - media_player.wiim_terrasse
#     - media_player.wiim_werkraum
#   media_file: media-source://media_source/local/doorbell.mp3
#   repeat_count: 2
# @endcode

"""Play a doorbell sound on a temporary WiiM multiroom group."""

import time

from homeassistant.helpers import entity_registry

from wiim_group import getGroupMaster, getGroupMembers, getGroupRole, waitForGroupMembers, waitForGroupSolo
from wiim_playback import (
	capturePlayerSnapshotResult, getWiiMQueueIndex, restorePlayerPlayback,
	runRestoreAction, validateRestorablePlayback, waitForStablePause,
)
from wiim_common import operationLock, validateWiiMEntity


doorbellLock = operationLock


## @brief				Build and install the doorbell queue in one WiiM request.
# @param ip				Local IP address of the temporary group master.
# @param mediaFile		HTTP(S) audio URL to enqueue.
# @param repeatCount	Number of identical copies in the queue.
# @return				Confirmed number of queued doorbell tracks.
@pyscript_executor
def prepareDoorbellQueue(ip: str, mediaFile: str, repeatCount: int) -> dict:
	"""Create a complete repeated-track queue before starting playback."""
	import asyncio
	import copy
	import xml.etree.ElementTree as elementTree

	from pywiim import Player, WiiMClient
	from pywiim.upnp.playqueue import build_track_playlist
	from pywiim.upnp import UpnpClient

	async def prepareQueue():
		upnp = await UpnpClient.create(ip, f"http://{ip}:49152/description.xml")
		client = WiiMClient(ip)
		try:
			player = Player(client, upnp_client=upnp)
			if not player.supports_queue_browse:
				raise RuntimeError(f"WiiM {ip} does not support queue creation and verification.")

			# Build metadata with pywiim, then put every copy into one QueueContext.
			queueContext = build_track_playlist(mediaFile)
			root = elementTree.fromstring(queueContext)
			listInfo = root.find("ListInfo")
			tracks = root.find("Tracks")
			firstTrack = tracks.find("Track1") if tracks is not None else None
			if listInfo is None or firstTrack is None:
				raise RuntimeError("pywiim did not create a valid doorbell QueueContext.")

			listInfo.find("TotalNumber").text = str(repeatCount)
			listInfo.find("TrackNumber").text = str(repeatCount)
			listInfo.find("LastPlayIndex").text = "1"
			for trackIndex in range(2, repeatCount + 1):
				track = copy.deepcopy(firstTrack)
				track.tag = f"Track{trackIndex}"
				track.find("Id").text = str(trackIndex)
				tracks.append(track)

			await upnp.async_call_action(
				"play_queue",
				"CreateQueue",
				{"QueueContext": elementTree.tostring(root, encoding="unicode", xml_declaration=True)},
			)
			queue = await player.get_queue()
			if len(queue) != repeatCount:
				raise RuntimeError(
					f"The WiiM queue contains {len(queue)} tracks; expected {repeatCount}."
				)
			return {"queue_count": len(queue)}
		finally:
			await client.close()
			await upnp.close()

	return asyncio.run(prepareQueue())


## @brief				Start playback of the prepared doorbell queue.
# @param ip				Local IP address of the temporary WiiM group master.
# @return				None after sending the queue playback command.
@pyscript_executor
def startDoorbellQueue(ip: str):
	"""Start the prepared WiiM queue after the temporary volume is applied."""
	import asyncio

	from pywiim import Player, WiiMClient
	from pywiim.upnp import UpnpClient

	async def startQueue():
		upnp = await UpnpClient.create(ip, f"http://{ip}:49152/description.xml")
		client = WiiMClient(ip)
		try:
			player = Player(client, upnp_client=upnp)
			await player.play_queue(0)
		finally:
			await client.close()
			await upnp.close()

	return asyncio.run(startQueue())


## @brief					Validate and normalize doorbell service inputs.
# @param players			Selected WiiM player entity IDs.
# @param mediaFile			Audio URL or Home Assistant media-source ID.
# @param repeatCount		Requested total playback count.
# @param playbackTimeout	Maximum playback wait in seconds.
# @param volumePercent		Temporary volume from 0 to 100 percent.
# @return					Normalized input values for the doorbell operation.
# @throws					ValueError when an input is invalid or outside its allowed range.
def validateDoorbellInputs(players, mediaFile, repeatCount, playbackTimeout, volumePercent) -> dict:
	"""Normalize service input and reject invalid ranges before touching players."""
	if isinstance(players, str):
		players = [players]
	players = list(dict.fromkeys(players or []))
	if len(players) < 2:
		raise ValueError("Pass at least two WiiM media player entities.")
	if not isinstance(mediaFile, str) or not mediaFile.strip():
		raise ValueError("media_file must be a non-empty URL or media-source ID.")
	try:
		normalizedRepeatCount = int(repeatCount)
		normalizedPlaybackTimeout = int(playbackTimeout)
		volumePercent = float(volumePercent)
	except (TypeError, ValueError, OverflowError) as exc:
		raise ValueError("repeat_count, playback_timeout, and volume_percent must be numeric.") from exc
	if not isinstance(repeatCount, (str, bytes)) and repeatCount != normalizedRepeatCount:
		raise ValueError("repeat_count must be a whole number.")
	if not isinstance(playbackTimeout, (str, bytes)) and playbackTimeout != normalizedPlaybackTimeout:
		raise ValueError("playback_timeout must be a whole number.")
	repeatCount = normalizedRepeatCount
	playbackTimeout = normalizedPlaybackTimeout
	if not 1 <= repeatCount <= 20:
		raise ValueError("repeat_count must be between 1 and 20.")
	if not 10 <= playbackTimeout <= 3600:
		raise ValueError("playback_timeout must be between 10 and 3600 seconds.")
	if not 0 <= volumePercent <= 100:
		raise ValueError("volume_percent must be between 0 and 100.")
	return {
		"players": players,
		"media_file": mediaFile.strip(),
		"repeat_count": repeatCount,
		"playback_timeout": playbackTimeout,
		"volume_percent": volumePercent,
	}


## @brief			Validate selected entities belong to the WiiM integration.
# @param players	Selected media player entity IDs.
# @param registry	Home Assistant entity registry.
# @return			None when every selected player is a registered WiiM entity.
def validateSelectedPlayers(players: list, registry):
	"""Reject invalid or non-WiiM entities before reading their state."""
	for entityId in players:
		validateWiiMEntity(entityId, registry)


## @brief			Validate members discovered in previous WiiM groups.
# @param entityIds	Previous group member entity IDs.
# @param registry	Home Assistant entity registry.
# @return			None when every member is a registered WiiM entity.
def validatePreviousGroupMembers(entityIds: list, registry):
	"""Reject stale group membership before changing any player state."""
	for entityId in entityIds:
		try:
			validateWiiMEntity(entityId, registry)
		except ValueError as exc:
			raise RuntimeError(f"Previous group member {entityId} is not an available WiiM entity: {exc}") from exc


## @brief				Set one WiiM player's temporary volume.
# @param entityId		WiiM media player entity ID.
# @param volumeLevel	HA volume level between 0.0 and 1.0.
# @return				Formatted error, or None on success.
def setPlayerVolume(entityId: str, volumeLevel: float):
	"""Set one player's volume and return any service error to the caller."""
	try:
		service.call(
			"media_player",
			"volume_set",
			entity_id=entityId,
			volume_level=volumeLevel,
			blocking=True,
		)
		return None
	except Exception as exc:
		return f"Could not set volume on {entityId}: {exc}"


## @brief				Set temporary volume on multiple WiiM players concurrently.
# @param players		WiiM media player entity IDs.
# @param volumePercent	Temporary volume from 0 to 100 percent.
# @return				None when all volume actions succeed.
# @throws				RuntimeError when any volume action fails.
def setPlayersVolume(players: list, volumePercent: float):
	"""Run independent player volume actions concurrently and collect errors."""
	volumeLevel = volumePercent / 100.0
	tasks = [task.create(setPlayerVolume, entityId, volumeLevel) for entityId in players]
	done, _ = task.wait(tasks)
	errors = []
	for taskResult in done:
		result = taskResult.result()
		if result:
			errors.append(result)
	if errors:
		raise RuntimeError("; ".join(errors))


## @brief			Collect all previous groups that contain selected players.
# @param players	Selected WiiM media player entity IDs.
# @return			Mapping of previous master IDs to complete member lists.
def collectPreviousGroups(players: list) -> dict:
	"""Build unique group snapshots and reject incomplete group metadata."""
	groups = {}
	for entityId in players:
		role = getGroupRole(entityId)
		if role not in ("master", "slave"):
			continue
		master = getGroupMaster(entityId)
		if not master:
			raise RuntimeError(f"Could not identify the group master for {entityId}.")
		members = getGroupMembers(master) or getGroupMembers(entityId)
		members = sorted(set(members + [master]))
		if len(members) < 2:
			raise RuntimeError(f"Could not read the complete previous group for {entityId}.")
		groups[master] = members
	return groups


## @brief				Wait until the final queued doorbell copy has finished.
# @param masterEntity	Master entity of the temporary WiiM group.
# @param masterIp		Local IP address of the temporary group master.
# @param expectedCount	Expected number of queue entries.
# @param timeout		Maximum playback time in seconds.
# @return				None when playback finishes.
def waitForPlaybackEnd(masterEntity: str, masterIp: str, expectedCount: int, timeout: int):
	"""Wait for the final native queue entry to finish, ignoring HA queue overlays."""
	deadline = time.monotonic() + timeout
	started = False
	finalTrackStarted = False
	queueIndexBase = None
	while time.monotonic() < deadline:
		currentState = state.get(masterEntity)
		try:
			queueIndex = getWiiMQueueIndex(masterIp)
		except Exception as exc:
			log.warning("Could not read the WiiM doorbell queue index: %s", exc)
			queueIndex = None

		if currentState == "playing":
			started = True
			if queueIndexBase is None and queueIndex in (0, 1):
				queueIndexBase = queueIndex
			expectedFinalQueueIndex = expectedCount - 1 + (queueIndexBase if queueIndexBase is not None else 1)
			if queueIndex is not None and queueIndex >= expectedFinalQueueIndex:
				finalTrackStarted = True

		# Ignore idle transitions between tracks; finish only after the last slot.
		if finalTrackStarted and currentState != "playing":
			task.sleep(1)
			try:
				reportedQueueIndex = getWiiMQueueIndex(masterIp)
			except Exception as exc:
				log.warning("Could not verify the final WiiM queue index: %s", exc)
				reportedQueueIndex = None
			expectedFinalQueueIndex = expectedCount - 1 + (queueIndexBase if queueIndexBase is not None else 1)
			if (
				state.get(masterEntity) != "playing"
				and reportedQueueIndex is not None
				and reportedQueueIndex >= expectedFinalQueueIndex
			):
				return
		task.sleep(0.5)
	if not started:
		raise TimeoutError(f"Doorbell playback did not start on {masterEntity}.")
	raise TimeoutError(
		f"Doorbell queue did not finish all {expectedCount} tracks within {timeout} seconds."
	)


## @brief				Disconnect players currently in any affected group.
# @param entityIds		WiiM players whose groups need to be separated.
# @param errors			List that receives group restoration errors.
# @return				The error list after attempting to make all players solo.
def separatePlayers(entityIds: list, errors: list):
	"""Unjoin grouped players and wait for the group links to clear."""
	for entityId in entityIds:
		role = getGroupRole(entityId)
		if role in ("master", "slave"):
			runRestoreAction(
				errors,
				f"Could not unjoin {entityId}",
				"media_player",
				"unjoin",
				entity_id=entityId,
			)
	for entityId in entityIds:
		try:
			waitForGroupSolo(entityId, 30)
		except Exception as exc:
			errors.append(f"Timed out separating {entityId}: {exc}")
	return errors


## @brief			Restore saved WiiM group memberships.
# @param groups		Previous master IDs mapped to complete member lists.
# @param errors		List that receives restoration errors.
# @return			Set of players restored as group slaves.
def restoreGroupMemberships(groups: dict, errors: list) -> set:
	"""Recreate each previous group and wait for its membership to settle."""
	groupSlaves = {member for master, members in groups.items() for member in members if member != master}
	for master, members in groups.items():
		slaves = [member for member in members if member != master]
		if not runRestoreAction(
			errors,
			f"Could not restore the previous group on {master}",
			"media_player",
			"join",
			entity_id=master,
			group_members=slaves,
		):
			continue
		try:
			waitForGroupMembers(master, members, 45)
		except Exception as exc:
			errors.append(f"Timed out restoring the previous group on {master}: {exc}")
	return groupSlaves


## @brief			Restore previous group memberships and player states.
# @param snapshots	Mapping of affected WiiM player IDs to their snapshots.
# @param groups		Previous master IDs mapped to their complete member lists.
# @return			List of errors encountered during restoration.
def restorePreviousState(snapshots: dict, groups: dict) -> list:
	"""Restore groups first, then playback state and each player's own volume."""
	errors = []
	entityIds = list(snapshots)

	# Rebuild the original groups only after removing the temporary group.
	separatePlayers(entityIds, errors)
	groupSlaves = restoreGroupMemberships(groups, errors)

	# A group shares playback, so restore the master rather than each slave.
	for entityId, snapshot in snapshots.items():
		if snapshot.get("group_role") != "slave" and entityId not in groupSlaves:
			try:
				restorePlayerPlayback(snapshot, errors)
			except Exception as exc:
				errors.append(f"Could not restore playback on {entityId}: {exc}")

	# Volume is per player, so restore it after group and playback changes finish.
	for entityId, snapshot in snapshots.items():
		volume = snapshot.get("volume_level")
		if volume is not None:
			runRestoreAction(
				errors,
				f"Could not restore volume on {entityId}",
				"media_player",
				"volume_set",
				entity_id=entityId,
				volume_level=volume,
			)
	for entityId, snapshot in snapshots.items():
		if (
			snapshot.get("state") == "paused"
			and snapshot.get("group_role") != "slave"
			and entityId not in groupSlaves
		):
			try:
				waitForStablePause(entityId)
			except TimeoutError as exc:
				error = str(exc)
				errors.append(error)
				log.error("WiiM doorbell restore failed: %s", error)
	return errors


## @brief					Create a temporary group and play the requested doorbell sound.
# @details					Prepares the queue before setting volume and starting playback.
# Logs elapsed time at each playback stage to identify delays.
# @param players			Selected WiiM players; the first becomes the group master.
# @param affectedPlayers	All selected players and members of their prior groups.
# @param mediaFile			Audio URL or Home Assistant media-source ID.
# @param repeatCount		Total number of times to play the file.
# @param playbackTimeout	Maximum playback wait in seconds.
# @param volumePercent		Temporary volume from 0 to 100 percent.
# @return					None after playback completes successfully.
def playTemporaryDoorbell(
	players: list,
	affectedPlayers: list,
	mediaFile: str,
	repeatCount: int,
	playbackTimeout: int,
	volumePercent: float,
):
	"""Group the selected players, apply the temporary volume, and play the sound."""
	operationStarted = time.monotonic()
	# Detach old groups before creating the temporary doorbell group.
	separationErrors = separatePlayers(affectedPlayers, [])
	if separationErrors:
		raise RuntimeError("Could not safely separate the selected players from their previous groups.")
	log.info("WiiM doorbell timing: previous groups separated in %.2fs", time.monotonic() - operationStarted)

	master = players[0]
	for attempt in range(2):
		service.call(
			"media_player",
			"join",
			entity_id=master,
			group_members=players[1:],
			blocking=True,
		)
		try:
			joinTimeout = 2 if attempt == 0 else 5
			waitForGroupMembers(master, players, joinTimeout, exact=True)
			break
		except TimeoutError:
			if attempt == 1:
				raise
			log.warning("WiiM doorbell group was not confirmed after the first parallel join; retrying.")
	groupReadyAt = time.monotonic()
	log.info("WiiM doorbell timing: group confirmed in %.2fs", groupReadyAt - operationStarted)

	masterAttributes = state.getattr(master) or {}
	ip = masterAttributes.get("ip_address")
	if not ip:
		raise RuntimeError(f"Could not determine the WiiM IP address for {master}.")

	# Build the queue before changing volume so current music keeps its old level.
	queueResult = prepareDoorbellQueue(ip, mediaFile, repeatCount)
	if queueResult.get("queue_count") != repeatCount:
		raise RuntimeError("The temporary doorbell queue did not contain the requested number of tracks.")
	queueReadyAt = time.monotonic()
	log.info("WiiM doorbell timing: queue prepared in %.2fs", queueReadyAt - groupReadyAt)

	# Set each independent player volume concurrently before starting the gong.
	setPlayersVolume(players, volumePercent)
	volumeReadyAt = time.monotonic()
	log.info("WiiM doorbell timing: volume set in %.2fs", volumeReadyAt - queueReadyAt)
	startDoorbellQueue(ip)
	playbackStartedAt = time.monotonic()
	log.info("WiiM doorbell timing: playback command sent in %.2fs", playbackStartedAt - volumeReadyAt)
	waitForPlaybackEnd(master, ip, repeatCount, playbackTimeout)
	log.info("WiiM doorbell timing: playback completed after %.2fs", time.monotonic() - playbackStartedAt)


## @brief					Play a doorbell file through a temporary WiiM group.
# @param players			WiiM player entity IDs; the first becomes temporary master.
# @param media_file			HTTP(S) URL or Home Assistant media-source ID for the audio file.
# @param repeat_count		Total number of times the file should play.
# @param playback_timeout	Maximum time to wait for all repetitions to finish.
# @param volume_percent		Temporary playback volume for selected players, from 0 to 100 percent.
# @return					Operation result, attempted restorations, and any warnings.
@service(supports_response="optional")
def wiim_doorbell(
	players: list,
	media_file: str,
	repeat_count: int = 1,
	playback_timeout: int = 300,
	volume_percent: float = 25,
):
	"""yaml
	{
		"name": "WiiM doorbell",
		"description": "Groups WiiM players, plays audio at the selected volume, then restores prior playback and volume.",
		"fields": {
			"players": {
				"name": "WiiM players",
				"description": "Players to group. The first player is the temporary group master.",
				"required": "true",
				"selector": {
					"entity": {
						"filter": [{"domain": "media_player", "integration": "wiim"}],
						"multiple": "true"
					}
				}
			},
			"media_file": {
				"name": "Audio file",
				"description": "HTTP(S) URL or Home Assistant media-source ID reachable by the WiiM players.",
				"required": "true",
				"selector": {"text": {}}
			},
			"repeat_count": {
				"name": "Play count",
				"description": "Total number of times to play the file.",
				"default": "1",
				"selector": {"number": {"min": "1", "max": "20", "mode": "box"}}
			},
			"playback_timeout": {
				"name": "Playback timeout",
				"description": "Maximum seconds to wait for playback to finish.",
				"default": "300",
				"selector": {"number": {"min": "10", "max": "3600", "mode": "box"}}
			},
			"volume_percent": {
				"name": "Playback volume",
				"description": "Temporary volume applied to every selected player. Values range from 0 to 100 percent.",
				"default": "25",
				"selector": {"number": {"min": "0", "max": "100", "step": "1", "mode": "slider"}}
			}
		}
	}
	"""
	# Normalize inputs before acquiring the lock or changing player state.
	inputs = validateDoorbellInputs(players, media_file, repeat_count, playback_timeout, volume_percent)
	players = inputs["players"]
	mediaFile = inputs["media_file"]
	repeatCount = inputs["repeat_count"]
	playbackTimeout = inputs["playback_timeout"]
	volumePercent = inputs["volume_percent"]
	if not doorbellLock.acquire(blocking=False):
		raise RuntimeError("A WiiM doorbell operation is already in progress.")

	try:
		registry = entity_registry.async_get(hass)
		validateSelectedPlayers(players, registry)
		previousGroups = collectPreviousGroups(players)
		affectedPlayers = sorted(set(players + [member for members in previousGroups.values() for member in members]))
		validatePreviousGroupMembers(affectedPlayers, registry)

		# Capture independent players and queue states concurrently before changing playback.
		snapshotTasks = {
			entityId: task.create(
				capturePlayerSnapshotResult,
				entityId,
				getGroupRole(entityId),
			)
			for entityId in affectedPlayers
		}
		task.wait(list(snapshotTasks.values()))
		snapshotResults = {
			entityId: snapshotTask.result()
			for entityId, snapshotTask in snapshotTasks.items()
		}
		snapshotErrors = [result["error"] for result in snapshotResults.values() if result["error"]]
		if snapshotErrors:
			raise RuntimeError("; ".join(snapshotErrors))
		snapshots = {
			entityId: result["snapshot"]
			for entityId, result in snapshotResults.items()
		}
		validateRestorablePlayback(snapshots)
		warnings = []
		for snapshot in snapshots.values():
			if snapshot.get("queue_error"):
				warnings.append(f"Queue snapshot failed for {snapshot['entity_id']}: {snapshot['queue_error']}")
			elif (
				snapshot.get("state") == "playing"
				and not snapshot.get("native_queue")
				and not snapshot.get("queue")
				and not snapshot.get("media_content_id")
			):
				warnings.append(f"No restorable queue or current media was available for {snapshot['entity_id']}.")

		operationError = None
		restoreErrors = []
		# Restore the snapshots even if grouping, volume setup, or playback fails.
		try:
			playTemporaryDoorbell(players, affectedPlayers, mediaFile, repeatCount, playbackTimeout, volumePercent)
		except Exception as exc:
			operationError = exc
		finally:
			restoreStartedAt = time.monotonic()
			restoreErrors = restorePreviousState(snapshots, previousGroups)
			log.info(
				"WiiM doorbell timing: previous state restored in %.2fs",
				time.monotonic() - restoreStartedAt,
			)

		if operationError is not None:
			if restoreErrors:
				log.error("WiiM doorbell restoration had errors: %s", restoreErrors)
			raise RuntimeError(f"WiiM doorbell operation failed: {operationError}") from operationError
		warnings.extend(restoreErrors)
		result = {
			"players": players,
			"repeat_count": repeatCount,
			"volume_percent": volumePercent,
			"groups_restore_attempted": list(previousGroups),
			"player_states_restore_attempted": len(snapshots),
			"warnings": warnings,
		}
		log.info("WiiM doorbell completed: %s", result)
		return result
	finally:
		doorbellLock.release()
