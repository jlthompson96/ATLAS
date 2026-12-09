#!/usr/bin/env bash
# Ship the reviewed main branch to the Pi in one command, from the admin Mac (runbook docs/runbooks/deploy-mac-to-pi.md).
# A wrapper around deploy.sh: it gates the release, runs deploy.sh, verifies the Pi afterwards and records what shipped.
#
#   deploy/provisioning/ship-to-pi.sh                 gate, checks, confirm, build + upload + activate, verify
#   deploy/provisioning/ship-to-pi.sh --dry-run       gate, checks, read-only Pi checks, then deploy.sh --dry-run
#   deploy/provisioning/ship-to-pi.sh status          releases, failed units, and which commit each release came from
#   deploy/provisioning/ship-to-pi.sh rollback        switch to the previous release, then verify
#
# Options: --yes (no confirmation prompt), --skip-checks (no ruff/mypy/pytest/HUD checks; for re-shipping a commit that
# already passed them), --allow-branch (ship a HEAD that is not origin/main).
#
# Target: PI_HOST and PI_USER from the environment, else from deploy/provisioning/pi-target.conf.local (gitignored as
# *.conf.local; two lines, PI_HOST=... and PI_USER=...; parsed, never sourced). An ~/.ssh/config Host alias works as
# PI_HOST. SSH always runs in batch mode with strict host-key checking, as in deploy.sh.
# The gate refuses: tracked changes anywhere (the checks would test something other than HEAD), untracked files in the
# shipped trees, a HEAD that is not origin/main, an unreachable Pi, a denied sudo, or an atlas-release too old for
# numbered releases.
# Names: the Pi numbers releases 1, 2, 3 (atlas-release). This script labels each number with its build time and commit
# from history.tsv, which only this Mac keeps: "2  Dec 4, 2026 1:45 PM · 286e8a2  <- current" (local time).
# Logs: ${XDG_STATE_HOME:-~/.local/state}/atlas/deploys/<local date>_<time>_release-<n>.log (or _dry-run, _rollback-to-<n>),
# plus history.tsv: time, action, release, commit, host, result, HUD build time (UTC). They hold this script's and
# deploy.sh's output only: no secrets.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
# shellcheck source=lib.sh
. "$here/lib.sh"

TARGET_CONF="$here/pi-target.conf.local"
STATE_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/atlas/deploys"
HISTORY="$STATE_DIR/history.tsv"
UTC_RE='^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$'
RELEASE_CMD="sudo -n /usr/local/sbin/atlas-release"
ssh_opts=(-o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=10)
NAME_RE='^[A-Za-z0-9][A-Za-z0-9._-]{0,252}$' # a host name, ssh alias, IPv4 address or Unix user name; nothing to expand

# read_target_conf FILE: print "PI_HOST <value>" / "PI_USER <value>" lines from FILE. Accepts comments, blank lines and
# KEY=VALUE for those two keys only (VALUE optionally in single or double quotes); anything else is an error.
read_target_conf() {
  local line key value n=0
  while IFS= read -r line || [ -n "$line" ]; do
    n=$((n + 1))
    [[ "$line" =~ ^[[:space:]]*(#|$) ]] && continue
    [[ "$line" =~ ^(PI_HOST|PI_USER)=(.*)$ ]] || { log "error: $1 line $n: only PI_HOST=... and PI_USER=... are allowed"; return 1; }
    key="${BASH_REMATCH[1]}"
    value="${BASH_REMATCH[2]}"
    value="${value#\"}" && value="${value%\"}"
    value="${value#\'}" && value="${value%\'}"
    [[ "$value" =~ $NAME_RE ]] || { log "error: $1 line $n: $key must be a plain host or user name"; return 1; }
    printf '%s %s\n' "$key" "$value"
  done <"$1"
}

# resolve_target: PI_HOST and PI_USER from the environment, else the local target file. Refuses placeholders.
resolve_target() {
  local pairs key value
  if [ -f "$TARGET_CONF" ]; then
    pairs="$(read_target_conf "$TARGET_CONF")" || die "fix $TARGET_CONF"
    while read -r key value; do
      case "$key" in
        PI_HOST) [ -n "${PI_HOST:-}" ] || PI_HOST="$value" ;;
        PI_USER) [ -n "${PI_USER:-}" ] || PI_USER="$value" ;;
      esac
    done <<<"$pairs"
  fi
  PI_HOST="${PI_HOST:-}"
  PI_USER="${PI_USER:-}"
  if [ -z "$PI_HOST" ] || [ -z "$PI_USER" ]; then
    die "set PI_HOST and PI_USER, or write them to $TARGET_CONF (PI_HOST=atlas-pi.example.org, PI_USER=admin)"
  fi
  [[ "$PI_HOST" =~ $NAME_RE ]] || die "PI_HOST must be a plain host name, ssh alias or address"
  [[ "$PI_USER" =~ $NAME_RE ]] || die "PI_USER must be a plain user name"
  case "$PI_HOST" in *.example.org | *.example.com | *.example.net) die "PI_HOST is still a placeholder" ;; esac
}

