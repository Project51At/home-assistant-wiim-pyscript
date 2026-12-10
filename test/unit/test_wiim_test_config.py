## @file			test/unit/test_wiim_test_config.py
# @brief			Tests for integration test profiles and playlist isolation.
# @details			Uses temporary configuration files without contacting Home Assistant.

"""Tests for integration test profile handling."""

import importlib
import importlib.util
import os
import shlex
import subprocess
import sys
import xml.etree.ElementTree as elementTree
from pathlib import Path

import pytest

toolPath = Path(__file__).resolve().parents[1] / "integration" / "tools" / "wiim_test_config.py"
spec = importlib.util.spec_from_file_location("wiim_test_config", toolPath)
profileConfig = importlib.util.module_from_spec(spec)
spec.loader.exec_module(profileConfig)


## @brief			Updating a profile preserves the other profile's values.
def test_savesProfilesIndependently(tmp_path):
	path = tmp_path / "test.config"
	profileConfig.saveProfile(path, "first", {"WIIM_TEST_VOLUME": "10"})
	profileConfig.saveProfile(path, "second", {"WIIM_TEST_VOLUME": "20"})
	profileConfig.saveProfile(path, "first", {"WIIM_TEST_VOLUME": "30"})
	config = profileConfig.readConfig(path)
	assert config["first"]["WIIM_TEST_VOLUME"] == "30"
	assert config["second"]["WIIM_TEST_VOLUME"] == "20"
	assert profileConfig.playlistPath("first") != profileConfig.playlistPath("second")


## @brief			An unsafe profile name cannot escape the local profile directory.
@pytest.mark.parametrize("name", ["../other", "a/b", "DEFAULT", "a.b", ""])
def test_rejectsUnsafeProfileNames(name):
	with pytest.raises(ValueError):
		profileConfig.playlistPath(name)


## @brief			Exported settings are shell-quoted and environment overrides take precedence.
def test_exportsProfileWithEnvironmentOverride(tmp_path):
	path = tmp_path / "test.config"
	profileConfig.saveProfile(path, "first", {
		"WIIM_TEST_SOURCE_PLAYER": "media_player.test; echo unsafe",
		"WIIM_TEST_VOLUME": "10",
	})
	env = os.environ.copy()
	for key in profileConfig.testKeys:
		env.pop(key, None)
	env["WIIM_TEST_CONFIG_FILE"] = str(path)
	env["WIIM_TEST_VOLUME"] = "20"
	result = subprocess.run(
		[sys.executable, str(toolPath), "export", "first"],
		env=env,
		check=True,
		capture_output=True,
		text=True,
	)
	assert result.stdout.splitlines() == [
		"export WIIM_TEST_SOURCE_PLAYER=" + shlex.quote("media_player.test; echo unsafe")
	]


