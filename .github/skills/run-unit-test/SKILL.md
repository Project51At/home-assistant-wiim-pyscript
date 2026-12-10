---
name: run-unit-test
description: Run the offline WiiM unit tests and report their results. Use when asked to run the unit tests or /run-unit-test.
---

<!--
@file .github/skills/run-unit-test/SKILL.md
@brief Run the offline unit tests and report their results.
@details Reports are generated automatically by the unit test pytest configuration.
-->

# Run the WiiM unit tests

The tests in `test/unit/` run offline. They do not need Home Assistant credentials, a live
Home Assistant instance, or WiiM players. Do not run integration tests as part of this skill.

## Steps

1. From the repository root, run the full unit suite unless the user requested a subset:

	Windows:
	```powershell
	py -3 -m pytest test\unit -q
	```

	Linux or macOS:
	```bash
	python -m pytest test/unit -q
	```

	For a requested subset, use the appropriate unit test path or pytest selection options.
	Do not silently expand the run to integration tests. If Python or pytest is unavailable,
	report the error rather than claiming success.

2. Read the pytest summary and exit status. Report passed, failed, errored and skipped counts
	as applicable, and explain failures or skips without exposing private data. A nonzero
	exit status, including no tests collected or a report creation failure, is not a pass.
	Do not change tests or rerun them to hide failures.

3. Use the report paths printed by this invocation, not the newest directory by timestamp:
	each run creates a `report.txt` and `results.xml` in a separate directory under
	`test/unit/local/reports/`. Link both files if they were created. If reporting failed or
	the paths are absent, state that explicitly instead of linking a previous run.
	The XML may contain private failure details; do not print it or disclose private values.