# shellcheck disable=SC2029 # the remote command is composed here on purpose and expands on the Pi
pi() { ssh "${ssh_opts[@]}" "$PI_USER@$PI_HOST" "$@"; }

# git_gate: the worktree is exactly HEAD, and HEAD is the pushed origin/main (unless --allow-branch).
git_gate() {
  local head upstream untracked
  log "== checking the commit to ship"
  [ -z "$(git status --porcelain --untracked-files=no)" ] ||
    die "uncommitted changes: commit or stash them first (the checks run on the worktree; deploy.sh ships HEAD only)"
  untracked="$(git ls-files --others --exclude-standard -- backend contracts deploy frontend/hud)"
  [ -z "$untracked" ] || die "untracked files where the release comes from (commit or remove them):
$untracked"
  if ! git fetch --quiet origin main; then
    log "warning: could not fetch origin; comparing with the last fetched origin/main"
  fi
  head="$(git rev-parse HEAD)"
  upstream="$(git rev-parse --verify --quiet origin/main)" || die "no origin/main to compare with"
  if [ "$head" != "$upstream" ]; then
    if [ "$ALLOW_BRANCH" = 1 ]; then
      log "warning: HEAD ${head:0:7} is not origin/main ${upstream:0:7} (--allow-branch)"
    else
      die "HEAD ${head:0:7} ($(git rev-parse --abbrev-ref HEAD)) is not origin/main ${upstream:0:7}: ship the reviewed, pushed main, or pass --allow-branch"
    fi
  fi
  log "ship    $(git log -1 --format='%h %s')"
}

# run_checks: the CI checks (.github/workflows/checks.yml) for the backend and the HUD. deploy.sh builds the HUD itself.
run_checks() {
  if [ "$SKIP_CHECKS" = 1 ]; then
    log "== checks skipped (--skip-checks)"
    return 0
  fi
  [ -x backend/.venv/bin/pytest ] || die "backend/.venv is missing: set it up as in CLAUDE.md (Backend), or pass --skip-checks"
  command -v npm >/dev/null || die "npm is needed for the HUD checks and the HUD build"
  log "== backend checks: ruff, ruff format, mypy, pytest"
  (cd backend && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy && .venv/bin/pytest -q) ||
    die "backend checks failed: nothing was deployed"
  log "== HUD checks: npm ci, test, lint, check"
  (cd frontend/hud && npm ci --ignore-scripts --no-audit --no-fund && npm test && npm run lint && npm run check) ||
    die "HUD checks failed: nothing was deployed"
}

# helper_problem USAGE: why the Pi's atlas-release can't take a numbered deploy, judged from its usage text; nothing if
# it can.
helper_problem() {
  case "$1" in
    *allocate-version*) ;;
    *sudo:*) echo "sudo /usr/local/sbin/atlas-release is missing or denied for $PI_USER (runbook provisioning.md)" ;;
    *) echo "the Pi's atlas-release predates numbered releases: refresh it in a maintenance window (runbook deploy-mac-to-pi.md, section 1)" ;;
  esac
}

# pi_preflight: read-only. SSH with a verified host key, a usable atlas-release, and the current release list.
pi_preflight() {
  local usage problem
  log "== checking $PI_USER@$PI_HOST"
  pi true || die "cannot reach $PI_USER@$PI_HOST with a verified host key; fix known_hosts or the key (never turn StrictHostKeyChecking off)"
  # An unknown subcommand prints atlas-release's usage, which names allocate-version only in the numbered-release helper.
  usage="$(pi "$RELEASE_CMD" help 2>&1 || true)"
  problem="$(helper_problem "$usage")"
  [ -z "$problem" ] || die "$problem"
  log "releases on the Pi now:"
  pi_releases
}

# local_time UTC: "2026-12-04T18:45:00Z" as "Dec 4, 2026 1:45 PM" in this Mac's time zone (BSD date, else GNU date);
# anything else is printed unchanged.
local_time() {
  local epoch fmt='+%b %-d, %Y %-I:%M %p'
  [[ "$1" =~ $UTC_RE ]] || { printf '%s\n' "$1"; return 0; }
  epoch="$(date -j -u -f '%Y-%m-%dT%H:%M:%SZ' "$1" +%s 2>/dev/null || date -u -d "$1" +%s 2>/dev/null)" ||
    { printf '%s\n' "$1"; return 0; }
  # LC_ALL=C: "PM", not a locale's "pm" or "p.m."; the time zone still comes from TZ or the system.
  LC_ALL=C date -r "$epoch" "$fmt" 2>/dev/null || LC_ALL=C date -d "@$epoch" "$fmt"
}