## @brief			Save scenario settings and export them unless the environment overrides them.
def test_savesAndExportsScenarioSettings(tmp_path):
	path = tmp_path / "test.config"
	settings = {
		"WIIM_TEST_DOORBELL": "1",
		"WIIM_TEST_DOORBELL_MEDIA": "media-source://media_source/local/doorbell sound.mp3",
		"WIIM_TEST_DOORBELL_AUTO_PREPARE": "1",
		"WIIM_TEST_DOORBELL_MEMBERS": "media_player.first,media_player.second",
		"WIIM_TEST_RADIO": "1",
		"WIIM_TEST_RADIO_AUTO_PREPARE": "1",
		"WIIM_TEST_RADIO_URI": "https://example.test/stream?one=1&two=2",
		"WIIM_TEST_RADIO_MIME": "audio/mpeg",
		"WIIM_TEST_GENERAL_QUEUE": "1",
		"WIIM_TEST_GENERAL_QUEUE_AUTO_PREPARE": "1",
		"WIIM_TEST_AMAZON_PLAYLIST_FILE": "test/local/amazon queue.xml",
		"WIIM_TEST_GENERAL_PLAYLIST_FILE": "test/local/general queue.xml",
		"WIIM_TEST_REASSIGN": "1",
		"WIIM_TEST_REASSIGN_AUTO_PREPARE": "1",
		"WIIM_TEST_REASSIGN_MEMBERS": "media_player.first,media_player.second,media_player.third",
	}
	env = os.environ.copy()
	for key in profileConfig.testKeys:
		env.pop(key, None)
	env["WIIM_TEST_CONFIG_FILE"] = str(path)
	env.update(settings)
	subprocess.run(
		[sys.executable, str(toolPath), "save", "first"],
		env=env,
		check=True,
		capture_output=True,
		text=True,
	)
	assert dict(profileConfig.readConfig(path)["first"]) == settings
	for key in settings:
		env.pop(key)
	env["WIIM_TEST_RADIO"] = "0"
	result = subprocess.run(
		[sys.executable, str(toolPath), "export", "first"],
		env=env,
		check=True,
		capture_output=True,
		text=True,
	)
	assert set(result.stdout.splitlines()) == {
		f"export {key}={shlex.quote(value)}"
		for key, value in settings.items() if key != "WIIM_TEST_RADIO"
	}


## @brief			Selecting a nonexistent profile fails instead of using another profile.
def test_rejectsMissingProfile(tmp_path):
	env = os.environ.copy()
	env["WIIM_TEST_CONFIG_FILE"] = str(tmp_path / "test.config")
	result = subprocess.run(
		[sys.executable, str(toolPath), "export", "missing"],
		env=env,
		capture_output=True,
		text=True,
	)
	assert result.returncode != 0
	assert "Unknown test profile" in result.stderr


## @brief			The playlist helper requires a profile and separates saved queues.
def test_playlistRequiresProfileAndUsesSeparatePaths(monkeypatch):
	monkeypatch.syspath_prepend(str(toolPath.parent))
	wiimPlaylist = importlib.import_module("wiim_playlist")

	monkeypatch.delenv("WIIM_TEST_PLAYLIST_FILE", raising=False)
	monkeypatch.delenv("WIIM_TEST_AMAZON_PLAYLIST_FILE", raising=False)
	monkeypatch.delenv("WIIM_TEST_PROFILE", raising=False)
	with pytest.raises(ValueError, match="WIIM_TEST_PROFILE"):
		wiimPlaylist.playlistFile()
	monkeypatch.setenv("WIIM_TEST_PROFILE", "first")
	first = wiimPlaylist.playlistFile()
	monkeypatch.setenv("WIIM_TEST_PROFILE", "second")
	assert first != wiimPlaylist.playlistFile()
	assert first.parent.name == "first"


## @brief			Playlist paths come from the selected profile, with environment overrides.
def test_playlistPathsUseProfileAndEnvironment(monkeypatch, tmp_path):
	monkeypatch.syspath_prepend(str(toolPath.parent))
	playlist = importlib.import_module("wiim_playlist")
	path = tmp_path / "test.config"
	profileConfig.saveProfile(path, "first", {
		"WIIM_TEST_AMAZON_PLAYLIST_FILE": "queues/amazon.xml",
		"WIIM_TEST_GENERAL_PLAYLIST_FILE": "other/general.xml",
	})
	monkeypatch.setenv("WIIM_TEST_CONFIG_FILE", str(path))
	monkeypatch.setenv("WIIM_TEST_PROFILE", "first")
	monkeypatch.delenv("WIIM_TEST_PLAYLIST_FILE", raising=False)
	monkeypatch.delenv("WIIM_TEST_AMAZON_PLAYLIST_FILE", raising=False)
	monkeypatch.delenv("WIIM_TEST_GENERAL_PLAYLIST_FILE", raising=False)
	assert playlist.playlistFile() == Path("queues/amazon.xml")
	assert playlist.generalPlaylistFile() == Path("other/general.xml")
	monkeypatch.setenv("WIIM_TEST_AMAZON_PLAYLIST_FILE", "override/amazon.xml")
	monkeypatch.setenv("WIIM_TEST_GENERAL_PLAYLIST_FILE", "override/general.xml")
	assert playlist.playlistFile() == Path("override/amazon.xml")
	assert playlist.generalPlaylistFile() == Path("override/general.xml")
	monkeypatch.setenv("WIIM_TEST_PROFILE", "second")
	monkeypatch.delenv("WIIM_TEST_GENERAL_PLAYLIST_FILE")
	assert playlist.generalPlaylistFile() == Path("override/general_playlist.xml")


