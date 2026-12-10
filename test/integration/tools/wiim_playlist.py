## @file			test/integration/tools/wiim_playlist.py
# @brief			Save and restore the Amazon Music queue of a WiiM player for the integration tests.
# @details			save reads the current queue of the player (UPnP BrowseQueue) and stores it in
# a path configured by WIIM_TEST_AMAZON_PLAYLIST_FILE, defaulting to
# test/integration/local/<profile>/playlist.xml. WIIM_TEST_GENERAL_PLAYLIST_FILE selects
# the separate non-Amazon queue. The local profile folder is git-ignored. restore creates that
# queue on a player and starts it, so a later test run can set up the source player itself.
# The file can contain account related stream URLs; it is written with owner-only permissions
# and never printed.
#
# @code{.sh}
# py -3 test/integration/tools/wiim_playlist.py save <media_player entity_id>
# py -3 test/integration/tools/wiim_playlist.py restore <media_player entity_id> [track number]
# @endcode

"""Save and restore the Amazon Music queue of a WiiM player."""

import html
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as elementTree
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
from list_wiim_players import loadConfig # noqa: E402
from wiim_test_config import localDir, playlistPath, readConfig # noqa: E402

queueService = "urn:schemas-wiimu-com:service:PlayQueue:1"


## @brief			Resolve a playlist setting from the environment or the selected profile.
# @param key		Environment and profile setting name.
# @param legacyKey	Optional previous name for the same setting.
# @return			Configured path, or None when no path is configured.
def configuredPlaylistFile(key: str, legacyKey: Optional[str] = None) -> Optional[Path]:
	keys = (key, legacyKey) if legacyKey else (key,)
	for name in keys:
		value = os.environ.get(name)
		if value:
			return Path(value)
	profile = os.environ.get("WIIM_TEST_PROFILE")
	if profile:
		playlistPath(profile)
		config = readConfig(Path(os.environ.get("WIIM_TEST_CONFIG_FILE", localDir / "test.config")))
		if config.has_section(profile):
			for name in keys:
				value = config[profile].get(name)
				if value:
					return Path(value)
	return None


## @brief			Location of the saved Amazon playlist file.
# @return			Configured path or the selected profile's default.
# @throws			ValueError if no profile or an invalid profile is selected.
def playlistFile() -> Path:
	"""Return the path of the saved playlist file."""
	path = configuredPlaylistFile("WIIM_TEST_AMAZON_PLAYLIST_FILE", "WIIM_TEST_PLAYLIST_FILE")
	if path is not None:
		return path
	profile = os.environ.get("WIIM_TEST_PROFILE")
	if not profile:
		raise ValueError("Set WIIM_TEST_PROFILE or WIIM_TEST_AMAZON_PLAYLIST_FILE to select a playlist")
	return playlistPath(profile)


## @brief			Location of the saved non-Amazon playlist file.
# @return			Configured path or the default alongside the Amazon playlist.
def generalPlaylistFile() -> Path:
	path = configuredPlaylistFile("WIIM_TEST_GENERAL_PLAYLIST_FILE")
	return path if path is not None else playlistFile().with_name("general_playlist.xml")


## @brief			Read the IP address of a WiiM player from its Home Assistant state.
# @param entityId	Entity ID of the media_player.
# @return			Local IPv4 address of the player.
# @throws			RuntimeError when the entity has no ip_address attribute.
def playerIp(entityId: str) -> str:
	"""Return the IP address of a WiiM player."""
	config = loadConfig()
	request = urllib.request.Request(
		f"{config['HA_URL'].rstrip('/')}/api/states/{entityId}",
		headers={"Authorization": f"Bearer {config['HA_TOKEN']}"},
	)
	with urllib.request.urlopen(request, timeout=30) as response:
		ip = json.load(response)["attributes"].get("ip_address")
	if not ip:
		raise RuntimeError(f"{entityId} is not a WiiM player with an ip_address")
	return ip


## @brief			Execute a UPnP PlayQueue SOAP action.
# @param ip			Local IPv4 address of the player.
# @param action		SOAP action name.
# @param arguments	Mapping of action input names to values.
# @return			Parsed SOAP response root element.
# @throws			RuntimeError when the device answers with an HTTP error.
def soap(ip: str, action: str, arguments: dict):
	"""Execute a SOAP action on the PlayQueue service."""
	args = "".join(f"<{key}>{html.escape(str(value))}</{key}>" for key, value in arguments.items())
	body = (
		'<?xml version="1.0" encoding="utf-8"?>'
		'<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/">'
		f'<s:Body><u:{action} xmlns:u="{queueService}">{args}</u:{action}></s:Body></s:Envelope>'
	).encode()
	request = urllib.request.Request(
		f"http://{ip}:49152/upnp/control/PlayQueue1",
		data=body,
		headers={"Content-Type": 'text/xml; charset="utf-8"', "SOAPACTION": f'"{queueService}#{action}"'},
		method="POST",
	)
	try:
		with urllib.request.urlopen(request, timeout=15) as response:
			return elementTree.fromstring(response.read())
	except urllib.error.HTTPError as exc:
		raise RuntimeError(f"{action} failed: HTTP {exc.code}") from exc


