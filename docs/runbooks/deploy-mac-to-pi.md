# Runbook: deploy a new release from the Mac to the Pi

This is the operator walkthrough for a normal code release. It assumes the Pi has
already been provisioned and has `/usr/local/sbin/atlas-release` installed. For
the release tool's implementation details, storage behavior and security
properties, see [deploy.md](deploy.md). For first-time setup, use
[provisioning.md](provisioning.md) and [pi-bringup.md](pi-bringup.md).

Run the build and deploy commands below in a terminal on the **admin Mac**, from
the ATLAS repository. The Mac is the build machine and part of the trust
boundary; do not build a release on the Pi or transfer secrets into the
repository.

## The one-command path

`deploy/provisioning/ship-to-pi.sh` runs sections 2 to 8 below in order and
stops at the first problem. Use it for routine releases. The manual sections
remain the reference for what each step does and for recovery.

Once per Mac, write the target to a local file. `*.conf.local` is gitignored,
and the script parses the file without sourcing it. An `~/.ssh/config` `Host`
alias works as `PI_HOST`:

```sh
printf 'PI_HOST=%s\nPI_USER=%s\n' 'your-pi-alias-or-lan-ip' 'admin' \
  > deploy/provisioning/pi-target.conf.local
```

`PI_HOST` and `PI_USER` in the environment override the file. Then, from the
repository root on `main`:

```sh
git switch main && git pull --ff-only
deploy/provisioning/ship-to-pi.sh --dry-run   # everything except reserving, uploading and activating
deploy/provisioning/ship-to-pi.sh             # gate, checks, confirm, deploy, verify
deploy/provisioning/ship-to-pi.sh status      # releases, failed units, recent ships from this Mac
deploy/provisioning/ship-to-pi.sh rollback    # previous release, then verify
```

What it does, in order:

1. **Gate (section 2).** Refuses tracked changes anywhere, untracked files in
   `backend`, `contracts`, `deploy` or `frontend/hud`, and a `HEAD` that is not
   `origin/main` after a fetch. `--allow-branch` ships another commit (for
   example a release candidate tested in the ARM64 VM).
2. **Checks (section 3).** The CI commands: ruff, ruff format, mypy and pytest
   in `backend/`, then `npm ci`, test, lint and check in `frontend/hud/`.
   `deploy.sh` builds the HUD itself. `--skip-checks` is only for re-shipping a
   commit that already passed them.
3. **Pi preflight (section 4, read-only).** SSH in batch mode with strict
   host-key checking. `sudo -n atlas-release` must be allowed and must know
   `allocate-version`; an older helper is refused here with a pointer to
   section 1, before anything is built. Then it prints the current release
   list.
4. **Confirm, then deploy (section 6).** It asks `Ship <commit> to <host>?`
   (`--yes` skips the prompt) and runs `deploy.sh` unchanged.
5. **Verify (section 7).** Every service marked `yes` in `services.conf` must be
   `active`, and no `atlas-*` unit may be failed. If either check fails, it
   prints the last 15 minutes of warnings from the `atlas-*` journal and exits
   non-zero. It does not roll back on its own: `atlas-release` already rolls
   back a release that fails its activation health check. A failure found after
   that window needs a person to read the logs first.
6. **Record.** Each run's output goes to
   `~/.local/state/atlas/deploys/`, named by local date and time and by what
   happened, for example `2026-12-04_1345_release-2.log`, `_dry-run.log` or
   `_rollback-to-1.log`. One line per deploy or rollback goes to `history.tsv`
   in the same folder: time, action, release number, commit, host, result and
   the HUD build time in UTC. The Pi does not record which commit a release
   came from, so this file is the mapping.

The Pi still names releases `1`, `2`, `3`. `status`, the preflight and the
verification label each number with its build time, in this Mac's time zone,
and its commit, taken from `history.tsv`:

```text
releases on the Pi:
  2    Dec 4, 2026 1:45 PM · 286e8a2  <- current
  1    Dec 4, 2026 1:28 PM · 174b9df  (previous)
  20261204T173119Z-c631b44e690a
```

A release deployed from another machine, or before the history existed, shows
its number only. Releases named by timestamp already carry their date.

## What this process does

`deploy/provisioning/deploy.sh` builds a versioned release from `git archive
HEAD`, uploads it over SSH, installs it under
`/var/lib/atlas/releases/<version>/`, and asks `atlas-release` to switch the
`current` symlink and restart enabled services. A normal code deploy does not
require disabling the Pi's read-only root overlay or stopping services by hand.
Rollback is available through the same script.

Only committed files at `HEAD` are deployed. Uncommitted and untracked changes
are not included. The script warns about tracked changes in the deployed
directories; check the worktree yourself so no intended change is missed.

## 1. Check prerequisites

On the Mac, have:

- The intended ATLAS checkout and commit.
- `bash`, `git`, `ssh`, `scp`, `tar`, `python3` with pip, and Node.js/npm
  (Node 22 or newer for the HUD).