## @brief			Old and new Amazon path names obey environment and profile precedence.
@pytest.mark.parametrize(
	"profileValues,environment,expected",
	[
		({"WIIM_TEST_PLAYLIST_FILE": "old-profile.xml"}, {}, "old-profile.xml"),
		({
			"WIIM_TEST_PLAYLIST_FILE": "old-profile.xml",
			"WIIM_TEST_AMAZON_PLAYLIST_FILE": "new-profile.xml",
		}, {}, "new-profile.xml"),
		({"WIIM_TEST_AMAZON_PLAYLIST_FILE": "new-profile.xml"},
			{"WIIM_TEST_PLAYLIST_FILE": "old-env.xml"}, "old-env.xml"),
		({"WIIM_TEST_PLAYLIST_FILE": "old-profile.xml"}, {
			"WIIM_TEST_PLAYLIST_FILE": "old-env.xml",
			"WIIM_TEST_AMAZON_PLAYLIST_FILE": "new-env.xml",
		}, "new-env.xml"),
	],
)
def test_amazonPlaylistLegacyPrecedence(monkeypatch, tmp_path, profileValues, environment, expected):
	monkeypatch.syspath_prepend(str(toolPath.parent))
	playlist = importlib.import_module("wiim_playlist")
	configPath = tmp_path / "test.config"
	profileConfig.saveProfile(configPath, "first", profileValues)
	env = os.environ.copy()
	for key in profileConfig.testKeys:
		env.pop(key, None)
	env.update(environment)
	env["WIIM_TEST_CONFIG_FILE"] = str(configPath)
	env["WIIM_TEST_PROFILE"] = "first"
	for key in ("WIIM_TEST_PLAYLIST_FILE", "WIIM_TEST_AMAZON_PLAYLIST_FILE"):
		monkeypatch.delenv(key, raising=False)
	for key in ("WIIM_TEST_PLAYLIST_FILE", "WIIM_TEST_AMAZON_PLAYLIST_FILE",
		"WIIM_TEST_CONFIG_FILE", "WIIM_TEST_PROFILE"):
		if key in env:
			monkeypatch.setenv(key, env[key])
	assert playlist.playlistFile() == Path(expected)
	result = subprocess.run(
		[sys.executable, str(toolPath), "export", "first"],
		env=env, check=True, capture_output=True, text=True,
	)
	exported = {}
	for line in result.stdout.splitlines():
		key, value = line.removeprefix("export ").split("=", 1)
		exported[key] = shlex.split(value)[0]
	if "WIIM_TEST_AMAZON_PLAYLIST_FILE" in exported:
		monkeypatch.setenv("WIIM_TEST_AMAZON_PLAYLIST_FILE", exported["WIIM_TEST_AMAZON_PLAYLIST_FILE"])
	assert playlist.playlistFile() == Path(expected)


