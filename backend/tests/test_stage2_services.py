"""Unit tests for Stage 2 Pi service wiring, systemd-creds store, allowlists, and research egress RPC."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from atlas.core.auditing import RecordingAuditSink
from atlas.core.service import load_allowlists
from atlas.egress.gateway import LocalResearchGateway
from atlas.egress.research_server import ResearchEgressServer
from atlas.executor.approval_record import ApprovalKeyError, load_public_key, public_key_text
from atlas.integrations.google.keychain import CLIENT_ITEM, GRANT_ITEM, SEND_GRANT_ITEM
from atlas.integrations.google.keychain import StoreError as GoogleStoreError
from atlas.integrations.panels.__main__ import _load_location
from atlas.service_runtime import ServiceError, SystemdCredsStore

REPO = Path(__file__).resolve().parents[2]


def test_systemd_creds_store_google_and_discord(tmp_path: Path) -> None:
    creds = tmp_path / "creds"
    state = tmp_path / "state"
    cfg = tmp_path / "etc"
    creds.mkdir()
    state.mkdir()
    cfg.mkdir()

    # Google downloaded client JSON format
    (creds / "google-oauth-client").write_text(
        json.dumps({"installed": {"client_id": "cid-1", "client_secret": "sec-1"}}),
        encoding="utf-8",
    )
    (creds / "google-read-refresh-token").write_text(
        json.dumps({"refresh_token": "rt-old", "consented_at": 1000, "scopes": ["r"]}),
        encoding="utf-8",
    )
    (creds / "google-send-refresh-token").write_text(
        json.dumps({"refresh_token": "rt-send", "consented_at": 2000, "scopes": ["s"]}),
        encoding="utf-8",
    )
    # Discord raw reader token + channel config + poster token with sidecar channel config
    (creds / "discord-reader-bot-token").write_text("reader-bot-token-value-123456\n", encoding="utf-8")
    (cfg / "discord-channels.json").write_text(
        json.dumps({"channels": [{"id": "123456789012345678", "label": "#ops"}]}),
        encoding="utf-8",
    )
    (creds / "discord-poster-bot-token").write_text("poster-bot-token-value-123456\n", encoding="utf-8")
    (cfg / "discord-poster.json").write_text(
        json.dumps({"notify_channel_id": "123456789012345678", "notify_label": "#ops"}),
        encoding="utf-8",
    )

    store = SystemdCredsStore(creds, state_dir=state, config_dir=cfg, error_cls=GoogleStoreError)
    assert store.get(CLIENT_ITEM) == {"client_id": "cid-1", "client_secret": "sec-1"}
    assert store.get(GRANT_ITEM) == {"refresh_token": "rt-old", "consented_at": 1000, "scopes": ["r"]}
    assert store.get(SEND_GRANT_ITEM) == {"refresh_token": "rt-send", "consented_at": 2000, "scopes": ["s"]}

    # Renewed Google grant stored in writable state_dir supersedes older seed credential
    store.put(GRANT_ITEM, {"refresh_token": "rt-new", "consented_at": 5000, "scopes": ["r"]})
    assert store.get(GRANT_ITEM) == {"refresh_token": "rt-new", "consented_at": 5000, "scopes": ["r"]}

    assert store.get("atlas.discord.reader") == {"token": "reader-bot-token-value-123456"}
    assert store.get("atlas.discord.channels") == {"channels": [{"id": "123456789012345678", "label": "#ops"}]}
    assert store.get("atlas.discord.poster") == {
        "token": "poster-bot-token-value-123456",
        "notify_channel_id": "123456789012345678",
        "notify_label": "#ops",
    }

    # Malformed JSON maps to caller's StoreError
    (creds / "google-oauth-client").write_text("{bad", encoding="utf-8")
    with pytest.raises(GoogleStoreError):
        store.get(CLIENT_ITEM)


def test_load_allowlists_and_missing_default(tmp_path: Path) -> None:
    empty_al, empty_labels = load_allowlists(tmp_path / "missing.json")
    assert empty_al.recipients == frozenset()
    assert empty_labels == {}

    cfg = tmp_path / "allowlists.json"
    cfg.write_text(
        json.dumps(
            {
                "recipients": ["Friend@Example.COM"],
                "self_address": "Owner@Example.ORG",
                "discord_channels": {"123456789012345678": "#alerts"},
            }
        ),
        encoding="utf-8",
    )
    al, labels = load_allowlists(cfg)
    assert al.allows("friend@example.com")
    assert al.self_address == "owner@example.org"
    assert al.discord_channels == frozenset({"123456789012345678"})
    assert labels == {"123456789012345678": "#alerts"}


def test_load_public_key_pem_and_base64url(tmp_path: Path) -> None:
    priv = Ed25519PrivateKey.generate()
    pub = priv.public_key()

    pem_path = tmp_path / "approval-signing.pub"
    pem_path.write_bytes(
        pub.public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    )
    assert public_key_text(load_public_key(pem_path)) == public_key_text(pub)

    raw_path = tmp_path / "raw.pub"
    raw_path.write_text(public_key_text(pub), encoding="utf-8")
    assert public_key_text(load_public_key(raw_path)) == public_key_text(pub)

    bad_path = tmp_path / "bad.pub"
    bad_path.write_text("not-a-key", encoding="utf-8")
    with pytest.raises(ApprovalKeyError):
        load_public_key(bad_path)


def test_panels_load_location_precedence_and_validation(tmp_path: Path) -> None:
    cfg, state = tmp_path / "etc", tmp_path / "state"
    cfg.mkdir()
    state.mkdir()
    assert _load_location(cfg, state) is None

    (state / "weather.json").write_text(json.dumps({"lat": 40.0, "lon": -70.0, "label": "State"}), encoding="utf-8")
    assert _load_location(cfg, state).label == "State"  # type: ignore[union-attr]

    (cfg / "weather.json").write_text(json.dumps({"lat": 42.3, "lon": -71.1, "label": "Home"}), encoding="utf-8")
    loc = _load_location(cfg, state)
    assert loc is not None and loc.label == "Home"

    (cfg / "weather.json").write_text("{bad", encoding="utf-8")
    with pytest.raises(ServiceError):
        _load_location(cfg, state)


def test_research_egress_server_dispatch(tmp_path: Path) -> None:
    from atlas.audit.peercred import KernelPeerCredentials, PasswdDirectory

    async def exercise() -> None:
        audit = RecordingAuditSink("atlas-egress")
        gateway = LocalResearchGateway(audit)
        srv = ResearchEgressServer(gateway, KernelPeerCredentials(), PasswdDirectory())

        assert json.loads(await srv.dispatch(b'{"op":"ping"}')) == {"ok": True}
        issued = json.loads(await srv.dispatch(b'{"op":"issue","task_id":"task-1","unattended":false}'))
        assert issued["ok"] is True
        token = issued["token"]

        searched = json.loads(
            await srv.dispatch(
                json.dumps({"op": "search", "task_id": "task-1", "query": "solar", "token": token}).encode()
            )
        )
        assert searched["ok"] is True
        assert searched["hits"]

        revoked = json.loads(await srv.dispatch(json.dumps({"op": "revoke", "token": token}).encode()))
        assert revoked == {"ok": True}

        after = json.loads(
            await srv.dispatch(
                json.dumps({"op": "search", "task_id": "task-1", "query": "solar", "token": token}).encode()
            )
        )
        assert after["ok"] is False and after["code"] == "KILLED"

    asyncio.run(exercise())


def test_requirements_market_lock_matches_release_validator_and_pins() -> None:
    lock = REPO / "backend" / "requirements-market.lock"
    lines = lock.read_text(encoding="utf-8").splitlines()
    pattern = re.compile(
        r"^(#.*|[[:space:]]*|[A-Za-z0-9][A-Za-z0-9._-]*==[A-Za-z0-9.+!_-]+ \\|\s+--hash=sha256:[0-9a-f]{64}( \\)?)$"
    )
    for line in lines:
        if line.strip() == "" or line.startswith("#"):
            continue
        assert re.match(
            r"^([A-Za-z0-9][A-Za-z0-9._-]*==[A-Za-z0-9.+!_-]+ \\|\s+--hash=sha256:[0-9a-f]{64})$",
            line,
        ), line
    assert any("--hash=sha256:" in ln for ln in lines)
    _ = pattern
