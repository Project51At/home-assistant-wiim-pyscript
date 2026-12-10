## @file			src/pyscript/modules/wiim_group.py
# @brief			Shared WiiM group-state and synchronization helpers.
# @details			Used by WiiM Pyscript services that create or rebuild groups.

"""Shared helpers for reading and waiting on WiiM group state."""

import time


## @brief			Read a WiiM player's current group role.
# @param entityId	WiiM media player entity ID.
# @return			Group role, or None when the entity has no attributes.
def getGroupRole(entityId: str):
	"""Return a player's current group role."""
	attributes = state.getattr(entityId)
	return attributes.get("group_role") if attributes else None


## @brief			Read a WiiM player's current group members.
# @param entityId	WiiM media player entity ID.
# @return			Group member entity IDs, or an empty list.
def getGroupMembers(entityId: str) -> list:
	"""Return a player's current group members."""
	attributes = state.getattr(entityId) or {}
	members = attributes.get("group_members") or []
	return list(members) if isinstance(members, (list, tuple, set)) else []


## @brief			Find the current master of a WiiM group.
# @param entityId	Entity ID of any player in the group.
# @return			Master entity ID, or None when it cannot be determined.
def getGroupMaster(entityId: str):
	"""Find the master entity for a player or its current group."""
	if getGroupRole(entityId) == "master":
		return entityId
	for member in getGroupMembers(entityId):
		if getGroupRole(member) == "master":
			return member
	return None


## @brief			Wait until a WiiM player is no longer a group slave.
# @param entityId	WiiM media player entity ID.
# @param timeout	Maximum wait time in seconds.
# @return			None when the player's role changes.
def waitForGroupRoleChange(entityId: str, timeout: int):
	"""Wait until a player is no longer a group slave."""
	deadline = time.monotonic() + timeout
	while getGroupRole(entityId) == "slave":
		remaining = deadline - time.monotonic()
		if remaining <= 0:
			raise TimeoutError(f"Timed out waiting for {entityId} to leave its old group.")
		result = task.wait_until(state_trigger=f"{entityId}.group_role", timeout=remaining)
		if result.get("trigger_type") == "timeout":
			raise TimeoutError(f"Timed out waiting for {entityId} to leave its old group.")


## @brief					Wait until WiiM players report the expected group membership.
# @param masterEntity		Entity ID of the expected group master.
# @param expectedMembers	Expected member entity IDs, including the master.
# @param timeout			Maximum wait time in seconds.
# @param excludedMembers	Entity IDs that must not remain in the group.
# @param exact				Require exact membership instead of allowing extra members.
# @return					None when the membership condition is met.
def waitForGroupMembers(
	masterEntity: str,
	expectedMembers: list,
	timeout: int,
	excludedMembers: list = None,
	exact: bool = False,
):
	"""Wait for expected roles and a matching report from any group member."""
	deadline = time.monotonic() + timeout
	expected = set(expectedMembers)
	excluded = set(excludedMembers or [])
	stateTriggers = []
	for entityId in expected:
		stateTriggers.extend(
			[
				f"{entityId}.group_members",
				f"{entityId}.group_role",
			]
		)
	while True:
		memberReports = []
		rolesMatch = getGroupRole(masterEntity) == "master"
		for entityId in expected:
			role = getGroupRole(entityId)
			if entityId != masterEntity and role != "slave":
				rolesMatch = False
			members = set(getGroupMembers(entityId))
			if not members and role == "solo":
				members = {entityId}
			if members:
				memberReports.append(members)
		membershipMatches = False
		membersAreAllowed = True
		for members in memberReports:
			if (exact and members == expected) or (not exact and expected.issubset(members)):
				membershipMatches = True
			if not members.isdisjoint(excluded):
				membersAreAllowed = False
		if rolesMatch and membershipMatches and membersAreAllowed:
			return
		remaining = deadline - time.monotonic()
		if remaining <= 0:
			raise TimeoutError(f"Timed out waiting for the group on {masterEntity} to update.")
		result = task.wait_until(
			state_trigger=stateTriggers,
			timeout=remaining,
		)
		if result.get("trigger_type") == "timeout":
			raise TimeoutError(f"Timed out waiting for the group on {masterEntity} to update.")


## @brief			Wait until a WiiM player is no longer in a multiroom group.
# @param entityId	WiiM media player entity ID.
# @param timeout	Maximum wait time in seconds.
# @return			None when the player is solo.
def waitForGroupSolo(entityId: str, timeout: int):
	"""Wait for an explicit solo role without contradictory group members."""
	deadline = time.monotonic() + timeout
	while True:
		attributes = state.getattr(entityId) or {}
		members = attributes.get("group_members")
		if (
			attributes.get("group_role") == "solo"
			and (
				members is None
				or (
					isinstance(members, (list, tuple, set))
					and all(member == entityId for member in members)
				)
			)
		):
			return
		remaining = deadline - time.monotonic()
		if remaining <= 0:
			raise TimeoutError(f"Timed out waiting for {entityId} to leave its group.")
		task.sleep(min(1, remaining))
