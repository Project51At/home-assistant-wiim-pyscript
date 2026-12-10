---
name: run-integration-test
description: Run WiiM integration tests with a selected or supplied saved profile, or configure a profile when explicitly requested. Use for /run-integration-test.
argument-hint: "[profile] [--configure] [pytest options]"
---

# Run the WiiM integration tests

The tests in `test/integration/` call the `pyscript.wiim_*` services on a live
Home Assistant through its REST API and are started by `scripts/run_integration_tests.sh`.
Settings are split in two places:

- `~/.wiim-pyscript` (Git Bash: `$HOME/.wiim-pyscript`) holds only `HA_URL` and `HA_TOKEN`.
- `test/integration/local/test.config` holds named INI sections including optional playlist paths.
  The local profile folder is git-ignored.

| Setting | Meaning |
|---|---|
| `HA_URL` | Home Assistant base URL, e.g. `http://192.168.199.90:8123` |
| `HA_TOKEN` | Long-lived access token (secret) |
| `WIIM_TEST_ALLOW_CHANGES` | `1` also runs tests that change player groups or playback (`wiim_unjoin_all`, Amazon transfer); `0` is the default |
| `WIIM_TEST_SOURCE_PLAYER` | Player (entity_id) playing an Amazon Music playlist |
| `WIIM_TEST_TARGET_PLAYER` | Player (entity_id) the playlist is transferred to |
| `WIIM_TEST_VOLUME` | Target volume in percent, default 20 |
| `WIIM_TEST_PROFILE` | Selected profile; supplied to the runner and playlist tool |
| `WIIM_TEST_AMAZON_PLAYLIST_FILE` | Path to the saved Amazon queue |
| `WIIM_TEST_GENERAL_PLAYLIST_FILE` | Path to the saved non-Amazon queue |
| `WIIM_TEST_DOORBELL` | `1` enables the doorbell restoration test only when changes are also allowed |
| `WIIM_TEST_DOORBELL_MEDIA` | Short audio URL or media-source ID reachable by the players |
| `WIIM_TEST_DOORBELL_AUTO_PREPARE` | `1` prepares the paused Amazon group automatically |
| `WIIM_TEST_DOORBELL_MEMBERS` | Complete doorbell test group, including source and target |
| `WIIM_TEST_RADIO` | `1` enables the radio transfer test only when changes are also allowed |
| `WIIM_TEST_RADIO_AUTO_PREPARE` | `1` prepares the radio scenario automatically |
| `WIIM_TEST_RADIO_URI` | Direct HTTP(S) radio stream URL |
| `WIIM_TEST_RADIO_MIME` | Audio MIME type for the radio stream |
| `WIIM_TEST_GENERAL_QUEUE` | `1` enables the non-Amazon queue transfer test only when changes are also allowed |
| `WIIM_TEST_GENERAL_QUEUE_AUTO_PREPARE` | `1` restores the saved non-Amazon test queue |
| `WIIM_TEST_REASSIGN` | `1` enables the reassign test only when changes are also allowed |
| `WIIM_TEST_REASSIGN_AUTO_PREPARE` | `1` prepares the reassignment group automatically |
| `WIIM_TEST_REASSIGN_MEMBERS` | Comma-separated entity IDs of every player in the prepared group |

The doorbell, radio, non-Amazon queue, and reassign tests need different prepared player states;
see the integration test section of the README. Their opt-ins and additional settings are saved
per profile. Run these scenarios individually, not together in the same pytest run. Automatic
preparation powers on and ungroups selected players, changes their volume, and restores the
configured playback and group as needed. Players without a turn-on action may briefly resume
prior playback when awakened. It does not restore their earlier state afterward.
The profile can select both queue paths. Defaults are `playlist.xml` under the profile directory
and `general_playlist.xml` alongside it. Relative paths are relative to the working directory;
run the runner and playlist tool from the repository root.

## Rules

- **Never ask for the token in chat, print it, or pass it as a command argument.**
  The user enters it themselves in a terminal.
- Never print private installation URLs, player entity IDs, the contents of
  `~/.wiim-pyscript`, or a saved playlist.
- Run shell commands with Git Bash (`C:\Program Files\Git\bin\bash.exe`), not the WSL `bash` stub.

