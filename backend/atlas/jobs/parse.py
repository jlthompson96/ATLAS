"""Deterministic parsing of job requests from Joey's own words.

The grammar is the whole utterance after a polite lead-in is stripped. The stored prompt is a
slice of what he said. Nothing here reads tool output, mail, Discord, calendar, or research.
The model is only a fallback (``parse_model_json``), and code still validates that JSON.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, Final, Literal

from atlas.jobs.schedule import (
    DEFAULT_HOUR,
    WEEKDAYS,
    Recurrence,
    at_local,
    local_now,
    next_run_at,
    to_ms,
)
from atlas.tickers import MAX_TICKERS, valid_ticker

Kind = Literal["reminder", "briefing", "news"]

MAX_PROMPT: Final = 300
MIN_PROMPT: Final = 2

_LEAD: Final = re.compile(
    r"^(?:(?:hey|ok|okay)\s+)?(?:atlas\s+)?(?:(?:please|could you|can you|would you)\s+)*",
    re.IGNORECASE,
)
_TRAIL: Final = re.compile(r"[\s.!?]+$")
_LOOKS: Final = re.compile(
    r"\b(?:remind me\s+(?:on\s+)?(?:today|tonight|this evening|tomorrow|monday|tuesday|wednesday|thursday|friday|saturday|sunday|at\s+\d)|"
    r"every weekday|every day|every monday|every tuesday|every wednesday|"
    r"every thursday|every friday|every saturday|every sunday|give me a briefing)\b",
    re.IGNORECASE,
)
_REMIND: Final = re.compile(
    r"^remind me\s+(?:to\s+)?(?P<body>.+)$",
    re.IGNORECASE,
)
_BRIEF: Final = re.compile(
    r"^(?:every\s+(?P<rec>weekday|day|monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
    r"(?:\s+at\s+(?P<time>\d{1,2}(?::\d{2})?\s*(?:[ap]\.?m\.?)?))?"
    r"\s*[,:]?\s*(?:give me a briefing|brief me|a briefing)(?:\s+(?:on|about)\s+(?P<topic>.+))?)$",
    re.IGNORECASE,
)
# "create a job to ...", "schedule a briefing every ...", "set up a reminder". The noun must end the phrase or lead
# into the request, so "create a job description" is not one.
_CREATE: Final = re.compile(
    r"^(?:how\s+(?:do|can|would)\s+i\s+)?(?:create|make|add|set\s+up|set|schedule|start)\s+(?:me\s+)?"
    r"(?:(?:a|an|another|some)\s+)?(?:new\s+)?(?:scheduled\s+)?(?P<noun>job|reminder|briefing)s?"
    r"(?=$|[\s]*[,:]|\s+(?:to|that|every|at|on|about|today|tomorrow)\b"
    r"|\s+for\s+(?:me|today|tomorrow|every|(?:mon|tues|wednes|thurs|fri|satur|sun)day)\b)",
    re.IGNORECASE,
)
_CREATE_LINK: Final = re.compile(r"^\s*[,:]?\s*(?:for\s+me\b\s*)?(?:(?:to|that|for)\s+)?", re.IGNORECASE)
_EVERY: Final = (
    r"every\s+(?P<rec>weekday|day|monday|tuesday|wednesday|thursday|friday|saturday|sunday|morning|evening|night)"
    r"(?:\s+(?P<part>morning|evening|night))?"
    r"(?:\s+at\s+(?P<time>\d{1,2}(?::\d{2})?\s*(?:[ap]\.?m\.?)?))?"
)
_TASK: Final = r"(?P<task>(?:(?:tell|give|show|read)\s+me|brief\s+me|a\s+briefing)\b.*?)"
_EVERY_FIRST: Final = re.compile(rf"^{_EVERY}\s*[,:]?\s+{_TASK}$", re.IGNORECASE)
_EVERY_LAST: Final = re.compile(rf"^{_TASK}\s*,?\s+{_EVERY}$", re.IGNORECASE)
_BRIEFING_TASK: Final = re.compile(
    r"^(?:give me a briefing|brief me|a briefing)(?:\s+(?:on|about)\s+(?P<topic>.+))?$", re.IGNORECASE
)
# Repeating reminders. "to" (or "about") is required: "remind me what we do every day" is recall, not a job.
_LINK: Final = r"(?:to|that|about|of)\s+"
_REMIND_EVERY: Final = re.compile(
    rf"^remind\s+me\s+(?:at\s+(?P<early>\d{{1,2}}(?::\d{{2}})?\s*(?:[ap]\.?m\.?)?)\s+)?{_EVERY}\s*,?\s+{_LINK}(?P<task>.+)$",
    re.IGNORECASE,
)
_EVERY_REMIND: Final = re.compile(rf"^{_EVERY}\s*,?\s+remind\s+me\s+{_LINK}(?P<task>.+)$", re.IGNORECASE)
_REMIND_LAST: Final = re.compile(
    rf"^remind\s+me\s+(?:at\s+(?P<early>\d{{1,2}}(?::\d{{2}})?\s*(?:[ap]\.?m\.?)?)\s+)?{_LINK}(?P<task>.+?)\s*,?\s+{_EVERY}$",
    re.IGNORECASE,
)
# One-off reminders with the day before or after the task.
_ONCE: Final = (
    r"(?:at\s+(?P<early>\d{1,2}(?::\d{2})?\s*(?:[ap]\.?m\.?)?)\s+)?(?:(?:on|this)\s+)?"
    r"(?P<day>today|tonight|this\s+evening|tomorrow|monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
    r"(?:\s+(?P<part>morning|evening|night))?"
    r"(?:\s+at\s+(?P<time>\d{1,2}(?::\d{2})?\s*(?:[ap]\.?m\.?)?))?"
)
_REMIND_ONCE: Final = re.compile(rf"^remind\s+me\s+{_ONCE}\s*,?\s+{_LINK}(?P<task>.+)$", re.IGNORECASE)
_ONCE_LAST: Final = re.compile(rf"^remind\s+me\s+to\s+(?P<task>.+?)\s*,?\s+{_ONCE}$", re.IGNORECASE)
# The day belongs to the task, or means another date: "pay rent by Friday", "call mom next Friday", "the day after
# tomorrow", "in two weeks on Friday".
_NOT_THE_DAY: Final = re.compile(
    r"\b(?:for|by|before|until|till|since|from|after|about|of|to|with|between|and|or|than|through|"
    r"next|last|every|each|the|a|black|good|weeks?|months?)$",
    re.IGNORECASE,
)
_TIME_THEN_DAY: Final = re.compile(
    r"^remind\s+me\s+at\s+(?P<early>\d{1,2}(?::\d{2})?\s*(?:[ap]\.?m\.?)?)\s+to\s+(?P<task>.+?)\s*,?\s+"
    r"(?P<day>today|tonight|this\s+evening|tomorrow)$",
    re.IGNORECASE,
)
# Only a time at the end. Refused when the task names a date or a repeat this grammar did not read, because "at 9"
# belongs to that: "pay the rent on the 5th at 9", "call mom in two weeks at 9".
_TIME_LAST: Final = re.compile(
    r"^remind\s+me\s+to\s+(?P<task>.+?)\s*,?\s+at\s+(?P<time>\d{1,2}(?::\d{2})?\s*(?:[ap]\.?m\.?)?)$", re.IGNORECASE
)
_SOME_DATE: Final = re.compile(
    r"\b(?:\d+(?:st|nd|rd|th)|\d+/\d+|(?:mon|tues|wednes|thurs|fri|satur|sun)days?|today|tonight|tomorrow|"
    r"mornings?|afternoons?|evenings?|nights?|weekdays?|weekends?|(?:day|week|month|year)s?|hours?|minutes?|"
    r"daily|nightly|weekly|monthly|yearly|every|each|next|"
    r"(?:first|second|third|fourth|fifth|last)\s+of|christmas|easter|thanksgiving|"
    r"jan(?:uary)?|feb(?:ruary)?|march|april|may|june|july|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|"
    r"nov(?:ember)?|dec(?:ember)?)\b",
    re.IGNORECASE,
)
_TODAY_PART: Final = {"tonight": "night", "this evening": "evening"}
_BARE_HOUR: Final = re.compile(r"^[1-9]\d?(?::\d{2})?$")  # no am or pm, and not written as 03:00
# A schedule with work no job can do. Jobs have no news source, no portfolio, and cannot send anything by themselves.
_ANY_EVERY: Final = re.compile(
    r"\bevery\s+(?:weekday|day|monday|tuesday|wednesday|thursday|friday|saturday|sunday|morning|evening|night)\b"
    r"(?:\s+(?:morning|evening|night)\b)?",
    re.IGNORECASE,
)
_EVERY_ENDS: Final = re.compile(_ANY_EVERY.pattern + r"$", re.IGNORECASE)
_AT_TIME: Final = re.compile(r"\bat\s+\d{1,2}(?::\d{2})?\s*(?:[ap]\.?m\b\.?)?", re.IGNORECASE)
_ACTION: Final = re.compile(
    r"^(?:post|send|e-?mail|message|dm|publish|share|forward|reply|tweet|buy|sell|order|play|run|turn)\b", re.IGNORECASE
)
_SPOKEN_TASK: Final = re.compile(r"^(?:(?:tell|give|show|read|brief|remind)\s+me|a\s+briefing)\b", re.IGNORECASE)
_NO_SOURCE: Final = re.compile(
    r"\b(?:news|headlines|my\s+(?:stocks?|shares|portfolio|investments|holdings))\b", re.IGNORECASE
)
# "post news about AAPL and MSFT to Discord", with Discord before or after the tickers.
_NEWS_WORDS: Final = (
    r"(?:post|send|share|put)\s+(?:me\s+)?(?:(?:the|some|any|a)\s+)?(?:(?:latest|recent|daily|new|top)\s+)?"
    r"(?:(?:stock|stocks|market)\s+)?(?:news|headlines)(?:\s+(?:update|updates|summary|stories))?"
)
_NEWS_TO: Final = r"\s*,?\s+(?:to|in|on)\s+(?:(?:my|the)\s+)?discord(?:\s+(?:channel|server))?"
_NEWS_ABOUT: Final = r"\s+(?:about|on|for|regarding|of)\s+(?P<tickers>.+?)"
_NEWS: Final = (
    re.compile(rf"^{_NEWS_WORDS}{_NEWS_ABOUT}{_NEWS_TO}$", re.IGNORECASE),
    re.compile(rf"^{_NEWS_WORDS}{_NEWS_TO}{_NEWS_ABOUT}$", re.IGNORECASE),
)
_MY_STOCKS: Final = re.compile(
    r"^(?:(?:my|the|these)\s+)?(?:stocks?|tickers?|symbols?|shares)\b\s*[:,]?\s*", re.IGNORECASE
)
_NEWS_JOB: Final = re.compile(r"\b(?:news|headlines)\b", re.IGNORECASE)
_EVERY_NEWS: Final = re.compile(
    rf"^{_EVERY}\s*[,:]?\s+(?:to\s+)?(?P<task>.+?)(?:\s*,?\s+at\s+(?P<early>\d{{1,2}}(?::\d{{2}})?\s*(?:[ap]\.?m\.?)?))?$",
    re.IGNORECASE,
)
_NEWS_EVERY: Final = re.compile(rf"^(?P<task>.+?)\s*,?\s+{_EVERY}$", re.IGNORECASE)
_NEWS_AT_EVERY: Final = re.compile(
    rf"^(?P<task>.+?)\s*,?\s+at\s+(?P<early>\d{{1,2}}(?::\d{{2}})?\s*(?:[ap]\.?m\.?)?)\s+{_EVERY}$", re.IGNORECASE
)
_OTHER_REPEAT: Final = re.compile(
    r"\bevery\s+(?:other|second|third|few|\d+|minute|hour|week|weekend|month|quarter|year)\b", re.IGNORECASE
)
_PART_HOUR: Final = {"morning": 8, "evening": 18, "night": 21}
_WHEN: Final = re.compile(
    r"^(?:(?P<day>today|tomorrow|monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
    r"(?:\s+at\s+(?P<time1>\d{1,2}(?::\d{2})?\s*(?:[ap]\.?m\.?)?))?"
    r"|at\s+(?P<time2>\d{1,2}(?::\d{2})?\s*(?:[ap]\.?m\.?)?))"
    r"(?:\s+to\s+|\s+)(?P<text>.+)$",
    re.IGNORECASE,
)
_TIME: Final = re.compile(
    r"^(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<ampm>[ap]\.?m\.?)?$",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class JobDraft:
    kind: Kind
    title: str
    prompt: str
    recurrence: Recurrence
    hour: int
    minute: int
    weekday: int | None
    next_run_at_ms: int
    needs_model: bool
    source_text: str
    tickers: tuple[str, ...] = ()


def _body(text: str) -> str:
    return _LEAD.sub("", " ".join(text.split())).strip()


def looks_like_job(text: str) -> bool:
    if not text or len(text) > 2000 or "$" in text:
        return False
    return _LOOKS.search(_body(text)) is not None


def asks_for_a_job(text: str) -> bool:
    """An explicit "create a job/reminder/briefing", with or without the details."""
    if not text or len(text) > 2000 or "$" in text:
        return False
    return _CREATE.match(_TRAIL.sub("", _body(text))) is not None


def asks_for_an_impossible_job(text: str) -> bool:
    """A schedule and a task are both there, but no job can do the task ("every morning post the news to Discord").

    Without this the model answers, and it has invented reasons. A research schedule is left alone: that is a
    separate approval the planner can propose.
    """
    if not text or len(text) > 2000 or "$" in text:
        return False
    body = _TRAIL.sub("", _body(text)).strip()
    if _ANY_EVERY.search(body) is None or re.search(r"\bresearch\b", body, re.IGNORECASE):
        return False
    create = _CREATE.match(body)
    if create is not None:
        if create.group("noun").casefold() == "reminder":
            return False
        body = body[create.end() :]
    elif _ANY_EVERY.match(body) is None and _EVERY_ENDS.search(_AT_TIME.sub("", body).strip(" ,")) is None:
        return False  # the schedule must open or close the request: "post what we do every day in the chat" does not
    task = " ".join(_AT_TIME.sub(" ", _ANY_EVERY.sub(" ", body)).split())
    task = re.sub(r"^(?:[\s,:]|(?:for\s+me|to|that|please)\b)+", "", task, flags=re.IGNORECASE).strip(" ,")
    if _SPOKEN_TASK.match(task):
        return not task.casefold().startswith("remind") and _NO_SOURCE.search(task) is not None
    if _ACTION.match(task):
        return True
    return create is not None and create.group("noun").casefold() == "job" and len(task.split()) >= 2


def news_tickers(task: str) -> tuple[str, ...] | None:
    """The tickers in "post news about AAPL and MSFT to Discord", or None. Company names are never guessed."""
    task = _TRAIL.sub("", " ".join(task.split()))
    match = next((m for m in (pattern.match(task) for pattern in _NEWS) if m is not None), None)
    if match is None:
        return None
    if not any(ch.islower() for ch in task):
        return None  # all capitals: a company name cannot be told from a ticker
    named = _MY_STOCKS.sub("", match.group("tickers")).strip(" ,")
    words = re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+|\s*&\s*|\s+", named, flags=re.IGNORECASE)
    tickers = tuple(dict.fromkeys(words))
    return tickers if 1 <= len(tickers) <= MAX_TICKERS and all(valid_ticker(t) for t in tickers) else None


def asks_for_news_job(text: str) -> bool:
    """A repeating request to post news. If ``parse_job`` has no job for it, the tickers or the wording are missing."""
    return asks_for_an_impossible_job(text) and _NEWS_JOB.search(text) is not None


def _news_job(body: str, *, source: str, now: datetime) -> JobDraft | None:
    """Every weekday at 9, post news about AAPL to Discord: in either order. A repeat is required."""
    for pattern in (_EVERY_NEWS, _NEWS_AT_EVERY, _NEWS_EVERY):
        match = pattern.match(body)
        tickers = None if match is None else news_tickers(match.group("task"))
        if match is None or tickers is None:
            continue
        early = match.groupdict().get("early")
        if early and match.group("time"):
            return None  # two times
        slot = _slot(match, early or match.group("time"), default=DEFAULT_HOUR)
        if slot is None:
            return None
        draft = _repeat(match.group("task").strip(" ,"), *slot, source=source, now=now, kind="news")
        return replace(draft, title=f"News: {', '.join(tickers)}", tickers=tickers)
    return None


def asks_for_another_repeat(text: str) -> bool:
    """A reminder on a repeat the store has no value for ("every month", "every other day")."""
    if not text or len(text) > 2000 or "$" in text or _OTHER_REPEAT.search(text) is None:
        return False
    body = _reminder_words(_TRAIL.sub("", _body(text)).strip())
    return body.casefold().startswith("remind me ") or re.match(r"^every\b.*\bremind\s+me\b", body, re.I) is not None


def _reminder_words(body: str) -> str:
    """Turn "create a reminder to X every day" into "remind me to X every day". Anything else is unchanged."""
    create = _CREATE.match(body)
    if create is None or create.group("noun").casefold() != "reminder":
        return body
    rest = re.sub(r"^\s*[,:]?\s*(?:for\s+(?:me\b\s*)?)?", "", body[create.end() :], flags=re.IGNORECASE)
    return rest if rest.casefold().startswith("remind me") else f"remind me {rest}"


def parse_job(text: str, *, now: datetime | None = None) -> JobDraft | None:
    """A reminder or briefing request in the user's own words, or None."""
    if not text or len(text) > 2000 or "$" in text:
        return None
    body = _TRAIL.sub("", _body(text)).strip()
    if not body:
        return None
    if asks_for_another_repeat(text):
        return None  # never a one-off or a different repeat than the one asked for
    stamp = local_now(now)
    body = _reminder_words(body)
    create = _CREATE.match(body)
    if create is not None:
        rest = _CREATE_LINK.sub("", body[create.end() :]).strip()
        if create.group("noun").casefold() == "briefing":
            rest = f"a briefing {rest}" if not rest.casefold().startswith(("give me", "brief me")) else rest
        body = rest
    news = _news_job(body, source=text, now=stamp)
    if news is not None:
        return news
    brief = _BRIEF.match(body)
    if brief is not None:
        return _briefing(brief, source=text, now=stamp)
    every = _EVERY_FIRST.match(body)
    if every is None:
        every = _EVERY_LAST.match(body)
        # "tell me the joke you tell every day" is a question: without "create a job" this order needs a time.
        if every is not None and create is None and every.group("time") is None:
            every = None
    if every is not None:
        return _recurring(every, source=text, now=stamp)
    repeat = _REMIND_EVERY.match(body) or _EVERY_REMIND.match(body) or _REMIND_LAST.match(body)
    if repeat is not None:
        return _repeating_reminder(repeat, source=text, now=stamp)
    once = _REMIND_ONCE.match(body)
    if once is None:
        once = _ONCE_LAST.match(body)
        if once is not None and _NOT_THE_DAY.search(once.group("task")):
            return None
    if once is None:
        once = _TIME_THEN_DAY.match(body)
        if once is not None and _NOT_THE_DAY.search(once.group("task")):
            once = None  # "at 9 to pack for tomorrow" is the next 9 o'clock
    if once is None:
        once = _TIME_LAST.match(body)
        if once is not None and (_SOME_DATE.search(once.group("task")) or _NOT_THE_DAY.search(once.group("task"))):
            return None
    if once is not None:
        return _one_off(once, source=text, now=stamp)
    remind = _REMIND.match(body)
    if remind is not None:
        return _reminder(remind.group("body"), source=text, now=stamp)
    return None


