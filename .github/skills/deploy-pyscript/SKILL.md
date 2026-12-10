---
name: deploy-pyscript
description: Deploy changed WiiM Pyscript files to Home Assistant or preview the deployment. Use for /deploy-pyscript or when asked to deploy Pyscript.
argument-hint: "[--dry-run] [--no-reload] [--only REGEX] | --reload-only"
---

<!--
@file .github/skills/deploy-pyscript/SKILL.md
@brief Deploy changed Pyscript files using the project's SSH deployment script.
@details Supports the deployment script's preview, reload and path-filter options.
-->

# Deploy WiiM Pyscript

Use `scripts/deploy_pyscript.sh` from the repository root. It copies changed Python modules
and scripts over SSH and calls `pyscript.reload` after copying unless reload is disabled.
It does not delete remote files or deploy sound files.

## Steps

1. Treat invoking the skill as a request to deploy. Briefly announce the requested options.
	Pass `--dry-run`, `--no-reload`, `--only REGEX`, and `--reload-only` only when explicitly requested.
	For `--only`, pass the regular expression as one quoted argument, without evaluating it
	as shell code. If an option is invalid or `--only` has no expression, report the error
	and stop. Do not combine `--reload-only` with the other options.

2. Run the script in Bash; on Windows use Git Bash
	(`C:\Program Files\Git\bin\bash.exe`), not the WSL `bash` stub:
	```bash
	./scripts/deploy_pyscript.sh
	```
	Add the requested options to this command. A dry run still connects over SSH, but copies
	nothing and does not reload Pyscript. Reload-only does not connect over SSH or copy files.
	Do not start integration tests unless requested.

3. Capture the output privately and inspect the exit status. Never print tokens, private
	installation URLs, SSH hosts or other private connection settings. Do not print the
	contents of the credential file. The script uses `WIIM_DEPLOY_HOST`, `WIIM_DEPLOY_DIR`,
	`HA_URL`, and `HA_TOKEN` from its environment or credential file; it also supports
	`WIIM_ENV_FILE`. SSH and sudo must work without interactive prompts.

4. Report whether files were copied, a dry run was performed, or the target was already
	up to date. Report whether reload succeeded, was disabled, or was not performed because
	no files changed. On failure, report the sanitized reason and any partial result; never
	claim success from a nonzero exit status. If copying succeeded but reload failed, say
	so explicitly: running the script again with no changed files does not retry the reload.
	Suggest `--reload-only` for an explicit retry. Do not change credentials or run a separate
	reload without the user's request.