## Run a saved profile

For an explicit setup or reconfiguration request, use the configuration section instead.
Otherwise:

1. If a first skill argument is supplied, treat it as the exact profile name without asking
   for a selection. For example, `/run-integration-test default` selects `default`. Otherwise
   list profiles first, ignoring any inherited config-file override:
   ```bash
   unset WIIM_TEST_CONFIG_FILE
   py -3 test/integration/tools/wiim_test_config.py list
   ```
   Use `ask_user` to offer the existing profiles as clickable choices. Explain in the same
   prompt that selecting a profile starts its saved tests directly: profiles permitting changes
   can dissolve WiiM groups and change playback or volume. A saved Amazon transfer can restore
   the source queue four times and does not restore the target's previous playback.

2. Validate that the selected name matches `[A-Za-z0-9][A-Za-z0-9_-]*` and exactly matches an
   existing profile from `wiim_test_config.py list`; `DEFAULT` is reserved. List profiles for
   this check when an argument was supplied, without asking the user to select one. A numeric
   argument is a profile name, not a menu index. If a supplied name is invalid or unknown,
   report the error and stop: do not choose another profile or create one. If there are no
   profiles, explain the explicit configuration option below. A profile selection or profile
   argument authorizes running its saved settings, including group-changing tests; do not ask
   again for permission or reconfigure the profile.

3. Use the saved profile unchanged. Do not select players, save or replace a playlist, ask
   for test settings, or call the profile `save` command during the direct run. Read the
   saved scenario flags privately without printing their values. If changes are allowed and
   any special scenarios are enabled, use `ask_user` to offer the enabled scenarios and
   standard tests as separate choices, plus an option to run all enabled scenarios sequentially.
   Explain each offered scenario's required preparation and effects in the choice prompt;
   selecting a manually prepared scenario confirms the user has prepared the players.
   For automatic preparation, explain its effects instead.
   The standard tests exclude all four special scenarios. If a selected scenario requires
   missing media, stream, saved queue or group-member settings, report this and stop; ask for explicit
   profile configuration instead of inventing them. Each scenario prepares players automatically
   only when its own saved automatic-preparation setting is enabled.

4. Briefly announce the selected profile and test selection. Clear inherited profile settings
   and path overrides before running so the saved profile cannot be silently overridden:
   ```bash
   unset WIIM_TEST_CONFIG_FILE WIIM_TEST_AMAZON_PLAYLIST_FILE WIIM_TEST_PLAYLIST_FILE
   unset WIIM_TEST_GENERAL_PLAYLIST_FILE
   unset WIIM_TEST_ALLOW_CHANGES
   unset WIIM_TEST_SOURCE_PLAYER WIIM_TEST_TARGET_PLAYER WIIM_TEST_VOLUME
   unset WIIM_TEST_DOORBELL WIIM_TEST_DOORBELL_MEDIA WIIM_TEST_RADIO WIIM_TEST_GENERAL_QUEUE
   unset WIIM_TEST_DOORBELL_AUTO_PREPARE WIIM_TEST_DOORBELL_MEMBERS
   unset WIIM_TEST_RADIO_AUTO_PREPARE WIIM_TEST_RADIO_URI WIIM_TEST_RADIO_MIME
   unset WIIM_TEST_GENERAL_QUEUE_AUTO_PREPARE WIIM_TEST_REASSIGN
   unset WIIM_TEST_REASSIGN_AUTO_PREPARE WIIM_TEST_REASSIGN_MEMBERS
   WIIM_TEST_PROFILE="<profile>" ./scripts/run_integration_tests.sh -q -k "<selection>"
   ```
   Use one of these `-k` selections:
   - Doorbell: `test_restoresPausedAmazonGroup`
   - Radio: `test_transfersRadioToStandalonePlayer`
   - General queue: `test_transfersCompleteGeneralQueue`
   - Reassign: `test_reassignsPlayingGroup`
   - Standard tests: `not test_restoresPausedAmazonGroup and not test_transfersRadioToStandalonePlayer and not test_transfersCompleteGeneralQueue and not test_reassignsPlayingGroup`

   If no special scenarios are enabled, omit `-k` unless explicitly requested. If the user
   explicitly requests a specific enabled scenario, use it instead of asking for a selection,
   after confirming its prerequisites and any required manual preparation. Combine any separately requested `-k`
   expression with the selection using `and`, rather than passing multiple `-k` options.
   Set the profile in the same shell as the runner; shell environments do not persist between
   tool calls. Apply explicitly requested overrides after the `unset` commands. Do not add
   `--allow-changes`, since the saved profile controls that setting. Capture runner output
   privately and summarize it without exposing player IDs, URLs, playlist contents, or tokens.
   The test itself may save a missing playlist when its prerequisites are met.
   For the all-scenarios choice, run standard tests and each enabled special scenario in
   separate runner invocations. Confirm manual preparation when needed. Stop on failure and
   report the completed results rather than silently proceeding.

