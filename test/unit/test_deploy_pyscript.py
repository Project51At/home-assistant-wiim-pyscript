## @file			test/unit/test_deploy_pyscript.py
# @brief			Test deployment and reload retry without contacting Home Assistant.
# @details			Uses synthetic SSH and curl commands in a local Bash process.

"""Offline tests for the Pyscript deployment script."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest


## @brief			Locate a usable Bash executable for the deployment tests.
# @return			Bash executable path, or None when unavailable.
def findBash():
	if os.name != "nt":
		return shutil.which("bash")
	git = shutil.which("git")
	if git:
		bash = Path(git).resolve().parent.parent / "bin" / "bash.exe"
		if bash.is_file():
			return str(bash)
	bash = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git" / "bin" / "bash.exe"
	return str(bash) if bash.is_file() else None


## @brief				Run deployment with synthetic SSH and curl implementations.
# @param tmpPath		Temporary directory supplied by pytest.
# @param arguments		Deployment options.
# @param credentials	Provide synthetic reload credentials.
# @param changed		Whether the remote files differ.
# @param httpStatus		Simulated reload response status.
# @param curlExit		Simulated curl exit status.
# @return				Process result and recorded operations.
def runDeployment(tmpPath, arguments=(), credentials=True, changed=True, httpStatus="200", curlExit=0):
	bash = findBash()
	if not bash:
		pytest.skip("A usable Bash is required to test the deployment script.")
	root = Path(__file__).resolve().parents[2]
	log = tmpPath / "operations.log"
	env = os.environ.copy()
	for key in ("HA_URL", "HA_TOKEN", "WIIM_DEPLOY_DIR"):
		env.pop(key, None)
	env.update({
		"WIIM_ENV_FILE": str(tmpPath / "missing.env"),
		"WIIM_DEPLOY_HOST": "example.test",
		"TEST_LOG": str(log),
		"TEST_CHANGED": "1" if changed else "0",
		"TEST_HTTP_STATUS": httpStatus,
		"TEST_CURL_EXIT": str(curlExit),
	})
	if credentials:
		env.update({"HA_URL": "http://example.test", "HA_TOKEN": "synthetic-token"})
	wrapper = r'''
if command -v cygpath >/dev/null 2>&1; then
	TEST_LOG="$(cygpath -u "$TEST_LOG")"
fi
ssh() {
	if [[ "$*" == *sha256sum* ]]; then
		echo checksum >> "$TEST_LOG"
		if [[ "$TEST_CHANGED" == 0 ]]; then
			find modules scripts -name '*.py' -not -path '*/__pycache__/*' -print0 | sort -z | xargs -0 sha256sum
		fi
	else
		echo copy >> "$TEST_LOG"
		cat >/dev/null
	fi
}
curl() {
	echo reload >> "$TEST_LOG"
	printf '%s' "$TEST_HTTP_STATUS"
	return "$TEST_CURL_EXIT"
}
source "$0" "$@"
'''
	result = subprocess.run(
		[bash, "-c", wrapper, "scripts/deploy_pyscript.sh", *arguments],
		cwd=root, env=env, capture_output=True, text=True, timeout=30,
	)
	operations = log.read_text().splitlines() if log.exists() else []
	return result, operations


## @brief				Require reload credentials before copying changed files.
# @param tmp_path		Pytest temporary directory.
def test_missingReloadCredentialsDoNotCopy(tmp_path):
	result, operations = runDeployment(tmp_path, credentials=False)
	assert result.returncode != 0
	assert "HA_URL" in result.stderr and "HA_TOKEN" in result.stderr
	assert "copy" not in operations and "reload" not in operations


## @brief				Keep preview and no-reload deployment independent of credentials.
# @param tmp_path		Pytest temporary directory.
# @param option			Deployment option.
# @param expected		Expected simulated operations.
@pytest.mark.parametrize(
	("option", "expected"),
	[("--dry-run", ["checksum"]), ("--no-reload", ["checksum", "copy"])],
)
def test_explicitNoReloadDoesNotRequireCredentials(tmp_path, option, expected):
	result, operations = runDeployment(tmp_path, [option], credentials=False)
	assert result.returncode == 0
	assert operations == expected


## @brief				Retry a failed reload explicitly without SSH or another copy.
# @param tmp_path		Pytest temporary directory.
@pytest.mark.parametrize(("httpStatus", "curlExit"), [("500", 0), ("000", 7)])
def test_retriesFailedReloadWithoutCopy(tmp_path, httpStatus, curlExit):
	result, operations = runDeployment(tmp_path, httpStatus=httpStatus, curlExit=curlExit)
	assert result.returncode != 0
	assert operations == ["checksum", "copy", "reload"]
	assert "reload" in result.stderr

	(tmp_path / "operations.log").unlink()
	result, operations = runDeployment(tmp_path, ["--reload-only"], changed=False)
	assert result.returncode == 0
	assert operations == ["reload"]


## @brief				Copy and reload changed files in a normal deployment.
# @param tmp_path		Pytest temporary directory.
def test_copiesAndReloadsChangedFiles(tmp_path):
	result, operations = runDeployment(tmp_path)
	assert result.returncode == 0
	assert operations == ["checksum", "copy", "reload"]


## @brief				Keep a normal no-change deployment from reloading.
# @param tmp_path		Pytest temporary directory.
@pytest.mark.parametrize("credentials", [False, True])
def test_noChangesDoNotReload(tmp_path, credentials):
	result, operations = runDeployment(tmp_path, credentials=credentials, changed=False)
	assert result.returncode == 0
	assert operations == ["checksum"]


## @brief				Reject reload-only requests without credentials before any operation.
# @param tmp_path		Pytest temporary directory.
def test_reloadOnlyRequiresCredentials(tmp_path):
	result, operations = runDeployment(tmp_path, ["--reload-only"], credentials=False)
	assert result.returncode != 0
	assert "HA_URL" in result.stderr and "HA_TOKEN" in result.stderr
	assert operations == []


## @brief				Reject conflicting options for a reload-only request.
# @param tmp_path		Pytest temporary directory.
# @param option			Option conflicting with reload-only mode.
@pytest.mark.parametrize("option", ["--dry-run", "--no-reload", "--only"])
def test_rejectsConflictingReloadOnlyOptions(tmp_path, option):
	arguments = ["--reload-only", option]
	if option == "--only":
		arguments.append("modules")
	result, operations = runDeployment(tmp_path, arguments)
	assert result.returncode != 0
	assert operations == []