# release_info VERSION: "Dec 4, 2026 1:45 PM · 286e8a2" for a release this Mac deployed to PI_HOST (the HUD build time
# when recorded, else the time of the record), or nothing.
release_info() {
  local rec when commit built
  [ -f "$HISTORY" ] || return 0
  rec="$(awk -F'\t' -v v="$1" -v h="$PI_HOST" '$2 == "deploy" && $3 == v && $5 == h { r = $0 } END { print r }' "$HISTORY")"
  [ -n "$rec" ] || return 0
  IFS=$'\t' read -r when _ _ commit _ _ built <<<"$rec"
  [[ "${built:-}" =~ $UTC_RE ]] && when="$built"
  printf '%s · %s\n' "$(local_time "$when")" "$commit"
}

# annotate_releases: atlas-release's list on stdin, each release number labelled with release_info.
annotate_releases() {
  local line v info
  while IFS= read -r line; do
    v="${line%%[[:space:]]*}"
    info="$(release_info "$v")"
    if [ -n "$info" ]; then
      printf '  %-4s %s%s\n' "$v" "$info" "${line#"$v"}"
    else
      printf '  %s\n' "$line"
    fi
  done
}

pi_releases() { pi "$RELEASE_CMD" list | annotate_releases >&2; }

confirm() {
  local answer
  [ "$ASSUME_YES" = 1 ] && return 0
  [ -t 0 ] || die "no terminal to confirm on: pass --yes"
  printf '%s [y/N] ' "$1" >&2
  read -r answer
  case "$answer" in y | Y | yes) ;; *) die "cancelled; nothing was changed" ;; esac
}

# failed_units: the failed atlas-* units on the Pi, one per line; status non-zero if the query itself failed.
failed_units() { pi systemctl list-units --state=failed --no-legend --plain "'atlas-*'"; }

current_release() { pi "$RELEASE_CMD" list | awk '/<- current/ { print $1 }'; }

# verify: the enabled services (deploy/provisioning/services.conf at HEAD) are active and no atlas unit has failed.
# atlas-release already health-checked them; this catches what broke after its window and shows the logs if so.
verify() {
  local services states failed bad=0 name state
  log "== verifying the Pi"
  pi_releases || bad=1
  services="$(enabled_services "$repo/deploy/provisioning/services.conf" | tr '\n' ' ')"
  # shellcheck disable=SC2086 # one word per service name
  states="$(pi systemctl is-active $services || true)"
  # shellcheck disable=SC2086 # one positional parameter per service name
  set -- $services
  while IFS= read -r state; do
    name="${1:-?}"
    shift || true
    if [ "$state" = active ]; then
      log "ok      $name"
    else
      log "FAILED  $name: $state"
      bad=1
    fi
  done <<<"$states"
  [ "$#" -eq 0 ] || { log "FAILED  no state from the Pi for: $*"; bad=1; }
  failed="$(failed_units)" || { log "FAILED  could not list failed units"; bad=1; }
  if [ -n "$failed" ]; then
    log "failed units:"
    log "$failed"
    bad=1
  fi
  if [ "$bad" = 1 ]; then
    log "== recent warnings from the atlas units"
    pi journalctl -u "'atlas-*'" --since "'15 minutes ago'" -p warning --no-pager 2>&1 | tail -n 60 >&2 || true
    return 1
  fi
  log "all enabled services are active"
}

# record ACTION VERSION RESULT COMMIT [BUILT]: one line of history.
record() {
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$1" "${2:--}" "${4:--}" "$PI_HOST" "$3" \
    "${5:--}" >>"$HISTORY"
}

# commit_of VERSION: the commit this Mac deployed as VERSION to PI_HOST, or nothing.
commit_of() {
  [ -f "$HISTORY" ] || return 0
  awk -F'\t' -v v="$1" -v h="$PI_HOST" '$2 == "deploy" && $3 == v && $5 == h { c = $4 } END { print c }' "$HISTORY"
}

# start_log NAME: everything from here on also goes to <local date>_<time>_NAME.log.
start_log() {
  mkdir -p "$STATE_DIR"
  LOG_STAMP="$(date +%Y-%m-%d_%H%M)"
  LOG_FILE="$STATE_DIR/${LOG_STAMP}_$1.log"
  exec > >(tee -a "$LOG_FILE") 2>&1
  log "log: $LOG_FILE"
}

