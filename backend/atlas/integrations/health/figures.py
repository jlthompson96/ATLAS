"""Fetch and normalize daily Withings / Oura / Hevy summaries for ``health.figures``."""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Any, Final

log = logging.getLogger("atlas.health.figures")

WITHINGS_HOST: Final = "wbsapi.withings.net"
OURA_HOST: Final = "api.ouraring.com"
HEVY_HOST: Final = "api.hevyapp.com"
ALLOWED_HOSTS: Final = frozenset({WITHINGS_HOST, OURA_HOST, HEVY_HOST})
MAX_BYTES: Final = 256 * 1024
UA: Final = "atlas-health/1.0"


def _https_get(url: str, headers: dict[str, str], timeout: float = 20.0) -> bytes:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS or parsed.port is not None:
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
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS or parsed.port is not None:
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
    # The newest weight (type 1) and the day it was measured; never raw provider blobs. The order of measuregrps
    # isn't relied on: the group with the latest date wins.
    out: dict[str, Any] = {"source": "withings"}
    groups = inner.get("measuregrps")
    best: tuple[int, float] | None = None
    if isinstance(groups, list):
        for grp in groups[:500]:
            if not isinstance(grp, dict):
                continue
            date, measures = grp.get("date"), grp.get("measures")
            if not isinstance(date, int) or isinstance(date, bool) or not isinstance(measures, list):
                continue
            for m in measures:
                if not isinstance(m, dict) or m.get("type") != 1:
                    continue
                value, unit = m.get("value"), m.get("unit")
                if isinstance(value, int) and isinstance(unit, int) and -6 <= unit <= 0:
                    kg = round(value * (10**unit), 2)  # value * 10^unit kg
                    if 0 < kg < 1000 and (best is None or date > best[0]):
                        best = (date, kg)
    if best is not None:
        out["weight_kg"] = best[1]
        day = _local_day(best[0])
        if day is not None:
            out["weight_day"] = day
    return out


def _local_day(epoch_s: int) -> str | None:
    """The calendar day of a Unix time in the Pi's own time zone (the owner's), as YYYY-MM-DD."""
    try:
        return datetime.fromtimestamp(epoch_s).astimezone().date().isoformat()
    except (OverflowError, OSError, ValueError):
        return None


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


def fetch_hevy_last_workout(api_key: str) -> dict[str, Any]:
    """Last workout summary only (title, day, counts). Never includes set lists or notes."""
    try:
        body = _https_get(
            f"https://{HEVY_HOST}/v1/workouts?page=1&pageSize=1",
            {"api-key": api_key, "Accept": "application/json"},
        )
        doc = json.loads(body.decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError, urllib.error.URLError):
        log.warning("hevy workouts fetch failed")
        return {}
    if not isinstance(doc, dict):
        return {}
    workouts = doc.get("workouts")
    if not isinstance(workouts, list) or not workouts or not isinstance(workouts[0], dict):
        return {"source": "hevy"}
    w = workouts[0]
    out: dict[str, Any] = {"source": "hevy"}
    title = w.get("title")
    if isinstance(title, str) and title.strip() and len(title) <= 80:
        out["last_title"] = title.strip()[:80]
    start = w.get("start_time")
    if isinstance(start, str) and len(start) >= 10:
        # The day in the Pi's time zone: an evening workout's UTC date is often tomorrow. Date only, no timestamp.
        try:
            out["last_day"] = datetime.fromisoformat(start.replace("Z", "+00:00")).astimezone().date().isoformat()
        except ValueError:
            out["last_day"] = start[:10]
    exercises = w.get("exercises")
    if isinstance(exercises, list):
        out["exercise_count"] = min(len(exercises), 200)
        sets = 0
        for ex in exercises[:50]:
            if not isinstance(ex, dict):
                continue
            ex_sets = ex.get("sets")
            if isinstance(ex_sets, list):
                sets += len(ex_sets)
        out["set_count"] = min(sets, 2000)
    start_s, end_s = w.get("start_time"), w.get("end_time")
    if isinstance(start_s, str) and isinstance(end_s, str) and len(start_s) >= 19 and len(end_s) >= 19:
        try:
            t0 = datetime.fromisoformat(start_s.replace("Z", "+00:00"))
            t1 = datetime.fromisoformat(end_s.replace("Z", "+00:00"))
            secs = int((t1 - t0).total_seconds())
            if 0 < secs < 86_400:
                out["duration_min"] = secs // 60
        except ValueError:
            pass
    return out


def exchange_withings_code(client_id: str, client_secret: str, code: str, redirect_uri: str) -> dict[str, str]:
    body = _https_post_form(
        f"https://{WITHINGS_HOST}/v2/oauth2",
        {
            "action": "requesttoken",
            "grant_type": "authorization_code",
            "client_id": client_id,
            "client_secret": client_secret,
            "code": code,
            "redirect_uri": redirect_uri,
        },
    )
    doc = json.loads(body.decode("utf-8"))
    if not isinstance(doc, dict) or doc.get("status") != 0:
        raise OSError("withings code exchange refused")
    inner = doc.get("body")
    if not isinstance(inner, dict):
        raise OSError("withings exchange shape")
    access = inner.get("access_token")
    refresh = inner.get("refresh_token")
    if not isinstance(access, str) or not isinstance(refresh, str):
        raise OSError("withings tokens missing")
    return {"access_token": access, "refresh_token": refresh}


def exchange_oura_code(client_id: str, client_secret: str, code: str, redirect_uri: str) -> dict[str, str]:
    body = _https_post_form(
        f"https://{OURA_HOST}/oauth/token",
        {
            "grant_type": "authorization_code",
            "client_id": client_id,
            "client_secret": client_secret,
            "code": code,
            "redirect_uri": redirect_uri,
        },
    )
    doc = json.loads(body.decode("utf-8"))
    if not isinstance(doc, dict):
        raise OSError("oura exchange shape")
    access = doc.get("access_token")
    refresh = doc.get("refresh_token")
    if not isinstance(access, str) or not isinstance(refresh, str):
        raise OSError("oura tokens missing")
    return {"access_token": access, "refresh_token": refresh}


def withings_consent_url(client_id: str, redirect_uri: str, state: str) -> str:
    q = urllib.parse.urlencode(
        {
            "response_type": "code",
            "client_id": client_id,
            "state": state,
            "scope": "user.metrics,user.activity",
            "redirect_uri": redirect_uri,
        }
    )
    return f"https://account.withings.com/oauth2_user/authorize2?{q}"


def oura_consent_url(client_id: str, redirect_uri: str, state: str) -> str:
    q = urllib.parse.urlencode(
        {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "scope": "daily",
            "state": state,
        }
    )
    return f"https://cloud.ouraring.com/oauth/authorize?{q}"