def parse_model_json(raw: str, *, source_text: str, now: datetime | None = None) -> JobDraft | None:
    """Closed JSON from the fallback model call. The prompt must come from Joey's words."""
    try:
        doc = json.loads(raw)
    except ValueError:
        match = re.search(r"\{.*\}", raw, re.DOTALL)
        if match is None:
            return None
        try:
            doc = json.loads(match.group(0))
        except ValueError:
            return None
    if not isinstance(doc, dict):
        return None
    kind = doc.get("kind")
    prompt = doc.get("prompt")
    recurrence = doc.get("recurrence")
    hour = doc.get("hour")
    minute = doc.get("minute", 0)
    weekday = doc.get("weekday")
    if kind not in ("reminder", "briefing"):
        return None
    if not isinstance(prompt, str) or "$" in prompt:
        return None
    prompt = " ".join(prompt.split()).strip()
    if not MIN_PROMPT <= len(prompt) <= MAX_PROMPT:
        return None
    if not _prompt_from_user(prompt, source_text, kind):
        return None
    if recurrence not in ("once", "daily", "weekdays", "weekly"):
        return None
    if not isinstance(hour, int) or isinstance(hour, bool) or not 0 <= hour <= 23:
        return None
    if not isinstance(minute, int) or isinstance(minute, bool) or not 0 <= minute <= 59:
        return None
    day: int | None
    if weekday is None:
        day = None
    elif isinstance(weekday, int) and not isinstance(weekday, bool) and 0 <= weekday <= 6:
        day = weekday
    else:
        return None
    if recurrence == "weekly" and day is None:
        return None
    stamp = local_now(now)
    nxt = next_run_at(stamp, recurrence=recurrence, hour=hour, minute=minute, weekday=day)
    title = prompt if len(prompt) <= 80 else prompt[:77] + "..."
    return JobDraft(
        kind=kind,
        title=title,
        prompt=prompt,
        recurrence=recurrence,
        hour=hour,
        minute=minute,
        weekday=day,
        next_run_at_ms=to_ms(nxt),
        needs_model=kind == "briefing",
        source_text=source_text,
    )


