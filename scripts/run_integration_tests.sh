#!/usr/bin/env bash
## @file			scripts/run_integration_tests.sh
# @brief			Run the WiiM integration tests against a live Home Assistant.
# @details			Usage: ./scripts/run_integration_tests.sh [--configure] [--allow-changes] [pytest args]
#	--configure			Ask for all settings again and save them.
#	--allow-changes		Also run tests that change player groups for this run,
#						regardless of the saved setting.
#
# Credentials live in ~/.wiim-pyscript (override the path with WIIM_ENV_FILE):
#	HA_URL					Home Assistant base URL
#	HA_TOKEN				Long-lived access token
# The test settings live in named sections in test/integration/local/test.config
# (git-ignored, override the path with WIIM_TEST_CONFIG_FILE):
#	WIIM_TEST_ALLOW_CHANGES	1 = also run tests that change player groups or playback
#	WIIM_TEST_SOURCE_PLAYER	entity_id of the player playing an Amazon Music playlist
#	WIIM_TEST_TARGET_PLAYER	entity_id of the player the playlist is moved to
#	WIIM_TEST_VOLUME		target volume in percent (default 20)
#	WIIM_TEST_AMAZON_PLAYLIST_FILE	saved Amazon queue path
#	WIIM_TEST_GENERAL_PLAYLIST_FILE	saved non-Amazon queue path
#	WIIM_TEST_DOORBELL		1 enables the doorbell restoration scenario
#	WIIM_TEST_DOORBELL_MEDIA	short playable audio URL or media-source ID
#	WIIM_TEST_DOORBELL_AUTO_PREPARE	1 prepares the doorbell scenario automatically
#	WIIM_TEST_DOORBELL_MEMBERS	comma-separated members of the doorbell group
#	WIIM_TEST_RADIO			1 enables the radio transfer scenario
#	WIIM_TEST_RADIO_AUTO_PREPARE	1 prepares the radio scenario automatically
#	WIIM_TEST_RADIO_URI		direct HTTP(S) radio stream URL
#	WIIM_TEST_RADIO_MIME		audio MIME type of the radio stream
#	WIIM_TEST_GENERAL_QUEUE	1 enables the non-Amazon queue transfer scenario
#	WIIM_TEST_GENERAL_QUEUE_AUTO_PREPARE	1 restores the saved non-Amazon test queue
#	WIIM_TEST_REASSIGN		1 enables the group reassignment scenario
#	WIIM_TEST_REASSIGN_AUTO_PREPARE	1 prepares the reassignment group automatically
#	WIIM_TEST_REASSIGN_MEMBERS	comma-separated members of the prepared group
# These settings can be set by the /run-integration-test skill.
# Choose a profile interactively, or set WIIM_TEST_PROFILE for non-interactive use.
# Playlist paths are configurable per profile; defaults are under local/<profile>/.
# Each pytest run writes text and JUnit reports under local/<profile>/reports/.
# Variables already set in the environment take precedence over the files.
# Missing settings are asked for interactively and saved, so later runs start
# with exactly the same settings.

set -euo pipefail

cd "$(dirname "$0")/.."

envFile="${WIIM_ENV_FILE:-$HOME/.wiim-pyscript}"
configFile="${WIIM_TEST_CONFIG_FILE:-test/integration/local/test.config}"
credentialKeys=(HA_URL HA_TOKEN)
configTool="test/integration/tools/wiim_test_config.py"
export WIIM_TEST_CONFIG_FILE="$configFile"

if command -v python3 >/dev/null 2>&1 && python3 -c "import sys" >/dev/null 2>&1; then
	pythonCommand=(python3)
elif command -v py >/dev/null 2>&1; then
	pythonCommand=(py -3)
else
	pythonCommand=(python)
fi

configure=0
allowChangesFlag=0
while [[ "${1:-}" == --* ]]; do
	case "$1" in
		--configure) configure=1 ;;
		--allow-changes) allowChangesFlag=1 ;;
		*) break ;;
	esac
	shift
done

