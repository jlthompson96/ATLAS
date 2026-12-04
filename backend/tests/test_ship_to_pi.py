"""deploy/provisioning/ship-to-pi.sh: the one-command ship from the Mac (runbook deploy-mac-to-pi.md). Its functions are
exercised in real bash (the script only defines them when sourced); SSH is replaced by a shell function, and the git
gate runs against a throwaway repository with a local bare remote, so nothing here touches the network or a Pi."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests.test_deploy_structure import DEPLOY

SHIP = DEPLOY / "provisioning" / "ship-to-pi.sh"
REPO = DEPLOY.parent


def bash(
    snippet: str, *, cwd: Path | None = None, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    base = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin",
        "HOME": os.environ.get("HOME", "/"),
        "XDG_STATE_HOME": "/nonexistent/atlas-test-state",  # never the owner's real deploy history
        "TZ": "America/New_York",
    }
    script = f'source "{SHIP}"; {snippet}'
    return subprocess.run(  # noqa: S603  (fixed argv, our own script)
        ["/bin/bash", "-c", script], capture_output=True, text=True, check=False, cwd=cwd, env={**base, **(env or {})}
    )


# --- target file -------------------------------------------------------------------------------------------------


def test_the_target_file_is_gitignored() -> None:
    result = subprocess.run(
        ["git", "check-ignore", "-q", "deploy/provisioning/pi-target.conf.local"],  # noqa: S607
        cwd=REPO,
        check=False,
    )
    assert result.returncode == 0


def test_target_file_accepts_the_two_keys_with_comments_and_quotes(tmp_path: Path) -> None:
    conf = tmp_path / "t.conf"
    conf.write_text('# the Pi\n\nPI_HOST=atlas-pi\nPI_USER="admin"\n', encoding="utf-8")
    result = bash(f'read_target_conf "{conf}"')
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["PI_HOST atlas-pi", "PI_USER admin"]


@pytest.mark.parametrize(
    "line",
    [
        "PI_HOST=$(touch /tmp/x)",
        "PI_HOST=`id`",
        "PI_HOST=a b",
        "PI_HOST=a;id",
        "PI_HOST=-oProxyCommand=id",
        "export PI_HOST=atlas-pi",
        "SSH_OPTS=-o StrictHostKeyChecking=no",
        "PI_HOST=",
    ],
)
def test_target_file_refuses_anything_but_plain_names(tmp_path: Path, line: str) -> None:
    conf = tmp_path / "t.conf"
    conf.write_text(line + "\n", encoding="utf-8")
    result = bash(f'read_target_conf "{conf}"')
    assert result.returncode != 0


def test_environment_wins_over_the_file_and_placeholders_are_refused(tmp_path: Path) -> None:
    conf = tmp_path / "t.conf"
    conf.write_text("PI_HOST=from-file\nPI_USER=fileuser\n", encoding="utf-8")
    both = bash(f'TARGET_CONF="{conf}"; PI_HOST=from-env; resolve_target; echo "$PI_HOST $PI_USER"')
    assert both.returncode == 0, both.stderr
    assert both.stdout.strip() == "from-env fileuser"
    placeholder = bash(f'TARGET_CONF="{tmp_path}/none"; PI_HOST=atlas-pi.example.org PI_USER=admin; resolve_target')
    assert placeholder.returncode != 0 and "placeholder" in placeholder.stderr
    missing = bash(f'TARGET_CONF="{tmp_path}/none"; unset PI_HOST PI_USER; resolve_target')
    assert missing.returncode != 0 and "PI_HOST" in missing.stderr


def test_ssh_is_always_batch_mode_with_strict_host_keys() -> None:
    text = SHIP.read_text(encoding="utf-8")
    assert "ssh_opts=(-o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=10)" in text
    assert "StrictHostKeyChecking=no" not in text and "UserKnownHostsFile" not in text
    assert text.count('ssh "${ssh_opts[@]}"') == 1 and text.count("scp ") == 0  # every remote command goes through pi()


# --- Pi checks ---------------------------------------------------------------------------------------------------


def test_helper_problem_tells_an_old_helper_from_a_denied_sudo() -> None:
    new = bash('helper_problem "#   atlas-release allocate-version   reserve the next numeric release version"')
    assert new.returncode == 0 and new.stdout == ""
    old = bash('PI_USER=admin; helper_problem "#   atlas-release list"')
    assert "predates numbered releases" in old.stdout
    denied = bash('PI_USER=admin; helper_problem "sudo: a password is required"')
    assert "missing or denied" in denied.stdout


def _fake_pi(states: list[str], failed: str = "") -> str:
    joined = "\\n".join(states)
    return (
        'pi() { case "$*" in'
        f" *is-active*) printf '{joined}\\n' ;;"
        f" *--state=failed*) printf '%s' '{failed}' ;;"
        " *list*) echo '7  <- current' ;;"
        " *) : ;; esac; }; "
    )


def _enabled() -> list[str]:
    conf = DEPLOY / "provisioning" / "services.conf"
    return [
        ln.split()[0]
        for ln in conf.read_text().splitlines()
        if ln.strip() and not ln.startswith("#") and ln.split()[1] == "yes"
    ]


def test_verify_passes_when_every_enabled_service_is_active() -> None:
    result = bash(_fake_pi(["active"] * len(_enabled())) + "verify")
    assert result.returncode == 0, result.stderr
    assert "all enabled services are active" in result.stderr


def test_verify_names_an_inactive_service_and_fails() -> None:
    states = ["active"] * len(_enabled())
    states[2] = "activating"
    result = bash(_fake_pi(states) + "verify")
    assert result.returncode != 0
    assert f"FAILED  {_enabled()[2]}: activating" in result.stderr


def test_verify_fails_on_a_failed_atlas_unit() -> None:
    result = bash(_fake_pi(["active"] * len(_enabled()), failed="atlas-backup.service failed") + "verify")
    assert result.returncode != 0
    assert "atlas-backup.service failed" in result.stderr


# --- git gate ----------------------------------------------------------------------------------------------------

GIT_ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.com",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
}


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, env={**os.environ, **GIT_ENV})  # noqa: S603, S607


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """A clone of a local bare repository: main == origin/main, one file under backend/."""
    src = tmp_path / "src"
    (src / "backend").mkdir(parents=True)
    (src / "backend" / "a.py").write_text("a = 1\n", encoding="utf-8")
    git(src, "init", "-q", "-b", "main")
    git(src, "add", ".")
    git(src, "commit", "-q", "-m", "one")
    git(tmp_path, "clone", "-q", "--bare", "src", "origin.git")
    git(tmp_path, "clone", "-q", "origin.git", "work")
    return tmp_path / "work"


def gate(checkout: Path, allow_branch: int = 0) -> subprocess.CompletedProcess[str]:
    return bash(f"ALLOW_BRANCH={allow_branch}; git_gate", cwd=checkout, env=GIT_ENV)


def test_gate_accepts_a_clean_pushed_main(checkout: Path) -> None:
    result = gate(checkout)
    assert result.returncode == 0, result.stderr
    assert "ship    " in result.stderr


def test_gate_refuses_tracked_changes(checkout: Path) -> None:
    (checkout / "backend" / "a.py").write_text("a = 2\n", encoding="utf-8")
    result = gate(checkout, allow_branch=1)
    assert result.returncode != 0 and "uncommitted changes" in result.stderr


def test_gate_refuses_untracked_files_in_the_shipped_trees(checkout: Path) -> None:
    (checkout / "backend" / "new.py").write_text("b = 1\n", encoding="utf-8")
    result = gate(checkout, allow_branch=1)
    assert result.returncode != 0 and "backend/new.py" in result.stderr


def test_gate_refuses_an_unpushed_commit_unless_allowed(checkout: Path) -> None:
    (checkout / "backend" / "a.py").write_text("a = 3\n", encoding="utf-8")
    git(checkout, "commit", "-q", "-am", "local only")
    refused = gate(checkout)
    assert refused.returncode != 0 and "is not origin/main" in refused.stderr
    allowed = gate(checkout, allow_branch=1)
    assert allowed.returncode == 0, allowed.stderr
    assert "--allow-branch" in allowed.stderr


def test_unknown_arguments_are_refused() -> None:
    result = subprocess.run(  # noqa: S603  (fixed argv, our own script)
        ["/bin/bash", str(SHIP), "--force"], capture_output=True, text=True, check=False, cwd=REPO
    )
    assert result.returncode != 0 and "unknown argument" in result.stderr


def test_verify_fails_when_the_pi_does_not_answer() -> None:
    result = bash("pi() { return 255; }; verify")
    assert result.returncode != 0
    assert "no state from the Pi for" in result.stderr or "FAILED" in result.stderr


# --- release labels and history -------------------------------------------------------------------------------------

HISTORY_LINES = (
    "2026-12-04T18:28:07Z\tdeploy\t1\t174b9df\tatlas-pi\tok\n"  # written before the build-time column
    "2026-12-04T18:37:10Z\tdeploy\t2\t286e8a2\tatlas-pi\tok\t2026-12-04T18:35:02Z\n"
    "2026-12-04T19:00:00Z\tdeploy\t2\tdeadbee\tother-pi\tok\t2026-12-04T18:59:00Z\n"  # another host's release 2
)


def test_local_time_shows_utc_in_the_local_time_zone() -> None:
    result = bash('local_time 2026-12-04T18:45:00Z; local_time 2026-12-05T02:30:00Z; local_time "not a time"')
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["Dec 4, 2026 1:45 PM", "Dec 4, 2026 9:30 PM", "not a time"]


def test_release_numbers_are_labelled_from_this_hosts_history(tmp_path: Path) -> None:
    history = tmp_path / "history.tsv"
    history.write_text(HISTORY_LINES, encoding="utf-8")
    listing = tmp_path / "list.txt"
    listing.write_text("2  <- current\n1  (previous)\n20261204T173119Z-c631b44e690a\n9\n", encoding="utf-8")
    result = bash(f'HISTORY="{history}"; PI_HOST=atlas-pi; annotate_releases <"{listing}"')
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "  2    Dec 4, 2026 1:35 PM · 286e8a2  <- current",  # the HUD build time, not the record time
        "  1    Dec 4, 2026 1:28 PM · 174b9df  (previous)",  # no build time recorded: the record time
        "  20261204T173119Z-c631b44e690a",
        "  9",  # not deployed from this Mac
    ]


def test_a_rollback_records_the_commit_of_the_release_it_returned_to(tmp_path: Path) -> None:
    history = tmp_path / "history.tsv"
    history.write_text(HISTORY_LINES, encoding="utf-8")
    result = bash(f'HISTORY="{history}"; PI_HOST=atlas-pi; record rollback 1 ok "$(commit_of 1)"; tail -n 1 "$HISTORY"')
    assert result.returncode == 0, result.stderr
    fields = result.stdout.strip().split("\t")
    assert fields[1:] == ["rollback", "1", "174b9df", "atlas-pi", "ok", "-"]


def test_deploy_reports_the_hud_build_time_that_ship_to_pi_reads_back() -> None:
    deploy = (DEPLOY / "provisioning" / "deploy.sh").read_text(encoding="utf-8")
    ship = SHIP.read_text(encoding="utf-8")
    assert 'log "hud: built $built from commit $commit"' in deploy
    assert r"s/^hud: built \([^ ]*\) from .*/\1/p" in ship
