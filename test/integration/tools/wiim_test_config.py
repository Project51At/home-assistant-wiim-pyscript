## @file			test/integration/tools/wiim_test_config.py
# @brief			Read and update named integration test profiles.
# @details			Profiles are stored in the ignored local/test.config INI file.
# The command line interface lists profiles, emits shell assignments, or saves
# settings supplied through the environment.

"""Manage integration test profiles."""

import argparse
import configparser
import os
import re
import shlex
import sys
import tempfile
from pathlib import Path

testKeys = (
	"WIIM_TEST_ALLOW_CHANGES",
	"WIIM_TEST_SOURCE_PLAYER",
	"WIIM_TEST_TARGET_PLAYER",
	"WIIM_TEST_VOLUME",
	"WIIM_TEST_AMAZON_PLAYLIST_FILE",
	"WIIM_TEST_PLAYLIST_FILE",
	"WIIM_TEST_GENERAL_PLAYLIST_FILE",
	"WIIM_TEST_DOORBELL",
	"WIIM_TEST_DOORBELL_MEDIA",
	"WIIM_TEST_DOORBELL_AUTO_PREPARE",
	"WIIM_TEST_DOORBELL_MEMBERS",
	"WIIM_TEST_RADIO",
	"WIIM_TEST_RADIO_AUTO_PREPARE",
	"WIIM_TEST_RADIO_URI",
	"WIIM_TEST_RADIO_MIME",
	"WIIM_TEST_GENERAL_QUEUE",
	"WIIM_TEST_GENERAL_QUEUE_AUTO_PREPARE",
	"WIIM_TEST_REASSIGN",
	"WIIM_TEST_REASSIGN_AUTO_PREPARE",
	"WIIM_TEST_REASSIGN_MEMBERS",
)
localDir = Path(__file__).resolve().parents[1] / "local"


## @brief			Validate a profile name before using it as a section or directory name.
# @param profile	Profile name.
# @throws			ValueError if the name is unsafe or reserved.
def validateProfile(profile: str) -> None:
	if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", profile) or profile == "DEFAULT":
		raise ValueError("Profile names must contain only letters, digits, hyphens and underscores")


## @brief			Return the playlist location for a profile.
# @param profile	Profile name.
# @return			Path to the profile's playlist.
def playlistPath(profile: str) -> Path:
	validateProfile(profile)
	return localDir / profile / "playlist.xml"


## @brief			Read profile settings without evaluating them as shell commands.
# @param path		Configuration path.
# @return			Parsed configuration.
def readConfig(path: Path) -> configparser.ConfigParser:
	config = configparser.ConfigParser(interpolation=None)
	config.optionxform = str
	if path.exists():
		with path.open(encoding="utf-8") as file:
			config.read_file(file)
	for profile in config.sections():
		validateProfile(profile)
	if config.defaults():
		raise ValueError("The INI DEFAULT section is not supported")
	return config


## @brief			Save supplied environment settings to one profile.
# @param path		Configuration path.
# @param profile	Profile name.
# @param values		Settings to update.
def saveProfile(path: Path, profile: str, values: dict) -> None:
	validateProfile(profile)
	config = readConfig(path)
	if not config.has_section(profile):
		config.add_section(profile)
	for key, value in values.items():
		if key not in testKeys or "\n" in value or "\r" in value:
			raise ValueError("Invalid test setting")
		config.set(profile, key, value)
	path.parent.mkdir(parents=True, exist_ok=True)
	descriptor, temporary = tempfile.mkstemp(prefix=".test-config-", dir=path.parent, text=True)
	try:
		with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as file:
			config.write(file, space_around_delimiters=False)
		os.replace(temporary, path)
	finally:
		if os.path.exists(temporary):
			os.unlink(temporary)


## @brief			List profiles, export one profile, or save settings from the environment.
def main() -> None:
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument("action", choices=("list", "export", "save"))
	parser.add_argument("profile", nargs="?")
	args = parser.parse_args()
	path = Path(os.environ.get("WIIM_TEST_CONFIG_FILE", localDir / "test.config"))
	try:
		if args.action == "list":
			if args.profile is not None:
				parser.error("list does not accept a profile")
			print("\n".join(readConfig(path).sections()))
			return
		if args.profile is None:
			parser.error("a profile is required")
		validateProfile(args.profile)
		if args.action == "save":
			saveProfile(path, args.profile, {key: os.environ[key] for key in testKeys if key in os.environ})
			return
		config = readConfig(path)
		if not config.has_section(args.profile):
			raise ValueError(f"Unknown test profile: {args.profile}")
		for key in testKeys:
			if key == "WIIM_TEST_PLAYLIST_FILE":
				continue
			if key == "WIIM_TEST_AMAZON_PLAYLIST_FILE":
				if not os.environ.get(key) and not os.environ.get("WIIM_TEST_PLAYLIST_FILE"):
					value = config[args.profile].get(key) or config[args.profile].get("WIIM_TEST_PLAYLIST_FILE")
					if value:
						print(f"export {key}={shlex.quote(value)}")
				continue
			if not os.environ.get(key) and key in config[args.profile]:
				print(f"export {key}={shlex.quote(config[args.profile][key])}")
	except configparser.Error as exc:
		sys.exit(f"Test configuration error: invalid INI format ({type(exc).__name__})")
	except (OSError, ValueError) as exc:
		sys.exit(f"Test configuration error: {exc}")


if __name__ == "__main__":
	main()