## @brief			Load credentials; variables already set in the environment win.
loadSettings() {
	local name presetNames=() presetValues=()
	for name in "${credentialKeys[@]}"; do
		presetNames+=("$name")
		presetValues+=("${!name:-}")
	done
	if [[ -f "$envFile" ]]; then
		# shellcheck disable=SC1090
		source "$envFile"
	fi
	local i
	for i in "${!presetNames[@]}"; do
		if [[ -n "${presetValues[$i]}" ]]; then
			printf -v "${presetNames[$i]}" '%s' "${presetValues[$i]}"
		fi
	done
}

## @brief			Write the non-empty values of some settings to a file (owner-only permissions).
# @param $1			Target file.
# @param $2..		Setting names.
writeSettings() {
	local file="$1" name
	shift
	mkdir -p "$(dirname "$file")"
	{
		echo "# Settings for scripts/run_integration_tests.sh"
		for name in "$@"; do
			if [[ -n "${!name:-}" ]]; then
				printf 'export %s=%q\n' "$name" "${!name}"
			fi
		done
	} >"$file"
	echo "Settings saved to $file"
}

## @brief			Save credentials and update the selected profile without changing other profiles.
saveSettings() {
	umask 077
	writeSettings "$envFile" "${credentialKeys[@]}"
	export WIIM_TEST_ALLOW_CHANGES WIIM_TEST_SOURCE_PLAYER WIIM_TEST_TARGET_PLAYER WIIM_TEST_VOLUME
	export WIIM_TEST_AMAZON_PLAYLIST_FILE WIIM_TEST_GENERAL_PLAYLIST_FILE
	export WIIM_TEST_DOORBELL WIIM_TEST_DOORBELL_MEDIA WIIM_TEST_RADIO WIIM_TEST_GENERAL_QUEUE
	export WIIM_TEST_DOORBELL_AUTO_PREPARE WIIM_TEST_DOORBELL_MEMBERS
	export WIIM_TEST_RADIO_AUTO_PREPARE WIIM_TEST_RADIO_URI WIIM_TEST_RADIO_MIME
	export WIIM_TEST_GENERAL_QUEUE_AUTO_PREPARE WIIM_TEST_REASSIGN
	export WIIM_TEST_REASSIGN_AUTO_PREPARE WIIM_TEST_REASSIGN_MEMBERS
	"${pythonCommand[@]}" "$configTool" save "$profile"
}

## @brief			Explain what the integration tests need.
printRequirements() {
	cat <<'EOF'

What the integration tests need
	1. Home Assistant URL: reachable from this machine, e.g. http://192.168.199.90:8123
	2. Long-lived token: Home Assistant > your profile > Security > Long-lived access tokens
	3. Pyscript services: pyscript.wiim_* must be installed and loaded in Home Assistant
	4. Two WiiM players: at least two available WiiM media_player entities
	5. Optional: tests that change groups (wiim_unjoin_all); default: off
By default the tests only read state or send input that is rejected before any
player is touched.

EOF
}

## @brief			Ask for a value and store it in the variable of the same name.
# @param $1			Variable name.
# @param $2			Prompt text.
# @param $3			Optional; "secret" hides the input and the current value.
ask() {
	local name="$1" prompt="$2" secret="${3:-}" current="${!1:-}" answer hint=""
	if [[ -n "$current" ]]; then
		if [[ -n "$secret" ]]; then hint=" [keep current]"; else hint=" [$current]"; fi
	fi
	if [[ -n "$secret" ]]; then
		read -r -s -p "$prompt$hint: " answer
		echo
	else
		read -r -p "$prompt$hint: " answer
	fi
	printf -v "$name" '%s' "${answer:-$current}"
}

## @brief			Ask a yes/no question and store 1 or 0 in the variable.
# @param $1			Variable name; its current value is the default.
# @param $2			Prompt text.
askYesNo() {
	local name="$1" prompt="$2" current="${!1:-0}" answer default="n"
	[[ "$current" == "1" ]] && default="y"
	read -r -p "$prompt [y/n, default $default]: " answer
	answer="${answer:-$default}"
	if [[ "$answer" =~ ^[yYjJ] ]]; then printf -v "$name" '1'; else printf -v "$name" '0'; fi
}

