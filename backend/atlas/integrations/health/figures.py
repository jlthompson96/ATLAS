"""Fetch and normalize daily Withings / Oura summaries for ``health.figures``."""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Final

log = logging.getLogger("atlas.health.figures")

WITHINGS_HOST: Final = "wbsapi.withings.net"
OURA_HOST: Final = "api.ouraring.com"
MAX_BYTES: Final = 256 * 1024
UA: Final = "atlas-health/1.0"


def _https_get(url: str, headers: dict[str, str], timeout: float = 20.0) -> bytes:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname not in {WITHINGS_HOST, OURA_HOST} or parsed.port is not None:
        raise ValueError("host not allowlisted")
    opener = urllib.request.build_opener()
    req = urllib.request.Request(url, headers={**headers, "User-Agent": UA})  # noqa: S310
    with opener.open(req, timeout=timeout) as resp:
        if resp.status != 200:
            raise OSError(f"HTTP {resp.status}")
        body = bytes(resp.read(MAX_BYTES + 1))
    if len(body) > MAX_BYTES:
        raise OSError("response too large")
    return body


def _https_post_form(url: str, fields: dict[str, str], headers: dict[str, str] | None = None) -> bytes:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname not in {WITHINGS_HOST, OURA_HOST} or parsed.port is not None:
        raise ValueError("host not allowlisted")
    data = urllib.parse.urlencode(fields).encode("utf-8")
    opener = urllib.request.build_opener()
    hdrs = {"User-Agent": UA, "Content-Type": "application/x-www-form-urlencoded", **(headers or {})}
    req = urllib.request.Request(url, data=data, headers=hdrs, method="POST")  # noqa: S310
    with opener.open(req, timeout=20.0) as resp:
        if resp.status != 200:
            raise OSError(f"HTTP {resp.status}")
        body = bytes(resp.read(MAX_BYTES + 1))
    if len(body) > MAX_BYTES:
        raise OSError("response too large")
    return body


def refresh_withings_token(client_id: str, client_secret: str, refresh_token: str) -> dict[str, str]:
    body = _https_post_form(
        f"https://{WITHINGS_HOST}/v2/oauth2",
        {
            "action": "requesttoken",
            "grant_type": "refresh_token",
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
        },
    )
    doc = json.loads(body.decode("utf-8"))
    if not isinstance(doc, dict) or doc.get("status") != 0:
        raise OSError("withings refresh refused")
    inner = doc.get("body")
    if not isinstance(inner, dict):
        raise OSError("withings refresh shape")
    access = inner.get("access_token")
    refresh = inner.get("refresh_token")
    if not isinstance(access, str) or not isinstance(refresh, str):
        raise OSError("withings tokens missing")
    return {"access_token": access, "refresh_token": refresh}


def refresh_oura_token(client_id: str, client_secret: str, refresh_token: str) -> dict[str, str]:
    body = _https_post_form(
        f"https://{OURA_HOST}/oauth/token",
        {
            "grant_type": "refresh_token",
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
        },
    )
    doc = json.loads(body.decode("utf-8"))
    if not isinstance(doc, dict):
        raise OSError("oura refresh shape")
    access = doc.get("access_token")
    refresh = doc.get("refresh_token")
    if not isinstance(access, str) or not isinstance(refresh, str):
        raise OSError("oura tokens missing")
    return {"access_token": access, "refresh_token": refresh}


def fetch_withings_daily(access_token: str) -> dict[str, Any]:
    """Best-effort daily measures; empty dict if the API returns nothing usable."""
    try:
        body = _https_post_form(
            f"https://{WITHINGS_HOST}/measure",
            {"action": "getmeas", "meastypes": "1,5,8", "category": "1"},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        doc = json.loads(body.decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError, urllib.error.URLError):
        log.warning("withings measure fetch failed")
        return {}
    if not isinstance(doc, dict) or doc.get("status") != 0:
        return {}
    inner = doc.get("body")
    if not isinstance(inner, dict):
        return {}
    # Prefer last weight (type 1) if present; never include raw provider blobs.
    out: dict[str, Any] = {"source": "withings"}
    groups = inner.get("measuregrps")
    if isinstance(groups, list) and groups:
        out["measure_groups"] = min(len(groups), 30)
        for grp in groups[:5]:
            if not isinstance(grp, dict):
                continue
            measures = grp.get("measures")
            if not isinstance(measures, list):
                continue
            for m in measures:
                if not isinstance(m, dict):
                    continue
                if m.get("type") == 1 and isinstance(m.get("value"), int) and isinstance(m.get("unit"), int):
                    # value * 10^unit kg
                    out["weight_kg"] = round(m["value"] * (10 ** m["unit"]), 2)
                    return out
    return out


def fetch_oura_daily(access_token: str) -> dict[str, Any]:
    out: dict[str, Any] = {"source": "oura"}
    for path, key in (
        ("/v2/usercollection/daily_sleep", "sleep"),
        ("/v2/usercollection/daily_readiness", "readiness"),
        ("/v2/usercollection/daily_activity", "activity"),
    ):
        try:
            body = _https_get(
                f"https://{OURA_HOST}{path}?size=1",
                {"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
            )
            doc = json.loads(body.decode("utf-8"))
        except (OSError, UnicodeDecodeError, ValueError, urllib.error.URLError):
            log.warning("oura %s fetch failed", key)
            continue
        if not isinstance(doc, dict):
            continue
        data = doc.get("data")
        if not isinstance(data, list) or not data or not isinstance(data[0], dict):
            continue
        row = data[0]
        score = row.get("score")
        if isinstance(score, int) and 0 <= score <= 100:
            out[f"{key}_score"] = score
        day = row.get("day")
        if isinstance(day, str) and len(day) <= 16:
            out[f"{key}_day"] = day
    return out