# name_log NAME: rename this run's log once the release it is about is known (tee keeps writing to the same file).
name_log() {
  local new="$STATE_DIR/${LOG_STAMP}_$1.log"
  if [ "$new" != "$LOG_FILE" ] && [ ! -e "$new" ] && mv "$LOG_FILE" "$new"; then
    LOG_FILE="$new"
  fi
  log "log: $LOG_FILE"
}

run_deploy_sh() {
  env DRY_RUN=0 PI_HOST="$PI_HOST" PI_USER="$PI_USER" "$here/deploy.sh" "$@"
}

cmd_status() {
  local failed
  pi true || die "cannot reach $PI_USER@$PI_HOST with a verified host key"
  log "releases on the Pi:"
  pi_releases
  if ! failed="$(failed_units)"; then
    log "could not list failed units"
  elif [ -n "$failed" ]; then
    log "failed units:"
    log "$failed"
  else
    log "no failed atlas units"
  fi
  if [ -f "$HISTORY" ]; then
    log "recent ships from this Mac:"
    tail -n 10 "$HISTORY" | while IFS=$'\t' read -r when action v commit host result _; do
      printf '  %s  %-8s release %-4s %s  %s  %s\n' "$(local_time "$when")" "$action" "$v" "$commit" "$host" "$result"
    done >&2
  fi
}

cmd_rollback() {
  start_log rollback
  pi_preflight
  confirm "Roll $PI_HOST back to its previous release?"
  local result=ok version
  run_deploy_sh rollback || result=failed
  verify || result=failed
  version="$(current_release || true)"
  record rollback "$version" "$result" "$(commit_of "$version")"
  [ -z "$version" ] || name_log "rollback-to-$version"
  [ "$result" = ok ] || die "rollback did not end healthy: investigate the Pi before shipping again"
  log "rolled back"
}

cmd_deploy() {
  local out version built commit result=ok started=$SECONDS
  start_log "$([ "$DRY_RUN_SHIP" = 1 ] && echo dry-run || echo deploy)"
  git_gate
  run_checks
  pi_preflight
  if [ "$DRY_RUN_SHIP" = 1 ]; then
    run_deploy_sh --dry-run
    log "dry run done in $((SECONDS - started))s: nothing reserved, uploaded or changed on the Pi"
    return 0
  fi
  confirm "Ship $(git log -1 --format='%h') to $PI_HOST?"
  out="$(mktemp)"
  # deploy.sh's own output, kept apart so the version can be read back once the pipeline has finished writing it
  run_deploy_sh 2>&1 | tee "$out" || result=failed
  version="$(sed -n 's/^== building release \([0-9][0-9]*\)$/\1/p' "$out" | tail -n 1)"
  built="$(sed -n 's/^hud: built \([^ ]*\) from .*/\1/p' "$out" | tail -n 1)"
  [[ "$built" =~ $UTC_RE ]] || built=""
  rm -f "$out"
  commit="$(git rev-parse --short HEAD)"
  [ -z "$version" ] || name_log "release-$version"
  if [ "$result" = ok ]; then
    verify || result=unhealthy
  else
    verify || true
  fi
  record deploy "$version" "$result" "$commit" "$built"
  case "$result" in
    ok) log "shipped release ${version:-?} ($(release_info "$version")) to $PI_HOST in $((SECONDS - started))s" ;;
    unhealthy) die "release ${version:-?} is active but unhealthy: '$0 rollback' if the logs above don't explain it" ;;
    *) die "deploy.sh failed (release ${version:-not reserved}); atlas-release rolls back a failed activation itself: '$0 status' shows what is current" ;;
  esac
}

main() {
  local action=deploy arg
  DRY_RUN_SHIP=0 ASSUME_YES=0 SKIP_CHECKS=0 ALLOW_BRANCH=0
  for arg in "$@"; do
    case "$arg" in
      --dry-run) DRY_RUN_SHIP=1 ;;
      --yes | -y) ASSUME_YES=1 ;;
      --skip-checks) SKIP_CHECKS=1 ;;
      --allow-branch) ALLOW_BRANCH=1 ;;
      status | rollback) action="$arg" ;;
      -h | --help) awk 'NR > 1 && /^set -euo/ { exit } NR > 1' "$0"; exit 0 ;;
      *) die "unknown argument: $arg (see --help)" ;;
    esac
  done
  cd "$repo"
  resolve_target
  case "$action" in
    status) cmd_status ;;
    rollback) cmd_rollback ;;
    deploy) cmd_deploy ;;
  esac
}

# Sourced by the tests (functions only); executed normally otherwise.
if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  main "$@"
fi
