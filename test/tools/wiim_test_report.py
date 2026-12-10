## @file			test/tools/wiim_test_report.py
# @brief			Create a readable summary of a pytest JUnit report.
# @details			The summary contains test names and statuses, not failure details or player data.

"""Create a text summary of a pytest JUnit XML report."""

import sys
import xml.etree.ElementTree as elementTree
from pathlib import Path


## @brief			Convert a JUnit report into individual test statuses and totals.
# @param xmlPath	Path of the JUnit XML report.
# @param reportPath	Path of the text report to write.
# @param exitCode	Pytest exit code.
# @param title		Title for the report.
def writeReport(xmlPath: Path, reportPath: Path, exitCode: int, title: str = "Integration test report") -> None:
	root = elementTree.parse(xmlPath).getroot()
	cases = root.findall(".//testcase")
	totals = {"passed": 0, "failed": 0, "error": 0, "skipped": 0}
	lines = [title, f"Pytest exit code: {exitCode}", ""]
	for case in cases:
		if case.find("error") is not None:
			status = "error"
		elif case.find("failure") is not None:
			status = "failed"
		elif case.find("skipped") is not None:
			status = "skipped"
		else:
			status = "passed"
		totals[status] += 1
		lines.append(f"{status.upper()}: {case.get('classname', '')}::{case.get('name', '')}")
	lines.extend(("", ", ".join(f"{key}: {value}" for key, value in totals.items())))
	reportPath.write_text("\n".join(lines) + "\n", encoding="utf-8")


## @brief			Read report paths and the pytest exit code from command line arguments.
def main() -> None:
	if len(sys.argv) != 4:
		sys.exit("Usage: wiim_test_report.py <junit.xml> <report.txt> <pytest-exit-code>")
	try:
		writeReport(Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3]))
	except (OSError, ValueError, elementTree.ParseError) as exc:
		sys.exit(f"Could not write test report: {exc}")


if __name__ == "__main__":
	main()