loadSettings

profileList="$("${pythonCommand[@]}" "$configTool" list)"
profiles=()
if [[ -n "$profileList" ]]; then
	mapfile -t profiles <<< "$profileList"
fi
profile="${WIIM_TEST_PROFILE:-}"
if [[ -z "$profile" ]]; then
	if [[ ! -t 0 ]]; then
		echo "Select a test profile interactively or set WIIM_TEST_PROFILE." >&2
		exit 1
	fi
	echo "Test profiles:"
	for i in "${!profiles[@]}"; do
		printf '%s) %s\n' "$((i + 1))" "${profiles[$i]}"
	done
	read -r -p "Select a number or enter a new profile name [default]: " profile
	profile="${profile:-default}"
	if [[ "$profile" =~ ^[0-9]+$ ]]; then
		if (( 10#$profile < 1 || 10#$profile > ${#profiles[@]} )); then
			echo "Invalid profile selection." >&2
			exit 1
		fi
		profile="${profiles[$((10#$profile - 1))]}"
	fi
fi
if [[ ! "$profile" =~ ^[A-Za-z0-9][A-Za-z0-9_-]*$ || "$profile" == DEFAULT ]]; then
	echo "Invalid profile name: use letters, digits, hyphens and underscores." >&2
	exit 1
fi
export WIIM_TEST_PROFILE="$profile"
knownProfile=0
for name in "${profiles[@]}"; do
	if [[ "$name" == "$profile" ]]; then
		knownProfile=1
		break
	fi
done
if [[ "$knownProfile" == 1 ]]; then
	profileSettings="$("${pythonCommand[@]}" "$configTool" export "$profile")"
	eval "$profileSettings"
elif [[ -t 0 ]]; then
	configure=1
else
	echo "Unknown test profile: $profile" >&2
	exit 1
fi

needsInput=0
[[ -z "${HA_URL:-}" || -z "${HA_TOKEN:-}" ]] && needsInput=1
[[ "$configure" == 1 ]] && needsInput=1

if [[ "$needsInput" == 1 ]]; then
	if [[ ! -t 0 ]]; then
		echo "HA_URL and HA_TOKEN are not set and no terminal is available to ask for them." >&2
		echo "Set them in the environment or in $envFile, or run this script interactively." >&2
		exit 1
	fi
	printRequirements
	ask HA_URL "Home Assistant URL"
	ask HA_TOKEN "Long-lived access token" secret
	askYesNo WIIM_TEST_ALLOW_CHANGES "Also run tests that change player groups?"
	ask WIIM_TEST_SOURCE_PLAYER "Source player entity ID (optional)"
	ask WIIM_TEST_TARGET_PLAYER "Target player entity ID (optional)"
	ask WIIM_TEST_VOLUME "Target volume percent (optional)"
	WIIM_TEST_AMAZON_PLAYLIST_FILE="${WIIM_TEST_AMAZON_PLAYLIST_FILE:-${WIIM_TEST_PLAYLIST_FILE:-test/integration/local/$profile/playlist.xml}}"
	WIIM_TEST_GENERAL_PLAYLIST_FILE="${WIIM_TEST_GENERAL_PLAYLIST_FILE:-$(dirname "$WIIM_TEST_AMAZON_PLAYLIST_FILE")/general_playlist.xml}"
	ask WIIM_TEST_AMAZON_PLAYLIST_FILE "Amazon playlist file path"
	ask WIIM_TEST_GENERAL_PLAYLIST_FILE "Non-Amazon playlist file path"
	askYesNo WIIM_TEST_DOORBELL "Enable the doorbell restoration scenario?"
	if [[ "$WIIM_TEST_DOORBELL" == 1 ]]; then
		ask WIIM_TEST_DOORBELL_MEDIA "Doorbell audio URL or media-source ID"
		askYesNo WIIM_TEST_DOORBELL_AUTO_PREPARE "Automatically prepare the doorbell group?"
		if [[ "$WIIM_TEST_DOORBELL_AUTO_PREPARE" == 1 ]]; then
			ask WIIM_TEST_DOORBELL_MEMBERS "Comma-separated doorbell group member entity IDs"
		fi
	fi
	askYesNo WIIM_TEST_RADIO "Enable the radio transfer scenario?"
	if [[ "$WIIM_TEST_RADIO" == 1 ]]; then
		askYesNo WIIM_TEST_RADIO_AUTO_PREPARE "Automatically prepare the radio scenario?"
		if [[ "$WIIM_TEST_RADIO_AUTO_PREPARE" == 1 ]]; then
			ask WIIM_TEST_RADIO_URI "Direct radio stream URL"
			ask WIIM_TEST_RADIO_MIME "Radio stream audio MIME type"
		fi
	fi
	askYesNo WIIM_TEST_GENERAL_QUEUE "Enable the non-Amazon queue transfer scenario?"
	if [[ "$WIIM_TEST_GENERAL_QUEUE" == 1 ]]; then
		askYesNo WIIM_TEST_GENERAL_QUEUE_AUTO_PREPARE "Automatically restore a saved non-Amazon queue?"
		if [[ "$WIIM_TEST_GENERAL_QUEUE_AUTO_PREPARE" == 1 ]]; then
			echo "Save the non-Amazon queue separately with wiim_playlist.py save-general."
		fi
	fi
	askYesNo WIIM_TEST_REASSIGN "Enable the group reassignment scenario?"
	if [[ "$WIIM_TEST_REASSIGN" == 1 ]]; then
		ask WIIM_TEST_REASSIGN_MEMBERS "Comma-separated group member entity IDs"
		askYesNo WIIM_TEST_REASSIGN_AUTO_PREPARE "Automatically prepare the reassignment group?"
	fi
	if [[ -z "${HA_URL:-}" || -z "${HA_TOKEN:-}" ]]; then
		echo "HA_URL and HA_TOKEN are required." >&2
		exit 1
	fi
	saveSettings
fi

if [[ "$allowChangesFlag" == 1 ]]; then
	WIIM_TEST_ALLOW_CHANGES=1
fi
HA_URL="${HA_URL%/}"
export HA_URL HA_TOKEN WIIM_TEST_ALLOW_CHANGES="${WIIM_TEST_ALLOW_CHANGES:-0}"
export WIIM_TEST_SOURCE_PLAYER="${WIIM_TEST_SOURCE_PLAYER:-}"
export WIIM_TEST_TARGET_PLAYER="${WIIM_TEST_TARGET_PLAYER:-}" WIIM_TEST_VOLUME="${WIIM_TEST_VOLUME:-}"

echo "Group-changing tests: $([[ "$WIIM_TEST_ALLOW_CHANGES" == 1 ]] && echo on || echo off)"
status="$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 \
	-H "Authorization: Bearer $HA_TOKEN" "$HA_URL/api/" || true)"
case "$status" in
	200) ;;
	401) echo "Home Assistant rejected the token (401). Run with --configure to enter a new one." >&2; exit 1 ;;
	*) echo "Home Assistant is not reachable (HTTP ${status:-none}). Run with --configure to correct the URL." >&2; exit 1 ;;
esac

umask 077
reportRoot="test/integration/local/$profile/reports"
mkdir -p "$reportRoot"
reportDir="$(mktemp -d "$reportRoot/run-$(date +%Y%m%d-%H%M%S)-XXXXXX")"
junitReport="$reportDir/results.xml"
textReport="$reportDir/report.txt"
testExit=0
"${pythonCommand[@]}" -m pytest test/integration -v "$@" --junitxml="$junitReport" || testExit=$?
if [[ ! -s "$junitReport" ]]; then
	echo "Pytest did not create its JUnit report; exit code: $testExit" >&2
	exit 1
fi
"${pythonCommand[@]}" test/tools/wiim_test_report.py "$junitReport" "$textReport" "$testExit"
echo "Test reports: $textReport and $junitReport"
exit "$testExit"
