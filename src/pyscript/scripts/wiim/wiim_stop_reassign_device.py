## @file		src/pyscript/scripts/wiim/wiim_stop_reassign_device.py
# @brief		Remove a WiiM player from its group and turn it off.
# @details		When the selected player is group master, promote an existing
# WiiM slave, transfer active playback through pyscript.wiim_transfer, and
# rebuild the remaining group without the old master.
#
# @code{.yaml}
# action: pyscript.wiim_stop_reassign_device
# data:
#   master_node: media_player.wiim_terrasse
# @endcode

"""Stop a WiiM player and keep the rest of its group playing."""

from homeassistant.helpers import entity_registry
from wiim_group import getGroupMembers, getGroupRole, waitForGroupMembers, waitForGroupRoleChange
from wiim_common import operationLock, validateWiiMEntity


stopReassignLock = operationLock


## @brief			Validate a Home Assistant entity as a WiiM player.
# @param entityId	Media player entity ID to validate.
# @param registry	Home Assistant entity registry.
# @return			Validated local IPv4 address.
def validateWiiMPlayer(entityId: str, registry):
	"""Ensure the entity exists and belongs to the WiiM integration."""
	return validateWiiMEntity(entityId, registry)


## @brief				Find former group slaves that can become the new master.
# @param groupMembers	Member IDs reported by the old master.
# @param oldMaster		Entity ID of the current master being removed.
# @param registry		Home Assistant entity registry.
# @return				Tuple containing all former slaves and WiiM-ready candidates.
def findFormerSlaves(groupMembers: list, oldMaster: str, registry) -> tuple:
	"""Separate former slaves from registered WiiM players with IP addresses."""
	if not isinstance(groupMembers, (list, tuple, set)):
		groupMembers = []
	oldSlaves = [
		member
		for member in groupMembers
		if member != oldMaster and getGroupRole(member) == "slave"
	]
	wiimSlaves = []
	for member in oldSlaves:
		entry = registry.async_get(member)
		attributes = state.getattr(member) or {}
		if entry is not None and entry.platform == "wiim" and attributes.get("ip_address"):
			wiimSlaves.append(member)
	return oldSlaves, wiimSlaves


## @brief			Transfer current playback to the promoted WiiM player.
# @param oldMaster	Current group master entity ID.
# @param newMaster	Former slave that will become the new master.
# @return			Transfer response when playback is active, otherwise None.
def transferActivePlayback(oldMaster: str, newMaster: str):
	"""Keep the old master playing until the new master confirms playback."""
	if state.get(oldMaster) != "playing":
		return None
	result = service.call(
		"pyscript",
		"wiim_transfer",
		source=oldMaster,
		target=newMaster,
		sourceAction="keep",
		targetAction="play",
		blocking=True,
		return_response=True,
		_operation_lock_held=True,
	)
	if not isinstance(result, dict):
		raise RuntimeError("The WiiM transfer service did not return a result.")
	log.info("WiiM playback transferred before group rebuild: %s", result)
	return result


## @brief			Promote a former slave and rebuild the remaining group.
# @param oldMaster	Current group master to remove.
# @param newMaster	Former slave that becomes the new master.
# @param newSlaves	Remaining former slaves to join under the new master.
# @return			None after the group is rebuilt and the old master is off.
def promoteAndRebuildGroup(oldMaster: str, newMaster: str, newSlaves: list):
	"""Promote a former slave, restore the remaining members, then stop the old master."""
	if getGroupRole(newMaster) == "slave":
		service.call("media_player", "unjoin", entity_id=newMaster, blocking=True)
	waitForGroupRoleChange(newMaster, 30)

	if newSlaves:
		service.call(
			"media_player",
			"join",
			entity_id=newMaster,
			group_members=newSlaves,
			blocking=True,
		)
		waitForGroupMembers(
			newMaster,
			[newMaster] + newSlaves,
			45,
			excludedMembers=[oldMaster],
		)

	service.call("media_player", "unjoin", entity_id=oldMaster, blocking=True)
	service.call("media_player", "turn_off", entity_id=oldMaster, blocking=True)


## @brief			Unjoin and turn off a player without promoting a new master.
# @param entityId	WiiM media player entity ID to stop.
# @param groupRole	Player's current group role.
# @return			None after the player has been turned off.
def unjoinAndTurnOffPlayer(entityId: str, groupRole: str):
	"""Unjoin grouped players before turning them off."""
	if groupRole in ("master", "slave"):
		service.call("media_player", "unjoin", entity_id=entityId, blocking=True)
	service.call("media_player", "turn_off", entity_id=entityId, blocking=True)


## @brief				Remove a WiiM player from its group and turn it off.
# @param master_node	WiiM media player entity to remove and turn off.
# @return				Operation details as the optional service response.
@service(supports_response="optional")
def wiim_stop_reassign_device(master_node: str):
	"""yaml
	{
		"name": "WiiM: Turn player off and continue group without it",
		"description": "Removes a WiiM player from its group and turns it off. If it is the group master, a former WiiM slave becomes the new master and active playback is transferred before the remaining group is rebuilt.",
		"fields": {
			"master_node": {
				"name": "WiiM player",
				"description": "Player to remove from its group and turn off.",
				"required": true,
				"selector": {"entity": {"filter": [{"domain": "media_player", "integration": "wiim"}]}}
			}
		}
	}
	"""
	if not master_node or not master_node.startswith("media_player."):
		raise ValueError("master_node must be a media_player entity_id.")
	if not stopReassignLock.acquire(blocking=False):
		raise RuntimeError("A WiiM group stop/reassign operation is already in progress.")

	try:
		registry = entity_registry.async_get(hass)
		validateWiiMPlayer(master_node, registry)
		attributes = state.getattr(master_node)
		if attributes is None:
			raise ValueError(f"WiiM player {master_node} was not found in Home Assistant.")

		groupRole = attributes.get("group_role")
		oldSlaves, wiimSlaves = findFormerSlaves(
			attributes.get("group_members") or [],
			master_node,
			registry,
		)
		newMaster = wiimSlaves[0] if wiimSlaves else (oldSlaves[0] if oldSlaves else "")
		newSlaves = [member for member in oldSlaves if member != newMaster]

		if groupRole == "master" and oldSlaves:
			if not wiimSlaves:
				raise RuntimeError("No former slave is registered as a WiiM player with an IP address.")

			# Transfer playback before changing the group master.
			transferActivePlayback(master_node, newMaster)
			promoteAndRebuildGroup(master_node, newMaster, newSlaves)
		else:
			unjoinAndTurnOffPlayer(master_node, groupRole)

		result = {
			"player": master_node,
			"previous_role": groupRole,
			"new_master": newMaster or None,
			"group_rebuilt": groupRole == "master" and bool(oldSlaves),
			"player_turned_off": True,
		}
		log.info("WiiM stop/reassign completed: %s", result)
		return result
	finally:
		stopReassignLock.release()
