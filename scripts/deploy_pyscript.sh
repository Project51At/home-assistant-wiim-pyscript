#!/usr/bin/env bash
## @file			scripts/deploy_pyscript.sh
# @brief			Deploy the Pyscript files from src/pyscript to Home Assistant and reload Pyscript.
# @details			Usage: ./scripts/deploy_pyscript.sh [--dry-run] [--no-reload] [--only REGEX] | --reload-only
#	--dry-run		Only list the files that differ.
#	--no-reload		Copy the files but do not call pyscript.reload.
#	--only REGEX	Only consider files whose path matches the regular expression.
#	--reload-only	Retry pyscript.reload without checking or copying files.
#
# Only modules/*.py and scripts/**/*.py whose content differs are copied; nothing
# is deleted on the target. Settings (environment, or ~/.wiim-pyscript like the
# integration test runner):
#	WIIM_DEPLOY_HOST	SSH host from ~/.ssh/config (default: host of HA_URL)
#	WIIM_DEPLOY_DIR		Pyscript directory on that host (default: /config/pyscript)
#	HA_URL, HA_TOKEN	Needed for pyscript.reload
# The SSH user needs passwordless sudo, because the target files belong to root.

set -euo pipefail

cd "$(dirname "$0")/../src/pyscript"

dryRun=0
reload=1
reloadOnly=0
only=""
onlySpecified=0
while [[ $# -gt 0 ]]; do
	case "$1" in
		--dry-run) dryRun=1 ;;
		--no-reload) reload=0 ;;
		--reload-only) reloadOnly=1 ;;
		--only) only="${2:?--only needs a regular expression}"; onlySpecified=1; shift ;;
		*) echo "Unknown option: $1" >&2; exit 2 ;;
	esac
	shift
done

if [[ "$reloadOnly" == 1 && ( "$dryRun" == 1 || "$reload" == 0 || "$onlySpecified" == 1 ) ]]; then
	echo "--reload-only cannot be combined with --dry-run, --no-reload or --only." >&2
	exit 2
fi

envFile="${WIIM_ENV_FILE:-$HOME/.wiim-pyscript}"
presetUrl="${HA_URL:-}"
presetToken="${HA_TOKEN:-}"
if [[ -f "$envFile" ]]; then
	# shellcheck disable=SC1090
	source "$envFile"
fi
HA_URL="${presetUrl:-${HA_URL:-}}"
HA_TOKEN="${presetToken:-${HA_TOKEN:-}}"
HA_URL="${HA_URL%/}"

## @brief		Require the credentials needed for pyscript.reload.
requireReloadSettings() {
	if [[ -z "$HA_URL" || -z "$HA_TOKEN" ]]; then
		echo "HA_URL and HA_TOKEN are required for pyscript.reload." >&2
		return 1
	fi
}

## @brief		Reload Pyscript and report transport or HTTP failures.
reloadPyscript() {
	local status
	requireReloadSettings
	if ! status="$(curl -s -o /dev/null -w '%{http_code}' --max-time 60 -X POST \
		-H "Authorization: Bearer $HA_TOKEN" -H 'Content-Type: application/json' \
		-d '{}' "$HA_URL/api/services/pyscript/reload")"; then
		echo "pyscript.reload request failed; retry with --reload-only." >&2
		return 1
	fi
	if [[ "$status" != 200 ]]; then
		echo "pyscript.reload failed (HTTP $status); retry with --reload-only." >&2
		return 1
	fi
	echo "pyscript.reload done."
}

if [[ "$reloadOnly" == 1 ]]; then
	reloadPyscript
	exit 0
fi

host="${WIIM_DEPLOY_HOST:-}"
if [[ -z "$host" && -n "$HA_URL" ]]; then
	host="${HA_URL#*://}"
	host="${host%%[:/]*}"
fi
remoteDir="${WIIM_DEPLOY_DIR:-/config/pyscript}"
if [[ -z "$host" ]]; then
	echo "Set WIIM_DEPLOY_HOST or HA_URL." >&2
	exit 1
fi

sshCommand=(ssh -o BatchMode=yes -o ConnectTimeout=10 "$host")

## @brief			Look up the checksum of a file in sha256sum output.
# @param $1			sha256sum output.
# @param $2			File path.
# @return			Checksum, or nothing when the file is not listed.
sumOf() {
	awk -v f="$2" '{ n = $2; sub(/^\*/, "", n); if (n == f) print $1 }' <<<"$1"
}

mapfile -t files < <(find modules scripts -name '*.py' -not -path '*/__pycache__/*' | sort)
localSums="$(sha256sum "${files[@]}")"
remoteSums="$("${sshCommand[@]}" "cd '$remoteDir' && sudo -n sha256sum ${files[*]} 2>/dev/null || true")"

changed=()
for file in "${files[@]}"; do
	if [[ -n "$only" && ! "$file" =~ $only ]]; then
		continue
	fi
	if [[ "$(sumOf "$localSums" "$file")" != "$(sumOf "$remoteSums" "$file")" ]]; then
		changed+=("$file")
	fi
done

if [[ ${#changed[@]} -eq 0 ]]; then
	echo "Home Assistant ($host:$remoteDir) is up to date."
	exit 0
fi

echo "Changed files (${#changed[@]}):"
printf ' %s\n' "${changed[@]}"
if [[ "$dryRun" == 1 ]]; then
	echo "Dry run: nothing copied."
	exit 0
fi

if [[ "$reload" == 1 ]]; then
	requireReloadSettings
fi

tar -czf - "${changed[@]}" | "${sshCommand[@]}" "sudo -n tar -xzf - -C '$remoteDir' --no-same-owner"
echo "Copied to $host:$remoteDir"

if [[ "$reload" == 1 ]]; then
	reloadPyscript
fi