## @brief			Read the playback status of a player over its local HTTP API.
# @param ip			Local IPv4 address of the player.
# @return			Status string such as play, pause or stop.
def playerStatus(ip: str) -> str:
	"""Return the playback status reported by getPlayerStatusEx."""
	url = f"https://{ip}/httpapi.asp?command=getPlayerStatusEx"
	with urllib.request.urlopen(url, context=ssl._create_unverified_context(), timeout=10) as response:
		return json.loads(response.read().decode()).get("status")


## @brief				Store the current queue of a player in the playlist file.
# @param entityId		Entity ID of the playing media_player.
# @param path			Optional destination instead of the Amazon playlist path.
# @param requireGeneral	Require a complete non-Amazon queue with at least two tracks.
# @return				Tuple of playlist name and track count.
# @throws				RuntimeError when the player has no playable queue.
def save(entityId: str, path: Optional[Path] = None, requireGeneral: bool = False) -> tuple:
	"""Store the current queue of the player and return its name and track count."""
	ip = playerIp(entityId)
	context = soap(ip, "BrowseQueue", {"QueueName": "CurrentQueue"}).findtext(".//{*}QueueContext")
	root = elementTree.fromstring(context or "<x/>")
	name = root.findtext("ListName")
	tracks = root.find("Tracks")
	if not name or tracks is None or not len(tracks):
		raise RuntimeError(f"{entityId} has no playable queue; start the playlist on it first")
	if requireGeneral and (
		len(tracks) < 2 or root.findtext("./ListInfo/SearchUrl")
		or any(not track.findtext("URL") or not track.findtext("Metadata") for track in tracks)
	):
		raise RuntimeError("The general test queue must have at least two complete non-Amazon tracks")
	destination = playlistFile() if path is None else path
	oldUmask = os.umask(0o077)
	try:
		destination.parent.mkdir(parents=True, exist_ok=True)
		destination.write_text(context, encoding="utf-8")
	finally:
		os.umask(oldUmask)
	return name, len(tracks)


## @brief			Number of tracks in the saved playlist.
# @param path		Optional playlist path.
# @return			Track count.
def trackCount(path: Optional[Path] = None) -> int:
	"""Return the number of tracks in the saved playlist."""
	return len(elementTree.fromstring((playlistFile() if path is None else path).read_text(encoding="utf-8")).find("Tracks"))


## @brief			Create the saved queue on a player and start it.
# @param entityId	Entity ID of the media_player to play the playlist.
# @param index		1-based track number to start with.
# @param path		Optional playlist path.
# @return			Playlist name.
# @throws			RuntimeError when no playlist is saved or the player does not start playing.
def restore(entityId: str, index: int = 1, path: Optional[Path] = None) -> str:
	"""Create the saved queue on the player, start it at the track number and return its name."""
	verifyExisting = path is not None
	path = playlistFile() if path is None else path
	if not path.is_file():
		raise RuntimeError(f"No saved playlist at {path}")
	context = path.read_text(encoding="utf-8")
	name = elementTree.fromstring(context).findtext("ListName")
	ip = playerIp(entityId)
	try:
		soap(ip, "CreateQueue", {"QueueContext": context})
	except RuntimeError as exc:
		if verifyExisting:
			existing = soap(ip, "BrowseQueue", {"QueueName": name}).findtext(".//{*}QueueContext")
			if not existing:
				raise RuntimeError("Could not verify the existing saved queue") from exc
			savedTracks = elementTree.fromstring(context).find("Tracks")
			existingTracks = elementTree.fromstring(existing).find("Tracks")
			if savedTracks is None or existingTracks is None or [
				(track.findtext("URL"), track.findtext("Metadata")) for track in savedTracks
			] != [
				(track.findtext("URL"), track.findtext("Metadata")) for track in existingTracks
			]:
				raise RuntimeError("The existing queue does not match the saved test queue") from exc
	soap(ip, "PlayQueueWithIndex", {"QueueName": name, "Index": index})
	for _ in range(20):
		time.sleep(1)
		if playerStatus(ip) == "play":
			return name
	raise RuntimeError(f"{entityId} did not start playing '{name}'")


## @brief			Command line entry point for save and restore.
def main():
	"""Run save or restore from the command line."""
	if len(sys.argv) not in (3, 4) or sys.argv[1] not in ("save", "save-general", "restore"):
		sys.exit(__doc__)
	try:
		if sys.argv[1] in ("save", "save-general"):
			path = generalPlaylistFile() if sys.argv[1] == "save-general" else playlistFile()
			name, count = save(sys.argv[2], path, requireGeneral=sys.argv[1] == "save-general")
			print(f"Saved playlist '{name}' ({count} tracks) to {path}")
		else:
			index = int(sys.argv[3]) if len(sys.argv) == 4 else 1
			print(f"Started playlist '{restore(sys.argv[2], index)}' at track {index} on {sys.argv[2]}")
	except (RuntimeError, ValueError) as exc:
		sys.exit(str(exc))


if __name__ == "__main__":
	main()