5. Summarize individual statuses, passed/failed/skipped counts, failure reasons, whether
   group-changing tests were on, and the report path printed by this invocation. Each run
   writes `report.txt` and `results.xml` under `test/integration/local/<profile>/reports/`.
   The XML may contain private data: do not print it. If credentials are missing or rejected,
   or Home Assistant is unreachable, report the error and stop rather than changing the
   saved profile. Skips indicate missing settings or prerequisites.

## Explicit configuration

Only configure or create a profile when the user explicitly requests setup or reconfiguration,
for example `/run-integration-test default --configure`. Do not treat `--configure` as a
profile name. Keep the existing profile setup workflow:

1. Select or name the profile. For a new profile, validate the name as above and create an
   empty section with `py -3 test/integration/tools/wiim_test_config.py save "<profile>"`
   after clearing all profile setting variables from that process's environment.
2. Ask whether tests may change groups or playback. Explain that they can dissolve existing
   WiiM groups. Ask for the Home Assistant URL only if missing or being reconfigured.
3. If changes are allowed, ask whether to configure Amazon playlist transfer. If selected,
   list players with `py -3 test/integration/tools/list_wiim_players.py` and offer clickable
   names rather than asking for entity IDs. Ask for source, then target and volume (0-100).
   Ask for the Amazon and non-Amazon playlist paths, retaining existing paths or the profile
   defaults. Pass the selected paths in the environment when saving queues during setup.
   When the source is playing, warn before replacing a saved playlist and save it with
   `wiim_playlist.py save`; otherwise use an existing saved playlist or ask the user to start
   one. Never print the playlist or player IDs.
4. Ask which of the four special scenarios to enable. Explain that each needs its own
   prepared player state and will run separately. Ask whether to prepare each enabled scenario
   automatically; explain the playback, volume and group changes and that prior state is not
   restored. If doorbell is enabled, ask for a short playable audio URL or media-source ID.
   For automatic doorbell preparation, select the complete group by player name, including
   both source and target. If radio is enabled, ask whether to prepare its
   players automatically; if so, ask for a direct HTTP(S) stream URL and its audio MIME type.
   Explain that preparation may ungroup players, set their volume, and replace playback.
   If reassign is enabled, offer a multi-select of
   WiiM players by name for the complete group, including the source and at least three
   distinct members. Store the selected entity IDs without printing them. Preserve existing
   values when the user does not change them.
   Automatic doorbell and reassign preparation require the saved Amazon playlist. Automatic
   general-queue preparation requires a separate saved non-Amazon queue with at least two
   tracks. To save it, ask the user to start the intended queue on the source and verify it is
   non-Amazon; warn before replacing the configured non-Amazon playlist. Then run
   `wiim_playlist.py save-general` for that source with `WIIM_TEST_PROFILE` set. Capture output
   privately, never print the playlist or entity IDs, and report failures. If no suitable queue
   is available, stop setup and explain what is missing rather than enabling a broken setup.
5. Save only changed profile settings through environment variables using
   `wiim_test_config.py save "<profile>"`. Keep credentials outside the repository in
   `~/.wiim-pyscript`. If a token is missing or rejected, ask the user to run
   `WIIM_TEST_PROFILE="<profile>" ./scripts/run_integration_tests.sh --configure` in Git Bash
   and confirm completion; its token input is hidden. Do not accept the token in chat.
6. After setup, run the chosen profile using the direct-run steps above, unless the user asked
   only to configure it.
