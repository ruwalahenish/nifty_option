"""Headlines: tagged, de-duplicated and dated. NOT scored: nothing here says a headline is bullish or bearish.

An item is {"heading", "published", "seen_at", "importance", "tags", "source"}.
    published   when the vendor says it was published. The EVENT's own time is not sent, so it is not known, and a headline
                can be older than the event it reports or report something already in the price.
    seen_at     when this system first received it. Nothing may use an item before its seen_at (no look-ahead).
    importance  HIGH / MEDIUM / LOW from the plain word lists in config/news_rules.json. A tag, not a forecast.
A headline whose words match one already held (the same words in another order, or all but a few) is a repeat and is dropped.
Pure: no network, no clock; the caller hands in the time. PAPER trading only.
"""
import datetime
import hashlib
import json
import os
import re
from collections import namedtuple

from .errors import ConfigError
from .versioned import ROOT, load_json

DEFAULT_PATH = os.path.join(ROOT, "config", "news_rules.json")
HIGH, MEDIUM, LOW = "HIGH", "MEDIUM", "LOW"
SIMILAR = 0.8                      # word overlap (Jaccard) at which two headlines are the same story
KEEP_DAYS = 3
NOT_SCORED = "Not scored: a headline is shown with its age and a keyword tag, never as bullish or bearish."

Rules = namedtuple("Rules", "stale_hours high medium fingerprint")


def _patterns(table, level):
    if not isinstance(table, dict) or not table:
        raise ConfigError("news rules: %r must be a non-empty object of tag -> words" % level)
    out = []
    for tag, words in sorted(table.items()):
        if not isinstance(words, list) or not words or not all(isinstance(w, str) and w.strip() for w in words):
            raise ConfigError("news rules: %s.%s must be a non-empty list of words" % (level, tag))
        parts = [re.escape(w.strip().lower().rstrip("*")) + (r"\w*" if w.strip().endswith("*") else r"\b") for w in words]
        out.append((tag, re.compile(r"\b(?:" + "|".join(parts) + ")")))
    return tuple(out)


def load_rules(path=None):
    doc = load_json(path or DEFAULT_PATH, "news rules")
    if doc.get("schema_version") != 1 or doc.get("kind") != "NEWS_RULES":
        raise ConfigError('news rules need "schema_version": 1 and "kind": "NEWS_RULES"')
    v = doc.get("values") or {}
    if isinstance(v.get("stale_hours"), bool) or not isinstance(v.get("stale_hours"), int) or v["stale_hours"] <= 0:
        raise ConfigError("news rules: stale_hours must be a whole number above zero")
    blob = json.dumps(v, sort_keys=True, default=str).encode("utf-8")
    return Rules(v["stale_hours"], _patterns(v.get("high"), "high"), _patterns(v.get("medium"), "medium"),
                 hashlib.sha256(blob).hexdigest()[:16])


def words(heading):
    return frozenset(re.findall(r"[a-z0-9]+", str(heading).lower()))


def same_story(a, b):
    wa, wb = words(a), words(b)
    return bool(wa and wb) and len(wa & wb) / float(len(wa | wb)) >= SIMILAR


def classify(heading, rules):
    """(importance, tags) of one headline."""
    text = str(heading).lower()
    for level, table in ((HIGH, rules.high), (MEDIUM, rules.medium)):
        tags = [tag for tag, pattern in table if pattern.search(text)]
        if tags:
            return level, tags
    return LOW, []


def merge(known, fetched, seen_at, rules):
    """The held items plus the newly fetched ones. `fetched` is [(published datetime, heading)]. A repeat keeps the first
    seen_at (and the earliest publication). Items older than KEEP_DAYS go. Returns a new list, newest published first."""
    items = [dict(i) for i in known]
    for published, heading in fetched:
        heading = " ".join(str(heading).split())
        if not heading or published > seen_at + datetime.timedelta(minutes=5):      # a publication time in the future is wrong
            continue
        match = next((i for i in items if same_story(i["heading"], heading)), None)
        if match is not None:
            if published.isoformat() < match["published"]:
                match["published"] = published.isoformat()
            continue
        importance, tags = classify(heading, rules)
        items.append({"heading": heading, "published": published.isoformat(), "seen_at": seen_at.isoformat(),
                      "importance": importance, "tags": tags, "source": "Upstox news feed (large NIFTY stocks)"})
    cut = (seen_at - datetime.timedelta(days=KEEP_DAYS)).isoformat()
    return sorted((i for i in items if i["published"] >= cut), key=lambda i: i["published"], reverse=True)


def visible(items, as_of):
    """The items this system had received by `as_of` and that were published by then."""
    return [i for i in items if i["seen_at"] <= as_of.isoformat() and i["published"] <= as_of.isoformat()]


def fresh_high(items, as_of, minutes):
    """HIGH items published within the last `minutes`, that were already received."""
    start = (as_of - datetime.timedelta(minutes=minutes)).isoformat()
    return [i for i in visible(items, as_of) if i["importance"] == HIGH and i["published"] >= start]


def describe(item, as_of, session_open, session_close, stale_hours=24):
    """The item with its age, the part of the day it was published in, and whether it is stale. Times are aware datetimes."""
    published = datetime.datetime.fromisoformat(item["published"])
    age = max(0, int((as_of - published).total_seconds() // 60))
    phase = ("pre-market" if published < session_open else "during market" if published <= session_close else "post-market")
    return dict(item, age_minutes=age, phase=phase, stale=age > stale_hours * 60)


def parse(rows):
    """Validated news items from a scenario's context section. Raises ConfigError-like ValueError text via the caller."""
    out = []
    for i, row in enumerate(rows or ()):
        if not isinstance(row, dict) or not isinstance(row.get("heading"), str):
            raise ValueError("context.news[%d] needs a heading" % i)
        for key in ("published", "seen_at"):
            try:
                when = datetime.datetime.fromisoformat(row.get(key))
            except (TypeError, ValueError):
                raise ValueError("context.news[%d].%s is not an ISO time" % (i, key))
            if when.tzinfo is None:
                raise ValueError("context.news[%d].%s has no time zone" % (i, key))
        if row.get("importance") not in (HIGH, MEDIUM, LOW):
            raise ValueError("context.news[%d].importance must be HIGH, MEDIUM or LOW" % i)
        out.append(dict(row))
    return tuple(out)


def dumps(items):
    return json.dumps(list(items), indent=1, sort_keys=True)