def _briefing(match: re.Match[str], *, source: str, now: datetime) -> JobDraft | None:
    clock = _parse_time(match.group("time")) if match.group("time") else (8, 0)
    if clock is None:
        return None
    return _repeat(_briefing_prompt(match.group("topic")), match.group("rec").casefold(), clock, source=source, now=now)


def _briefing_prompt(topic: str | None) -> str:
    topic = (topic or "").strip()
    return "Give me a briefing" + (f" on {topic}" if topic else "")


def _recurring(match: re.Match[str], *, source: str, now: datetime) -> JobDraft | None:
    """Every morning at 8, tell me the weather: in either order. The prompt is a slice of the user's words."""
    slot = _slot(match, match.group("time"), default=8)
    if slot is None:
        return None
    rec_word, clock = slot
    task = match.group("task").strip(" ,")
    briefing = _BRIEFING_TASK.match(task)
    prompt = task if briefing is None else _briefing_prompt(briefing.group("topic"))
    if len(prompt) > MAX_PROMPT or (briefing is None and len(task.split()) < 3):  # "tell me" what?
        return None
    return _repeat(prompt, rec_word, clock, source=source, now=now)


def _repeating_reminder(match: re.Match[str], *, source: str, now: datetime) -> JobDraft | None:
    """For "remind me every day at 9 to ...", with the repeat before or after the task."""
    early = match.groupdict().get("early")
    if early and match.group("time"):
        return None  # two times
    slot = _slot(match, early or match.group("time"), default=DEFAULT_HOUR)
    task = match.group("task").strip(" ,")
    if slot is None or not MIN_PROMPT <= len(task) <= MAX_PROMPT:
        return None
    rec_word, clock = slot
    if not match.group("part") and match.group("rec").casefold() not in _PART_HOUR:
        clock = _reminder_clock(early or match.group("time"), "") or clock
    return _repeat(task, rec_word, clock, source=source, now=now, kind="reminder")


