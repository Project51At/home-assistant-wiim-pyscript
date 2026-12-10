## @file			test/integration/tools/list_wiim_players.py
# @brief			List the WiiM players of the configured Home Assistant as JSON.
# @details			Used by the /run-integration-test skill so players can be picked from a list.
# HA_URL and HA_TOKEN come from the environment or from ~/.wiim-pyscript
# (override the path with WIIM_ENV_FILE). The token is never printed.
#
# @code{.sh}
# py -3 test/integration/tools/list_wiim_players.py [--attributes]
# @endcode

"""List the WiiM players of the configured Home Assistant as JSON."""

import json
import os
import re
import sys
import urllib.request
from pathlib import Path

settingKeys = ("HA_URL", "HA_TOKEN")


## @brief			Read HA_URL and HA_TOKEN from the environment, then from the settings file.
# @return			Dictionary with the keys HA_URL and HA_TOKEN; missing values are empty strings.
def loadConfig() -> dict:
	"""Read HA_URL and HA_TOKEN; environment variables take precedence over the file."""
	config = {key: os.environ.get(key, "") for key in settingKeys}
	path = Path(os.environ.get("WIIM_ENV_FILE", Path.home() / ".wiim-pyscript"))
	if path.is_file():
		for line in path.read_text(encoding="utf-8").splitlines():
			match = re.match(r"\s*(?:export\s+)?(\w+)=(.*)$", line)
			if match and match.group(1) in settingKeys and not config[match.group(1)]:
				value = match.group(2).strip()
				if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
					value = value[1:-1]
				# The runner script writes values with printf %q, which escapes with backslashes.
				config[match.group(1)] = value.replace("\\", "")
	return config


## @brief			Print the available WiiM players as a JSON list sorted by entity ID.
# @details			Group master entities and unavailable players are left out.
# With --attributes every entry also contains the full state attributes.
def main():
	"""Print the available WiiM players as JSON."""
	config = loadConfig()
	if not (config["HA_URL"] and config["HA_TOKEN"]):
		sys.exit("HA_URL and HA_TOKEN are required (run scripts/run_integration_tests.sh --configure)")
	request = urllib.request.Request(
		f"{config['HA_URL'].rstrip('/')}/api/states",
		headers={"Authorization": f"Bearer {config['HA_TOKEN']}"},
	)
	with urllib.request.urlopen(request, timeout=30) as response:
		states = json.load(response)
	players = []
	for state in states:
		entityId = state["entity_id"]
		attributes = state["attributes"]
		if (
			entityId.startswith("media_player.")
			and "group_master" not in entityId
			and attributes.get("ip_address")
			and state["state"] != "unavailable"
		):
			player = {
				"entity_id": entityId,
				"name": attributes.get("friendly_name", entityId),
				"state": state["state"],
				"media_title": attributes.get("media_title"),
				"volume_level": attributes.get("volume_level"),
			}
			if "--attributes" in sys.argv:
				player["attributes"] = attributes
			players.append(player)
	print(json.dumps(sorted(players, key=lambda player: player["entity_id"]), ensure_ascii=False, indent=2))


if __name__ == "__main__":
	main()
