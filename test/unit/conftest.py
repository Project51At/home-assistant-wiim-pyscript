## @file			test/unit/conftest.py
# @brief			Write unit test reports for direct pytest runs.
# @details			Reports are local to the repository and include only unit test outcomes.

"""Generate text and JUnit reports for unit tests."""

import datetime
import importlib.util
import sys
import tempfile
import types
import xml.etree.ElementTree as elementTree
from pathlib import Path

import pytest

unitDir = Path(__file__).resolve().parent
sys.path.insert(0, str(unitDir.parents[1] / "src"))
reportPath = unitDir.parent / "tools" / "wiim_test_report.py"
reportSpec = importlib.util.spec_from_file_location("wiim_test_report", reportPath)
if reportSpec is None or reportSpec.loader is None:
	raise ImportError(f"Could not load test report helper: {reportPath}")
reportModule = importlib.util.module_from_spec(reportSpec)
reportSpec.loader.exec_module(reportModule)


## @brief				Load the shared playback module with offline Pyscript stubs.
# @param monkeypatch	Pytest patching fixture.
# @return				Playback module globals.
@pytest.fixture
def playbackScript(monkeypatch):
	from pyscript.modules import wiim_common, wiim_group, wiim_queue

	monkeypatch.setitem(sys.modules, "wiim_common", wiim_common)
	monkeypatch.setitem(sys.modules, "wiim_group", wiim_group)
	monkeypatch.setitem(sys.modules, "wiim_queue", wiim_queue)
	module = types.ModuleType("wiim_playback")
	module.__dict__["pyscript_executor"] = lambda function: function
	path = unitDir.parents[1] / "src" / "pyscript" / "modules" / "wiim_playback.py"
	exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), module.__dict__)
	monkeypatch.setitem(sys.modules, "wiim_playback", module)
	return module.__dict__


## @brief			Replace characters that XML 1.0 cannot represent.
# @param text		Text to sanitize.
# @return			Text containing only XML-compatible characters.
def xmlSafe(text):
	return "".join(
		char if ord(char) in (9, 10, 13)
		or 32 <= ord(char) <= 0xD7FF
		or 0xE000 <= ord(char) <= 0xFFFD
		or 0x10000 <= ord(char) <= 0x10FFFF else "\ufffd"
		for char in text
	)


## @brief			Collect unit test outcomes and write one report pair per pytest run.
class UnitTestReporter:
	## @brief			Initialize reporting state.
	# @param config		Pytest configuration.
	def __init__(self, config):
		self.root = config.rootpath
		self.cases = {}
		self.reportDir = None

	## @brief			Check whether a pytest node belongs to the unit test directory.
	# @param nodeId		Pytest node identifier.
	# @return			True for unit test nodes.
	def isUnitNode(self, nodeId):
		path = (self.root / nodeId.split("::", 1)[0]).resolve()
		return path == unitDir or unitDir in path.parents

	## @brief			Record unit test setup, execution and teardown outcomes.
	# @param report		Pytest phase report.
	def pytest_runtest_logreport(self, report):
		if not self.isUnitNode(report.nodeid):
			return
		case = self.cases.setdefault(
			report.nodeid, {"duration": 0.0, "issues": [], "completed": False}
		)
		case["duration"] += report.duration
		if report.when == "call":
			case["completed"] = True
		if report.failed:
			kind = "failure" if report.when == "call" else "error"
			case["issues"].append((kind, report.longreprtext))
		elif report.skipped:
			case["issues"].append(("skipped", report.longreprtext))

	## @brief			Record collection errors and collection skips in the unit test tree.
	# @param report		Pytest collection report.
	def pytest_collectreport(self, report):
		if self.isUnitNode(report.nodeid) and (report.failed or report.skipped):
			kind = "error" if report.failed else "skipped"
			self.cases[report.nodeid + "::<collection>"] = {
				"duration": 0.0,
				"issues": [(kind, report.longreprtext)],
				"completed": False,
			}

	## @brief			Write JUnit and readable text reports without suppressing pytest failures.
	# @param session	Pytest session.
	# @param exitstatus	Pytest exit status.
	def pytest_sessionfinish(self, session, exitstatus):
		try:
			reportRoot = unitDir / "local" / "reports"
			reportRoot.mkdir(parents=True, exist_ok=True)
			prefix = datetime.datetime.now().strftime("run-%Y%m%d-%H%M%S-")
			self.reportDir = Path(tempfile.mkdtemp(prefix=prefix, dir=reportRoot))
			suite = elementTree.Element("testsuite", name="unit")
			for nodeId, case in self.cases.items():
				if not case["completed"] and not case["issues"]:
					case["issues"].append(("error", "Test did not complete."))
				parts = nodeId.split("::")
				classname = ".".join(
					[parts[0].removesuffix(".py").replace("/", ".")] + parts[1:-1]
				)
				node = elementTree.SubElement(
					suite, "testcase", classname=xmlSafe(classname),
					name=xmlSafe(parts[-1]), time=f"{case['duration']:.3f}",
				)
				for kind, detail in case["issues"]:
					issue = elementTree.SubElement(node, kind)
					issue.text = xmlSafe(detail)
			suite.set("tests", str(len(self.cases)))
			for kind, attribute in (("failure", "failures"), ("error", "errors"), ("skipped", "skipped")):
				suite.set(attribute, str(sum(1 for case in self.cases.values() if any(
					issue[0] == kind for issue in case["issues"]
				))))
			xmlPath = self.reportDir / "results.xml"
			elementTree.ElementTree(suite).write(xmlPath, encoding="utf-8", xml_declaration=True)
			reportModule.writeReport(
				xmlPath, self.reportDir / "report.txt", int(exitstatus), "Unit test report"
			)
		except (OSError, ValueError, elementTree.ParseError) as exc:
			self.reportDir = None
			session.exitstatus = pytest.ExitCode.INTERNAL_ERROR
			print(f"Could not write unit test reports: {exc}", file=sys.stderr)

	## @brief					Display the paths of the generated reports in pytest's terminal summary.
	# @param terminalreporter	Pytest terminal reporter.
	def pytest_terminal_summary(self, terminalreporter):
		if self.reportDir is not None:
			terminalreporter.write_line(
				f"Unit test reports: {self.reportDir / 'report.txt'} and {self.reportDir / 'results.xml'}"
			)


## @brief			Enable reporting once in the controller, not in parallel workers.
# @param config		Pytest configuration.
def pytest_configure(config):
	if not hasattr(config, "workerinput"):
		config.pluginmanager.register(UnitTestReporter(config), "wiim-unit-report")