def _one_off(match: re.Match[str], *, source: str, now: datetime) -> JobDraft | None:
    """For "remind me on Friday to ...", "remind me to ... tomorrow at 9" and "remind me to ... at 9"."""
    said = match.groupdict()
    early, late = said.get("early"), said.get("time")
    if early and late:
        return None  # two times
    return _schedule(said["task"], said.get("day") or "", said.get("part") or "", early or late, source=source, now=now)


def _schedule(task: str, day: str, part: str, raw: str | None, *, source: str, now: datetime) -> JobDraft | None:
    """One reminder at the next time the words can mean. ``day`` may be empty: then a time is required."""
    task, day, part = _TRAIL.sub("", task).strip(" ,"), " ".join(day.casefold().split()), part.casefold()
    if day in _TODAY_PART:
        if part:
            return None
        day, part = "today", _TODAY_PART[day]
    clock = _reminder_clock(raw, part)
    if clock is None or not MIN_PROMPT <= len(task) <= MAX_PROMPT:
        return None
    hour, minute = clock
    weekday = WEEKDAYS.get(day)
    if weekday is not None:
        nxt = next_run_at(now, recurrence="once", hour=hour, minute=minute, weekday=weekday)
        return _once(task, source, hour, minute, weekday, to_ms(nxt))
    nxt = at_local(now + timedelta(days=1 if day == "tomorrow" else 0), hour, minute)
    if nxt <= now and not part and raw is not None and _BARE_HOUR.match(raw.strip()) and 7 <= hour <= 11:
        nxt = at_local(now, hour + 12, minute)  # "at 9", said at 10:00, is 21:00
    if nxt <= now:
        if day:
            return None  # already past today
        nxt = next_run_at(now, recurrence="once", hour=hour, minute=minute)
    return _once(task, source, nxt.hour, nxt.minute, None, to_ms(nxt))