- The repository's backend development environment if you will run its checks.
- Network access to the Pi over the home LAN and to download any required
  aarch64 Python wheels and npm packages.
- The admin SSH key available to non-interactive SSH, and the Pi's verified
  host key already in `known_hosts`.

The Pi must be provisioned, reachable by its LAN hostname or address, and have
the matching admin account and `atlas-release` helper installed. The release
helper builds for Python 3.13 and requires space in RAM (`/run`) to stage the
release. Do not bypass host-key checking to work around an SSH failure.

The numeric counter requires the updated `atlas-release` helper. Before the
first numbered deploy, copy the updated `deploy/` directory to the Pi as
described in the [provisioning runbook](provisioning.md), then refresh the
helper during a maintenance window with the read-only root overlay disabled.
Run `provision-pi.sh` with the Pi's existing admin and site configuration; it
installs the helper at `/usr/local/sbin/atlas-release`. Ordinary numbered
deploys after that do not need the overlay disabled. Existing timestamp-based
release directories remain valid rollback targets; the first numeric version
starts at `1`.

## 2. Select and check the version to deploy

From the repository root:

```sh
git status --short
git branch --show-current
git log -1 --oneline
```

Confirm that the checked-out `HEAD` is the intended release and that every
change to ship has been committed. The deploy script archives `HEAD`, not the
working tree. Do not deploy from a branch or commit you have not reviewed.

