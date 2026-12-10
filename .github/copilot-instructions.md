# Copilot instructions

## Project

Pyscript services for Home Assistant that control WiiM speakers: doorbell sounds on temporary groups,
playback transfer (including Amazon Music queues), and multiroom group management.
They build on the Home Assistant WiiM integration (`media_player` entities, `pywiim`) and the
player's local UPnP interface. See [README.md](../README.md) for installation and usage.

## Layout

| Path | Content |
|---|---|
| `src/pyscript/scripts/wiim/` | Pyscript services (`wiim_doorbell`, `wiim_transfer`, `wiim_transfer_amazon`, `wiim_stop_reassign_device`, `wiim_unjoin_all`) |
| `src/pyscript/modules/` | Shared modules (`wiim_common`, `wiim_group`, `wiim_queue`) |
| `test/unit/` | Unit tests, run offline |
| `test/integration/` | Live tests against a real Home Assistant through its REST API |
| `test/integration/tools/` | Helpers for live test profiles, player discovery and playlists |
| `test/tools/` | Shared test reporting helper |
| `scripts/` | Developer tools: `run_integration_tests.sh`, `deploy_pyscript.sh` |
| `.github/skills/run-unit-test/` | Skill `/run-unit-test` that runs the offline unit tests |
| `.github/skills/run-integration-test/` | Skill `/run-integration-test` that configures and runs the integration tests |

- There are no `__init__.py` files; the test folder is `test` (not `tests`).
- Pyscript runs the files inside Home Assistant (needs "Allow All Imports" and "Hass Is Global").
  Keep the services compatible with that environment.
- Python 3.9 or newer; line length 100 (black, isort profile black).

## Style guide

Applies to all files (Python, shell, Markdown, YAML):

- Indent with **tabs**; one tab equals 4 spaces. Python is the exception only where the syntax forces it.
- **No double spaces** inside lines (except indentation).
- **No trailing whitespace.**
- **lowerCamelCase** for functions, variables, parameters, and file-local helpers.
  Classes use UpperCamelCase. Environment variables and constants stay UPPER_SNAKE_CASE.
  Pytest test functions are `test_` plus lowerCamelCase (`test_rejectsUnknownTarget`),
  because `pyproject.toml` collects `test_*`.
- File names and Pyscript service names stay `snake_case` (`wiim_transfer_amazon`).
- **Doxygen header per file and per function**, in the style of
  `src/pyscript/scripts/wiim/wiim_transfer_amazon.py`:
  - File: `## @file` followed by the path relative to the repository root, then `@brief` and
    `@details` (with `@code` examples where useful). Use `/` as the path separator.
  - Function: `## @brief`, then `# @param`, `# @return`, `# @throws` as applicable.
  - Shell scripts use the same markers in `#` comments.
- Comment only what needs clarification beyond the header.

## Tests

- Unit tests: `py -3 -m pytest test/unit` (Windows) or `python -m pytest test/unit`.
  Use pytest functions, fixtures and parametrization for offline tests.
  Direct pytest runs collecting unit tests automatically write a text report and JUnit XML
  under `test/unit/local/reports/` in a separate ignored directory. JUnit failure details may
  contain private data. Report creation failures produce a nonzero exit status.
- Integration tests: `./scripts/run_integration_tests.sh [pytest args]` (Bash). They need a reachable
  Home Assistant, a long-lived token, loaded `pyscript.wiim_*` services and WiiM players.
  Credentials (`HA_URL`, `HA_TOKEN`) are kept outside the repository in `~/.wiim-pyscript`. The test
  settings (`WIIM_TEST_*`) use named sections in `test/integration/local/test.config`. Each
  profile's playlist is in `test/integration/local/<profile>/playlist.xml`; the folder is
  git-ignored. Select a profile interactively, or set `WIIM_TEST_PROFILE` for non-interactive
  use. Set everything up with
  `/run-integration-test` or `--configure`. Tests that change groups or playback only run when
  `WIIM_TEST_ALLOW_CHANGES=1`.
- The integration runner writes individual-status text and detailed JUnit reports under each
  profile's ignored `reports/` directory. JUnit failure details may contain private data.
- `test/integration/playlist.xsd` describes the outer structure of the saved WiiM queue. Its
  wildcards do not validate the names or contents of individual tracks or player metadata.
  Associate it with a profile's `playlist.xml` in an XML editor without changing the saved queue.
- Never commit or print tokens, URLs of a private installation, entity IDs of personal players,
  or saved playlists. Keep such values in the settings file or environment only.
- Test names, fixtures and messages must not assume a specific installation; read players and
  settings from the environment.

## Deployment

`./scripts/deploy_pyscript.sh [--dry-run] [--no-reload] [--only REGEX]` copies changed files from
`src/pyscript` to the Home Assistant Pyscript directory over SSH (passwordless sudo required) and
calls `pyscript.reload`. Host and directory come from `WIIM_DEPLOY_HOST` / `WIIM_DEPLOY_DIR` or `HA_URL`.

## Behavior notes

- Pyscript service errors reach REST callers as HTTP 500 with the exception message;
  service responses need `?return_response`.
- WiiM state lags after a transfer; poll instead of asserting immediately.
  `media_title` is unreliable, compare `queue_count` and `queue_position` (1-based).
- Doorbell and transfer restoration is best effort; warnings are logged and returned in `warnings`.