def _reminder_clock(raw: str | None, part: str) -> tuple[int, int] | None:
    """A bare 1 to 6 in a reminder is the afternoon: "at 3" is 15:00. "3 am" and "03:00" are taken as said."""
    clock = _part_clock(raw, part, DEFAULT_HOUR)
    if clock is None or raw is None or part or _BARE_HOUR.match(raw.strip()) is None:
        return clock
    hour, minute = clock
    return (hour + 12, minute) if 1 <= hour <= 6 else clock


def _slot(match: re.Match[str], raw: str | None, *, default: int) -> tuple[str, tuple[int, int]] | None:
    """The repeat word and the time. "Every morning" is every day, in the morning."""
    rec_word = match.group("rec").casefold()
    part = (match.group("part") or "").casefold()
    if rec_word in _PART_HOUR:
        if part:
            return None
        rec_word, part = "day", rec_word
    clock = _part_clock(raw, part, default)
    return None if clock is None else (rec_word, clock)


def _part_clock(raw: str | None, part: str, default: int) -> tuple[int, int] | None:
    """The time, read with "morning", "evening" or "night": "every evening at 7" is 19:00."""
    if raw is None:
        return _PART_HOUR.get(part, default), 0
    clock = _parse_time(raw)
    if clock is None or not part:
        return clock
    hour, minute = clock
    explicit = raw.strip().rstrip(".")[-1].casefold() == "m"
    if part == "morning":
        return clock if hour < 12 else None
    if part == "night" and not explicit and hour < 5:
        return None  # "at night at 2": which day? ask again
    if explicit or hour > 12:
        return clock if hour >= 12 else None
    return (hour + 12, minute) if 1 <= hour < 12 else None  # 12 at night: which day? ask again


