## @file			test/unit/test_unit_reporting.py
# @brief			Verify automatic unit test reports in isolated pytest runs.
# @details			Uses synthetic unit and integration test projects in temporary directories.

"""Tests for automatic unit test reporting."""

import os
import shutil
import subprocess
import sys
import xml.etree.ElementTree as elementTree
from pathlib import Path

testDir = Path(__file__).resolve().parents[1]


## @brief			Create a temporary pytest project with the real reporting hooks.
# @param root		Temporary project root.
# @return			Path to its unit test directory.
def createProject(root):
	unitDir = root / "test" / "unit"
	toolsDir = root / "test" / "tools"
	unitDir.mkdir(parents=True)
	toolsDir.mkdir(parents=True)
	shutil.copyfile(testDir / "unit" / "conftest.py", unitDir / "conftest.py")
	shutil.copyfile(testDir / "tools" / "wiim_test_report.py", toolsDir / "wiim_test_report.py")
	return unitDir


## @brief			Run pytest without loading unrelated external plugins.
# @param root		Temporary project root.
# @param arguments	Pytest arguments.
# @return			Completed process.
def runPytest(root, *arguments):
	env = os.environ.copy()
	env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
	env.pop("PYTEST_ADDOPTS", None)
	env.pop("PYTEST_PLUGINS", None)
	return subprocess.run(
		[sys.executable, "-m", "pytest", "-q", f"--rootdir={root}", *arguments],
		cwd=root, env=env, capture_output=True, text=True, timeout=60,
	)


## @brief			Report each unit outcome without overriding explicit or mixed-suite JUnit output.
def test_reportsOutcomesInMixedRuns(tmp_path):
	unitDir = createProject(tmp_path)
	(unitDir / "test_cases.py").write_text(
		"import pytest\n"
		"def test_pass(): pass\n"
		"def test_fail(): assert 1 == 2\n"
		"@pytest.mark.skip(reason='synthetic')\n"
		"def test_skip(): pass\n"
		"@pytest.fixture\n"
		"def broken(): raise RuntimeError('synthetic setup error')\n"
		"def test_error(broken): pass\n"
		"@pytest.fixture\n"
		"def teardown_error():\n"
		"\tyield\n"
		"\traise RuntimeError('synthetic teardown error')\n"
		"def test_teardown(teardown_error): pass\n",
		encoding="utf-8",
	)
	integrationDir = tmp_path / "test" / "integration"
	integrationDir.mkdir()
	(integrationDir / "test_other.py").write_text("def test_other(): pass\n", encoding="utf-8")
	explicitXml = tmp_path / "explicit.xml"
	unitPath = str(Path("test") / "unit")
	integrationPath = str(Path("test") / "integration")
	result = runPytest(tmp_path, unitPath, integrationPath, f"--junitxml={explicitXml}")
	assert result.returncode == 1, result.stdout + result.stderr
	reports = list((unitDir / "local" / "reports").iterdir())
	assert len(reports) == 1
	root = elementTree.parse(reports[0] / "results.xml").getroot()
	cases = {case.get("name"): case for case in root.findall(".//testcase")}
	assert set(cases) == {"test_pass", "test_fail", "test_skip", "test_error", "test_teardown"}
	assert cases["test_fail"].find("failure") is not None
	assert cases["test_skip"].find("skipped") is not None
	assert cases["test_error"].find("error") is not None
	assert cases["test_teardown"].find("error") is not None
	text = (reports[0] / "report.txt").read_text(encoding="utf-8")
	assert "Pytest exit code: 1" in text
	assert "passed: 1, failed: 1, error: 2, skipped: 1" in text
	assert "synthetic setup error" not in text
	assert "synthetic setup error" in elementTree.tostring(root, encoding="unicode")
	assert len(elementTree.parse(explicitXml).getroot().findall(".//testcase")) == 6

	second = runPytest(tmp_path, str(Path(unitPath) / "test_cases.py"), "-k", "test_pass")
	assert second.returncode == 0, second.stdout + second.stderr
	assert len(list((unitDir / "local" / "reports").iterdir())) == 2
	integrationOnly = runPytest(tmp_path, integrationPath)
	assert integrationOnly.returncode == 0, integrationOnly.stdout + integrationOnly.stderr
	assert len(list((unitDir / "local" / "reports").iterdir())) == 2


## @brief			Collection failures appear in the report and retain pytest's error exit code.
def test_reportsCollectionErrors(tmp_path):
	unitDir = createProject(tmp_path)
	(unitDir / "test_broken.py").write_text("import nonexistent_unit_test_dependency\n", encoding="utf-8")
	result = runPytest(tmp_path, str(Path("test") / "unit"))
	assert result.returncode == 2, result.stdout + result.stderr
	reports = list((unitDir / "local" / "reports").iterdir())
	assert len(reports) == 1
	text = (reports[0] / "report.txt").read_text(encoding="utf-8")
	assert "ERROR:" in text
	assert "error: 1" in text


## @brief			Report creation failures do not look like a successful pytest run.
def test_reportsWriteFailures(tmp_path):
	unitDir = createProject(tmp_path)
	(unitDir / "test_ok.py").write_text("def test_ok(): pass\n", encoding="utf-8")
	(unitDir / "local").write_text("blocks report directory", encoding="utf-8")
	result = runPytest(tmp_path, str(Path("test") / "unit"))
	assert result.returncode != 0
	assert "Could not write unit test reports" in result.stderr
