## @file		src/pyscript/scripts/wiim/wiim_unjoin_all.py
# @brief		Dynamically unjoin all WiiM players from their groups
# @details		Finds all WiiM media players and removes them from master groups.
#              Automatically filters out group_master entities.
#
# @code{.yaml}
# action: pyscript.wiim_unjoin_all
# @endcode

"""Dynamically unjoin all WiiM players from their groups."""

from homeassistant.helpers import entity_registry

from wiim_common import operationLock


## @brief		Unjoin all WiiM players while excluding overlapping operations.
# @return		Counts, discovered players, and individual player errors.
# @throws		RuntimeError when another WiiM operation holds the shared lock.
@service(supports_response="optional")
def wiim_unjoin_all():
	"""yaml
	{
		"name": "WiiM: Unjoin all players",
		"description": "Finds all WiiM media players and removes them from their master groups. Players become independent again."
	}
	"""
	if not operationLock.acquire(blocking=False):
		raise RuntimeError("A WiiM operation is already in progress.")

	try:
		# Get entity registry to filter WiiM entities
		registry = entity_registry.async_get(hass)

		# Find all media_player entities with WiiM integration
		wiim_players = []
		for entity_id, entry in registry.entities.items():
			if (entry.platform == "wiim" and
			    entry.domain == "media_player" and
			    "group_master" not in entity_id):  # Exclude group_master entities
				wiim_players.append(entity_id)

		log.info(f"Found {len(wiim_players)} WiiM players to unjoin: {wiim_players}")

		# Unjoin each player
		unjoin_count = 0
		errors = []
		for player in wiim_players:
			try:
				# Get current group role
				role = state.getattr(player).get("group_role") if state.getattr(player) else None

				# Only unjoin if player is part of a group (master or slave)
				if role in ("master", "slave"):
					log.info(f"Unjoining {player} (role: {role})")
					service.call("media_player", "unjoin", entity_id=player, blocking=True)
					unjoin_count += 1
				else:
					log.info(f"Skipping {player} (not in group, role: {role})")
			except Exception as e:
				log.error(f"Error unjoining {player}: {e}")
				errors.append({"player": player, "error": str(e)})

		result = {
			"total_players_found": len(wiim_players),
			"players_unjoined": unjoin_count,
			"players_list": wiim_players,
			"errors": errors
		}
		log.info(f"WiiM unjoin all completed: {result}")
		return result
	finally:
		operationLock.release()