def _repeat(
    prompt: str, rec_word: str, clock: tuple[int, int], *, source: str, now: datetime, kind: Kind = "briefing"
) -> JobDraft:
    hour, minute = clock
    weekday: int | None
    if rec_word == "day":
        recurrence: Recurrence = "daily"
        weekday = None
    elif rec_word == "weekday":
        recurrence = "weekdays"
        weekday = None
    else:
        recurrence = "weekly"
        weekday = WEEKDAYS[rec_word]
    nxt = next_run_at(now, recurrence=recurrence, hour=hour, minute=minute, weekday=weekday)
    return JobDraft(
        kind=kind,
        title=prompt[:80],
        prompt=prompt[:MAX_PROMPT],
        recurrence=recurrence,
        hour=hour,
        minute=minute,
        weekday=weekday,
        next_run_at_ms=to_ms(nxt),
        needs_model=kind == "briefing",
        source_text=source,
    )


def _reminder(body: str, *, source: str, now: datetime) -> JobDraft | None:
    """A reminder needs a day or a clock time. "remind me what we discussed" is recall, not a job."""
    when = _WHEN.match(_TRAIL.sub("", body).strip())
    if when is None:
        return None
    raw = when.group("time1") or when.group("time2")
    return _schedule(when.group("text"), when.group("day") or "", "", raw, source=source, now=now)