## @brief			Saving a general queue uses its configured profile path.
def test_saveGeneralUsesConfiguredPath(monkeypatch, tmp_path, capsys):
	monkeypatch.syspath_prepend(str(toolPath.parent))
	playlist = importlib.import_module("wiim_playlist")
	configPath = tmp_path / "test.config"
	destination = tmp_path / "custom.xml"
	profileConfig.saveProfile(configPath, "first", {
		"WIIM_TEST_GENERAL_PLAYLIST_FILE": str(destination),
	})
	monkeypatch.setenv("WIIM_TEST_CONFIG_FILE", str(configPath))
	monkeypatch.setenv("WIIM_TEST_PROFILE", "first")
	monkeypatch.delenv("WIIM_TEST_GENERAL_PLAYLIST_FILE", raising=False)
	monkeypatch.setattr(sys, "argv", ["wiim_playlist.py", "save-general", "media_player.source"])
	saved = []
	monkeypatch.setattr(
		playlist, "save",
		lambda entityId, path, requireGeneral: saved.append((path, requireGeneral)) or ("Example", 2),
	)
	playlist.main()
	assert saved == [(destination, True)]
	capsys.readouterr()


## @brief			Save only complete non-Amazon queues without overwriting on validation errors.
@pytest.mark.parametrize("valid", [True, False])
def test_savesGeneralQueueSafely(monkeypatch, tmp_path, valid):
	monkeypatch.syspath_prepend(str(toolPath.parent))
	playlist = importlib.import_module("wiim_playlist")
	monkeypatch.setattr(playlist, "playerIp", lambda entityId: "192.168.1.12")
	context = (
		"<Queue><ListName>Example</ListName><Tracks>"
		"<Track><URL>http://example.test/1</URL><Metadata>one</Metadata></Track>"
		+ ("<Track><URL>http://example.test/2</URL><Metadata>two</Metadata></Track>" if valid else "")
		+ "</Tracks></Queue>"
	)
	response = elementTree.Element("response")
	elementTree.SubElement(response, "QueueContext").text = context
	monkeypatch.setattr(playlist, "soap", lambda *args: response)
	path = tmp_path / "general_playlist.xml"
	path.write_text("unchanged", encoding="utf-8")
	if valid:
		assert playlist.save("media_player.source", path, requireGeneral=True) == ("Example", 2)
		assert path.read_text(encoding="utf-8") == context
	else:
		with pytest.raises(RuntimeError, match="at least two"):
			playlist.save("media_player.source", path, requireGeneral=True)
		assert path.read_text(encoding="utf-8") == "unchanged"


## @brief			Only play an existing general queue when its tracks match the saved queue.
@pytest.mark.parametrize("matching", [True, False])
def test_restoreGeneralQueueVerifiesExistingQueue(monkeypatch, tmp_path, matching):
	monkeypatch.syspath_prepend(str(toolPath.parent))
	playlist = importlib.import_module("wiim_playlist")
	context = (
		"<Queue><ListName>Example</ListName><Tracks>"
		"<Track><URL>one</URL><Metadata>first</Metadata></Track></Tracks></Queue>"
	)
	path = tmp_path / "general_playlist.xml"
	path.write_text(context, encoding="utf-8")
	monkeypatch.setattr(playlist, "playerIp", lambda entityId: "192.168.1.12")
	monkeypatch.setattr(playlist, "playerStatus", lambda ip: "play")
	monkeypatch.setattr(playlist.time, "sleep", lambda _: None)
	actions = []

	## @brief		Emulate an existing device queue after CreateQueue fails.
	def fakeSoap(ip, action, arguments):
		actions.append(action)
		if action == "CreateQueue":
			raise RuntimeError("Queue already exists")
		response = elementTree.Element("response")
		if action == "BrowseQueue":
			elementTree.SubElement(response, "QueueContext").text = (
				context if matching else context.replace("one", "other")
			)
		return response

	monkeypatch.setattr(playlist, "soap", fakeSoap)
	if matching:
		assert playlist.restore("media_player.source", 1, path) == "Example"
		assert actions == ["CreateQueue", "BrowseQueue", "PlayQueueWithIndex"]
	else:
		with pytest.raises(RuntimeError, match="does not match"):
			playlist.restore("media_player.source", 1, path)
		assert actions == ["CreateQueue", "BrowseQueue"]