If dependency locks, systemd units, firewall rules, provisioning scripts or
other Pi-specific behavior changed, follow the applicable checks in
[pi-verification.md](pi-verification.md) and test Pi-specific behavior in the
[ARM64 Debian VM](vm.md) before deploying. A dependency change must be reviewed
and hash-pinned for Linux aarch64 / Python 3.13; see
[deploy.md](deploy.md#when-something-goes-wrong) and
[provisioning.md](provisioning.md).

## 3. Run the relevant project checks

Run the checks for the areas changed before deploying. The standard backend
checks, from `backend/`, are:

```sh
.venv/bin/ruff check .
.venv/bin/ruff format --check .
.venv/bin/mypy
.venv/bin/pytest -q
```

The HUD checks, from `frontend/hud/`, are:

```sh
npm ci --ignore-scripts
npm test
npm run lint
npm run check
npm run build
```

The deploy script builds the shipped HUD again from the committed `HEAD` in a
clean temporary directory; it does not deploy your local `node_modules/` or
`dist/`. These checks are a pre-deploy gate and are not run automatically by
`deploy.sh`.

## 4. Set the Pi target and confirm SSH access

Set the real host name or LAN IP and the provisioned admin user in the current
shell. Replace the example values before running the commands:

```sh
export PI_HOST='your-pi-hostname-or-lan-ip'
export PI_USER='admin'
```

Confirm that the host key is trusted and the admin account can run the
release helper:

```sh
ssh -o BatchMode=yes -o StrictHostKeyChecking=yes \
  "$PI_USER@$PI_HOST" 'sudo /usr/local/sbin/atlas-release list'
```

If SSH reports a host-key or authentication error, stop and resolve it using
the verified Pi host key and the intended admin key. Do not disable
`StrictHostKeyChecking`. The deploy script uses batch-mode SSH with strict host
key checking too.

Record which release is currently active and which is the rollback target:

```sh
deploy/provisioning/deploy.sh list
```

This command only queries the Pi; it does not build or change a release.

## 5. Preview the deploy

```sh
deploy/provisioning/deploy.sh --dry-run
```

Review the planned steps, the locks whose wheels would be sent, and any
warnings. It does not list individual files: for that, run `git archive HEAD
backend/atlas | tar -t`. The dry run uses the
label `DRY-RUN` and does not reserve a number. It builds a local archive from
committed files and reports its size, but this is not the final release size:
it deliberately skips the HUD build and wheel downloads as well as the upload
and Pi installation. A successful dry run is not proof that the full build or
the remote deployment will succeed.

## 6. Build, upload, install and activate

After confirming the target and the preview, run:

```sh
deploy/provisioning/deploy.sh
```

The script performs the following steps:

1. Asks the Pi to atomically reserve the next numeric version. The first
   version is `1`; later builds increment it (`2`, `3`, ...). The last
   allocated number is stored at `/var/lib/atlas/releases/.sequence`, so
   pruning releases or rolling back does not reset the counter.
2. Archives the committed backend, contracts, runtime locks and provisioning
   service list. It excludes tests, local environments, secrets, uncommitted
   files and the dev-only mock server.
3. Builds the HUD from the committed `frontend/hud` source in a clean
   directory on the Mac. The Pi does not need Node.js.
4. Downloads hash-verified binary wheels for Linux aarch64 / CPython 3.13 for
   any service venv that cannot be reused from the active release. If a
   service's lock is unchanged and its active venv is intact, its wheels are
   omitted and that venv can be reused.
5. Creates the release archive and SHA-256, uploads it to the Pi's incoming
   directory, and runs `sudo atlas-release install`.
6. On the Pi, verifies the archive hash and contents, builds or reuses each
   service venv using only the supplied wheels, and installs the completed
   release as a new versioned directory.
7. Runs `sudo atlas-release activate`. The helper atomically switches
   `current`, restarts enabled services, and checks that they remain active
   without restarting. If the check fails, it switches back to the prior
   release and exits non-zero. On success it prunes old releases: it keeps the
   newest 3 (numbered releases sort before legacy timestamp IDs) and always
   keeps the current and previous ones.

Keep the terminal output, especially the release version and any error. Do not
manually change `current` or delete release directories to recover from a
failed command; use the rollback procedure below.
The version is reserved before building, so a failed real build may leave a
gap; numbers are not reused.

## 7. Verify the result

The deploy command must exit successfully and report the active version. Then
check the release list and failed units:

```sh
deploy/provisioning/deploy.sh list
ssh -o BatchMode=yes -o StrictHostKeyChecking=yes \
  "$PI_USER@$PI_HOST" "systemctl list-units --state=failed --no-pager 'atlas-*'"
```

With a pattern, `systemctl` needs the `list-units` verb. `systemctl --failed
'atlas-*'` is an error ("Unknown command verb").

`atlas-release activate` already checks all enabled ATLAS services. If any unit
is failed or the release command reports an error, inspect recent service logs
from the Pi:

```sh
ssh -o BatchMode=yes -o StrictHostKeyChecking=yes "$PI_USER@$PI_HOST" \
  "journalctl -u 'atlas-*' --since '15 minutes ago' --no-pager"
```

The pattern covers every enabled service: `atlas-audit`, `atlas-egress`,
`atlas-core`, `atlas-ui`, `atlas-google`, `atlas-discord`, `atlas-executor`,
`atlas-panels` and `atlas-market` (`services.conf`). In the HUD, **Settings →
Display → Release** shows the release number, build time and commit the page was
built for (for example `2 · Dec 4, 2026, 1:45 PM · 286e8a2`, in the browser's
time zone). A tab opened before the deploy shows the old release
until it is reloaded. Builds made outside `deploy.sh` show "development build".
Then exercise the user-visible path affected by the change (for
example, connect to the HUD and verify the updated behavior). For changes to
Pi hardening, firewall, systemd or storage behavior, also run the checks in
[pi-verification.md](pi-verification.md); a successful release health check
does not replace those checks.

## 8. Roll back if needed

From the Mac, with the same `PI_HOST` and `PI_USER` set:

```sh
deploy/provisioning/deploy.sh rollback
deploy/provisioning/deploy.sh list
```

The helper switches `current` to the recorded previous release, restarts
enabled services and checks their health. If the new release failed its
activation health check, the helper already attempts this rollback
automatically. If rollback also fails, stop further deploy attempts and
investigate the Pi's service logs and system state.

## 9. Understand writes and release size

Deploys write to the Pi's microSD. A deploy with no dependency changes is about
10 MiB in the measured ARM64 VM; a changed service lock also writes that
service's venv. Each build also persists the small release counter. The first
deploy after a release-tool change can rebuild every venv. These are
measurements, not guarantees; the design target is at most
100 MB/day for microSD writes ([PLAN §3.5](../PLAN.md#35-storage-write-budget)).
Avoid unnecessary repeated deploys.
See [deploy.md](deploy.md#deploy) for the release staging and venv reuse
details.

## Troubleshooting

- **`PI_HOST` or `PI_USER` is missing:** export both values in this terminal.
- **SSH host-key/authentication error:** confirm the Pi host key out of band,
  `known_hosts`, the admin key, and LAN reachability. Keep strict checking on.
- **"could not reserve a release version" or "predates numbered releases":**
  the Pi still runs the `atlas-release` from before numbered releases. Refresh
  it as described in section 1. Releases with timestamp IDs stay valid rollback
  targets.
- **`sudo atlas-release` is denied or missing:** the Pi has not completed
  provisioning or its admin release permission is not installed; follow
  [provisioning.md](provisioning.md).
- **Python version is not 3.13:** the Pi must use the runtime expected by the
  aarch64 locks; fix the Pi runtime rather than bypassing the check.
- **Wheel hash mismatch:** stop. Do not bypass hash checking; investigate the
  lock and downloaded wheel as a supply-chain issue.
- **Missing wheel / changed active release during install:** rerun the deploy
  from the same intended `HEAD`; the script queries reusable venvs before
  downloading wheels.
- **Insufficient `/run` space:** do not disable the install checks. Check Pi
  RAM-backed scratch space and retry when sufficient.
- **Activation reports unhealthy and rolls back:** use `atlas-release list`
  and inspect the affected unit logs before making another release.

For details and additional failure cases, see
[deploy.md](deploy.md#when-something-goes-wrong).