def _once(text: str, source: str, hour: int, minute: int, weekday: int | None, next_ms: int) -> JobDraft:
    return JobDraft(
        kind="reminder",
        title=text if len(text) <= 80 else text[:77] + "...",
        prompt=text,
        recurrence="once",
        hour=hour,
        minute=minute,
        weekday=weekday,
        next_run_at_ms=next_ms,
        needs_model=False,
        source_text=source,
    )


def _parse_time(raw: str | None) -> tuple[int, int] | None:
    if not raw:
        return None
    match = _TIME.match(raw.strip())
    if match is None:
        return None
    hour = int(match.group("hour"))
    minute = int(match.group("minute") or 0)
    ampm = (match.group("ampm") or "").casefold().replace(".", "")
    if minute > 59:
        return None
    if ampm:
        if not 1 <= hour <= 12:
            return None
        hour = (0 if hour == 12 else hour) if ampm == "am" else (12 if hour == 12 else hour + 12)
    elif not 0 <= hour <= 23:
        return None
    return hour, minute


def _prompt_from_user(prompt: str, source_text: str, kind: str) -> bool:
    folded = prompt.casefold()
    source = source_text.casefold()
    if folded in source:
        return True
    if kind != "briefing" or not folded.startswith("give me a briefing"):
        return False
    topic = folded.removeprefix("give me a briefing").strip()
    if topic.startswith("on ") or topic.startswith("about "):
        topic = topic.split(" ", 1)[1].strip()
    return not topic or topic in source


def draft_payload(draft: JobDraft) -> dict[str, Any]:
    return {
        "kind": draft.kind,
        "title": draft.title,
        "prompt": draft.prompt,
        "recurrence": draft.recurrence,
        "hour": draft.hour,
        "minute": draft.minute,
        "weekday": draft.weekday,
        "next_run_at_ms": draft.next_run_at_ms,
        "needs_model": draft.needs_model,
    }
