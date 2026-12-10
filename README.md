# Home Assistant WiiM Pyscript

This collection of Pyscript services extends Home Assistant with actions for WiiM speakers: play doorbell sounds on temporary groups, transfer playback, and manage multiroom groups.

## Quick start

1. Meet the [requirements](#requirements), including enabling **Allow All Imports** and **Hass Is Global** in Pyscript.
2. Copy the five scripts and four shared modules into your Home Assistant configuration as shown in [Installation](#installation).
3. Run the Home Assistant action `pyscript.reload`.
4. Call a service from an automation or script. For example, transfer playback with `pyscript.wiim_transfer`:

   ```yaml
   - action: pyscript.wiim_transfer
     data:
       source: media_player.living_room
       target: media_player.kitchen
   ```

   Replace the example entity IDs with WiiM entities from your Home Assistant installation. See [Actions](#actions) for all parameters and services.

## Contents

- [Quick start](#quick-start)
- [Benefits](#benefits)
- [Requirements](#requirements)
- [Installation](#installation)
  - [Deployment over SSH](#deployment-over-ssh)
- [Actions](#actions)
  - [`pyscript.wiim_doorbell`](#pyscriptwiim_doorbell)
  - [`pyscript.wiim_transfer`](#pyscriptwiim_transfer)
  - [`pyscript.wiim_transfer_amazon`](#pyscriptwiim_transfer_amazon)
  - [`pyscript.wiim_stop_reassign_device`](#pyscriptwiim_stop_reassign_device)
  - [`pyscript.wiim_unjoin_all`](#pyscriptwiim_unjoin_all)
- [Notes and limitations](#notes-and-limitations)
- [Unit tests](#unit-tests)
- [Integration tests](#integration-tests)

## Benefits

An Amazon Music queue can be interrupted for a doorbell sound and restored afterward. The doorbell script saves the WiiM queue and current track, then attempts to restore playback, groups, and volume levels after the announcement. This adds an interruption and restoration workflow on top of WiiM and pywiim.

Restoration depends on the information provided by the player and source and is not guaranteed for every type of playback. If a playing or paused session cannot be saved sufficiently, the doorbell script stops before interrupting it. Errors and restoration warnings appear in the Home Assistant logs; the doorbell action response also contains `warnings`.

For a restored paused Amazon queue, the action waits for the WiiM device to report playback before pausing and retries once if necessary. If playback cannot be confirmed, it attempts a pause and returns a warning. A restored paused player must also report paused in Home Assistant's one-second checks over three seconds, within a maximum of 15 seconds; otherwise the action returns a restoration warning.

## Requirements

- Home Assistant with the [Pyscript integration](https://github.com/custom-components/pyscript) and the [WiiM integration](https://github.com/mjcumming/wiim).
- **Allow All Imports** and **Hass Is Global** must be enabled in Pyscript. These settings grant Pyscript extensive access; install only trusted scripts.
- WiiM players must be registered as `media_player` entities with the WiiM integration and be reachable on the local network. The scripts use the local UPnP interface and the `pywiim` Python library provided by the WiiM integration.
- For Amazon Music, each participating player must have its own access to the service. Credentials are not transferred.
- For doorbell sounds, the audio file must be available at an HTTP(S) URL reachable by the players.

## Installation

Copy **all five scripts** and the four shared modules into the Home Assistant configuration
directory. Provide your own doorbell sound in `config/www/sounds/` or use another HTTP(S) URL
reachable by the WiiM players. The Pyscript deployment script does not copy sound files.

**In this repository, files are located at:**
```text
home-assistant-wiim-pyscript/
└── src/pyscript/
    ├── scripts/wiim/
    │   ├── wiim_doorbell.py
    │   ├── wiim_stop_reassign_device.py
    │   ├── wiim_transfer.py
    │   ├── wiim_transfer_amazon.py
    │   └── wiim_unjoin_all.py
    └── modules/
        ├── wiim_common.py
        ├── wiim_group.py
        ├── wiim_playback.py
        └── wiim_queue.py
```

**Copy to your Home Assistant configuration directory as:**
```text
<config>/
├── pyscript/
│   ├── scripts/
│   │   └── wiim/
│   │       ├── wiim_doorbell.py
│   │       ├── wiim_stop_reassign_device.py
│   │       ├── wiim_transfer.py
│   │       ├── wiim_transfer_amazon.py
│   │       └── wiim_unjoin_all.py
│   └── modules/
│       ├── wiim_common.py
│       ├── wiim_group.py
│       ├── wiim_playback.py
│       └── wiim_queue.py
└── www/sounds/doorbell.mp3
```

`<config>` is your Home Assistant configuration directory, normally `/config` on Home Assistant
OS. The shown sound file is optional and must be supplied by the installer.

Then reload the Pyscripts using the Home Assistant action `pyscript.reload`. The actions will be available under **Tools → Actions** and in automations. Replace the example entities and URL with values for your installation.

### Deployment over SSH

Alternatively, run `./scripts/deploy_pyscript.sh` in Bash from the repository. It copies changed
Python scripts and modules over SSH and calls `pyscript.reload` when files were copied; it does not
copy the sound or delete remote files. The SSH connection must work without interactive prompts,
the SSH user needs passwordless sudo, and the remote Pyscript directory must already exist.
The `/deploy-pyscript` skill runs the same script and accepts the options below.

Set `WIIM_DEPLOY_HOST` to the SSH host or alias, or let the script derive the host from `HA_URL`.
`WIIM_DEPLOY_DIR` overrides the remote directory, which defaults to `/config/pyscript`.
For reload, provide `HA_URL` and `HA_TOKEN` through the environment or `~/.wiim-pyscript`.
The credential file can be overridden with `WIIM_ENV_FILE`.

- `--dry-run` lists changed files without copying or reloading; it still connects over SSH.
- `--no-reload` copies files without calling `pyscript.reload`.
- `--only REGEX` limits deployment to matching paths relative to `src/pyscript`.
- `--reload-only` retries `pyscript.reload` without SSH or copying; it cannot be combined with
	the other options.

When files have changed and reload is enabled, the script checks for `HA_URL` and `HA_TOKEN`
before copying. If copying succeeds but reload fails, retry with `--reload-only`; a normal run
does not reload when no files have changed.

## Actions

Each YAML example shows a single action step that can be used in the YAML editor of an automation or script.

### `pyscript.wiim_doorbell`

Creates a temporary group, plays a doorbell sound or another audio file, and then attempts to restore the original groups, playback sessions, and volume levels. This includes saving supported Amazon Music queues.

```yaml
- action: pyscript.wiim_doorbell
  data:
    players:
      - media_player.living_room
      - media_player.kitchen
    media_file: "http://homeassistant.local:8123/local/sounds/doorbell.mp3"
    repeat_count: 2
    volume_percent: 40
    playback_timeout: 60
  response_variable: doorbell_result
```

| Parameter | Description |
| --- | --- |
| `players` | At least two distinct WiiM entities. The first player becomes the temporary group master. |
| `media_file` | URL of the audio file. In the example, it is stored at `config/www/sounds/doorbell.mp3`; the hostname and port must be reachable by the players. |
| `repeat_count` | Total number of plays, whole number from 1–20; default: 1. |
| `volume_percent` | Temporary volume per player, 0–100; default: 25. |
| `playback_timeout` | Maximum playback wait time in seconds, whole number from 10–3600; default: 300. |

The response includes `groups_restore_attempted` (previous group master entity IDs),
`player_states_restore_attempted` (number of player snapshots), and `warnings`.
The attempted fields do not confirm successful restoration; check the warnings and player states.
These fields replace the former `groups_restored` and `player_states_restored` fields; update
automations that read the old names.

### `pyscript.wiim_transfer`

Transfers supported playback between two WiiM players. The script identifies radio and queue types using available metadata and delegates Amazon Music queues to `wiim_transfer_amazon`. If a general queue is unavailable, it transfers the current track instead, where possible.

```yaml
- action: pyscript.wiim_transfer
  data:
    source: media_player.living_room
    target: media_player.kitchen
    sourceAction: stop
    targetAction: play
  response_variable: transfer_result
```

The source must be playing. `sourceAction` determines what happens to it after playback on the target is confirmed: `stop` (default), `pause`, `keep`, or `play`. `targetAction` is optional and supports `play`. The elapsed position within a track is not synchronized.

Set `restoreTargetOnFailure: true` to attempt recovery of the target's previous playback or group
when transfer fails before a source action is sent. The default is `false`. With recovery enabled,
the transfer stops before changing the target if its original state cannot be captured, or if
the source belongs to a group mastered by the target. Recovery is best effort; failures are
included in the service error. If a source action has already been sent, its outcome may be
uncertain and target recovery is not attempted. Group changes made by other operations can also
prevent recovery.

### `pyscript.wiim_transfer_amazon`

Transfers a supported Amazon Music queue directly to another WiiM player and starts the current track there. The source must be playing Amazon Music, and the required queue information must be available. Usually, calling `pyscript.wiim_transfer` is sufficient; it selects this service when needed.

```yaml
- action: pyscript.wiim_transfer_amazon
  data:
    source: media_player.living_room
    target: media_player.kitchen
    sourceAction: pause
    targetAction: play
  response_variable: transfer_result
```

The parameters, including `restoreTargetOnFailure`, are the same as for `wiim_transfer`.
The elapsed position within a track is not synchronized.

### `pyscript.wiim_stop_reassign_device`

Removes a player from its group and turns it off. If it is the group master and playback is active, playback is first transferred to another suitable WiiM player; the remaining group is then rebuilt so the other speakers can continue playing.

```yaml
- action: pyscript.wiim_stop_reassign_device
  data:
    master_node: media_player.patio
  response_variable: group_result
```

`master_node` identifies the player to remove; it can also be a group member or a standalone player.

### `pyscript.wiim_unjoin_all`

Finds registered WiiM players and separates existing groups so the players become independent again. The action affects **all** WiiM groups found, not just one selected group.

```yaml
- action: pyscript.wiim_unjoin_all
  response_variable: unjoin_result
```

Individual errors while separating players are logged and returned in `errors` as objects containing
`player` and `error`. The list is empty when no player errors occur. `players_unjoined` counts
successful unjoin service calls; it does not confirm that players have become independent.

## Notes and limitations

- The doorbell script attempts to restore the previous state even if playback fails. If problems occur, check the automation trace, Pyscript logs, and returned warnings.
- Before forming its temporary group, the doorbell script waits for each affected player to report
	a solo role without contradictory group members. An unconfirmed separation stops the announcement.
- The target player is stopped before a transfer. Its previous playback is not restored after
	a failure unless `restoreTargetOnFailure` is enabled; even then recovery is best effort.
- A target player that is a group member leaves its group for the transfer. If it is the group master, its group remains intact.
- Doorbell, transfer, reassign, and unjoin-all actions share a lock. Overlapping calls are rejected; avoid triggering them simultaneously.
- The doorbell and transfer actions access the local WiiM HTTP API over HTTPS without verifying
	the certificate or hostname. On one tested WiiM, the certificate was self-signed and
	did not match the device IP, so normal verification failed. HTTPS still encrypts traffic, but
	an attacker on the network could impersonate the player or intercept and alter traffic.
- WiiM UPnP descriptions and SOAP requests use unencrypted HTTP on port 49152. The tested
	device served its UPnP description over HTTP; a TLS handshake on that port timed out.
	This does not establish whether other devices or ports support HTTPS. UPnP traffic can be
	observed or altered by an attacker with network access.
- Use these services only on a trusted, protected local network. Restrict access to the WiiM
	devices and Home Assistant; checking that an address is private does not authenticate a device.

## Unit tests

Unit and integration tests require Python 3.9 or newer and pytest 7 or newer. Install pytest
in the Python environment used to run the tests, for example:

```powershell
py -3 -m pip install "pytest>=7"
```

On Linux or macOS, use `python -m pip install "pytest>=7"` with the intended Python interpreter.

Run `py -3 -m pytest test/unit` on Windows or `python -m pytest test/unit` elsewhere,
or use the `/run-unit-test` skill.
Each run collecting unit tests automatically writes a readable `report.txt` and a JUnit
`results.xml` under `test/unit/local/reports/` in a separate run directory. The text report
lists individual statuses; XML failure details may contain private data. This directory is
git-ignored. Report generation failures cause a nonzero exit status.

CI is configured to run the offline suite on Python 3.9 through 3.15 and requires the selected
Flake8 syntax and undefined-name checks to pass. Pyscript runtime globals are explicitly
recognized; the remaining style lint and coverage report are informational. Live Home Assistant
and WiiM compatibility is not established by the offline suite.

## Integration tests

The live integration scenarios were tested on 11 December 2026 with these configured players.
Firmware versions were read from the devices shortly after the test run:

| Test role | Device model | Firmware |
|---|---|---|
| Source | WiiM Pro Plus | `Linkplay.4.8.833841` |
| Target | WiiM Pro | `Linkplay.4.8.833748` |
| Additional reassign group member | WiiM Pro | `Linkplay.4.8.833748` |

The standard, doorbell, radio, non-Amazon queue and reassign scenarios passed in separate runs.
The source and target were used for transfers and doorbell; reassign used all three players.
The unjoin-all test also affects other discovered WiiM players, if present. These results do not
establish compatibility with other models or firmware versions.

Run `./scripts/run_integration_tests.sh` in Bash or use the `/run-integration-test` skill.
The skill asks which saved profile to run, or accepts it as its first argument, for example
`/run-integration-test default`. It uses the saved settings, including any group-changing tests
enabled by the profile; request configuration explicitly to change them. If special scenarios
are enabled, select one scenario, the standard tests, or all scenarios sequentially.
Each special scenario runs separately because their required player states differ.
The runner prefers `python3`, then `py -3`, then `python`; pytest must be installed for the
interpreter it selects.
Choose an existing profile interactively or create one. The ignored
`test/integration/local/test.config` stores a section for each profile:

```ini
[example]
WIIM_TEST_ALLOW_CHANGES=0
WIIM_TEST_SOURCE_PLAYER=media_player.source
WIIM_TEST_TARGET_PLAYER=media_player.target
WIIM_TEST_VOLUME=20
WIIM_TEST_AMAZON_PLAYLIST_FILE=test/integration/local/example/playlist.xml
WIIM_TEST_GENERAL_PLAYLIST_FILE=test/integration/local/example/general_playlist.xml
WIIM_TEST_DOORBELL=0
WIIM_TEST_DOORBELL_AUTO_PREPARE=0
WIIM_TEST_RADIO=0
WIIM_TEST_RADIO_AUTO_PREPARE=0
WIIM_TEST_GENERAL_QUEUE=0
WIIM_TEST_GENERAL_QUEUE_AUTO_PREPARE=0
WIIM_TEST_REASSIGN=0
WIIM_TEST_REASSIGN_AUTO_PREPARE=0
```

Profile names start with an ASCII letter or digit and may then contain ASCII letters, digits,
hyphens and underscores; `DEFAULT` is reserved.
Each profile can define `WIIM_TEST_AMAZON_PLAYLIST_FILE` for its Amazon queue and
`WIIM_TEST_GENERAL_PLAYLIST_FILE` for its separate non-Amazon queue. Relative paths are
relative to the working directory; run the runner and playlist tool from the repository root.
When not specified, the Amazon queue defaults to `test/integration/local/<profile>/playlist.xml`
and the non-Amazon queue to `general_playlist.xml` alongside it.
The former `WIIM_TEST_PLAYLIST_FILE` name remains supported for existing configurations.
When both names are set in the same source, the Amazon-specific name takes precedence.
Use `WIIM_TEST_PROFILE` to select a profile when running without an interactive terminal.
Credentials remain in
`~/.wiim-pyscript`. Non-empty environment settings override the selected profile.
Never commit the local settings or saved queues; paths outside the ignored local directory
must also be kept private.

By default, tests that change player groups or playback are skipped. Setting
`WIIM_TEST_ALLOW_CHANGES=1`, or passing `--allow-changes`, enables them. These tests can dissolve
all WiiM groups, restore and transfer a saved queue, and change playback or volume on the selected
players.

The doorbell restoration test additionally requires `WIIM_TEST_DOORBELL=1` and
`WIIM_TEST_DOORBELL_MEDIA` in the profile or environment. Set the latter to a short audio URL or media-source
ID reachable by both players. Prepare the source player as the master of a group containing the
target player, with an Amazon queue paused and its queue count and position visible in Home
Assistant. The test plays the sound once, then checks the original group, each member's volume, and
the paused queue. It affects all members of that original group; restoration is best effort even if
the test fails.
For automatic preparation set `WIIM_TEST_DOORBELL_AUTO_PREPARE=1` and
`WIIM_TEST_DOORBELL_MEMBERS` to the complete comma-separated group including source and target.
The saved Amazon queue is restored on the source, then paused before the test.

To run only this test, select the profile and explicitly allow changes, for example:

```bash
WIIM_TEST_PROFILE=example WIIM_TEST_DOORBELL=1 \
WIIM_TEST_DOORBELL_MEDIA="http://example.local/sound.mp3" \
./scripts/run_integration_tests.sh --allow-changes -k test_restoresPausedAmazonGroup
```

The radio transfer test additionally requires `WIIM_TEST_RADIO=1`. Either prepare two standalone
players and start radio on the source, or set `WIIM_TEST_RADIO_AUTO_PREPARE=1` with a direct
HTTP(S) stream URL in `WIIM_TEST_RADIO_URI` and its audio MIME type in `WIIM_TEST_RADIO_MIME`.
Automatic preparation powers on and ungroups the selected players as needed, sets both to the
profile's volume and starts the stream on the source. Existing groups and playback are not
restored. The test keeps the source playing, stops and replaces
the target's previous playback, and checks both playback states and their UPnP stream URIs. The
target's previous playback is not restored. Run only this scenario, for example, with
`WIIM_TEST_PROFILE=example WIIM_TEST_RADIO=1 ./scripts/run_integration_tests.sh --allow-changes -k test_transfersRadioToStandalonePlayer`.

The non-Amazon queue test additionally requires `WIIM_TEST_GENERAL_QUEUE=1`. Prepare two standalone
players and start a browsable, non-Amazon queue of at least two tracks on the source. Use a track
long enough not to advance during the test. The test keeps the source playing, replaces the
target's playback and queue without restoring them, and checks all track URIs and the current
position on both players. A single-track fallback is reported as a failure, not a queue success.
For automatic preparation, first start the desired queue on the source and save it once with
`WIIM_TEST_PROFILE=example python test/integration/tools/wiim_playlist.py save-general <source>`.
This replaces the profile's saved general queue. Set `WIIM_TEST_GENERAL_QUEUE_AUTO_PREPARE=1`
to restore it before the test. Saved stream URLs may expire and require saving the queue again.
Run only this scenario, for example, with
`WIIM_TEST_PROFILE=example WIIM_TEST_GENERAL_QUEUE=1 ./scripts/run_integration_tests.sh --allow-changes -k test_transfersCompleteGeneralQueue`.

The reassign test additionally requires `WIIM_TEST_REASSIGN=1` and
`WIIM_TEST_REASSIGN_MEMBERS`, a comma-separated list of every player in the prepared group.
Prepare a group of at least three WiiM players with the configured source as master, playing an
Amazon queue with a stable track position. The test refuses to run if the actual membership
differs from the list. It turns off the old master, checks the remaining group and Amazon queue, and
does not restore the original group or playback afterward. For example:

```bash
WIIM_TEST_PROFILE=example WIIM_TEST_REASSIGN=1 \
WIIM_TEST_REASSIGN_MEMBERS="media_player.source,media_player.first,media_player.second" \
./scripts/run_integration_tests.sh --allow-changes -k test_reassignsPlayingGroup
```

Set `WIIM_TEST_REASSIGN_AUTO_PREPARE=1` to form the configured group and start the saved Amazon
queue before the test.

Automatic preparation can power on and ungroup selected players, set their volume, and replace
their playback. Players without a turn-on action may briefly resume prior playback when awakened.
It does not restore the state that preceded test preparation.
The scenario opt-ins and preparation settings can be stored in a profile or supplied
through environment variables. When invoking the runner directly with multiple scenarios enabled,
use `-k` to select one; their preparation requirements cannot all be met at once.

Each pytest run creates a readable `report.txt` and a JUnit `results.xml` under
`test/integration/local/<profile>/reports/` in a separate run directory. The text report lists
every test and its status; the XML includes failure details and may contain private data.
The runner preserves pytest's exit status and reports an error if report generation fails.
