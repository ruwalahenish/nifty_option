"""Direction thresholds: one place, validated, fingerprinted. OUR choices, not exchange facts, not validated on data."""
import hashlib
import json
import os
from collections import namedtuple
from decimal import Decimal

from ..errors import ConfigError
from ..versioned import ROOT, load_json

DEFAULT_PATH = os.path.join(ROOT, "config", "direction_thresholds.json")

FACTORS = ("gap", "global", "previous_day", "day_levels", "vwap", "ema", "opening_range", "structure", "day_trend", "volume",
           "futures_premium", "oi_walls", "oi_change", "pcr")
NUMBER_FIELDS = ("gap_pct", "global_move_pct", "previous_day_close_high", "previous_day_close_low", "vwap_band_pct",
                 "volume_ratio", "premium_change_pct", "oi_change_ratio", "pcr_high", "pcr_low", "vix_jump_pct",
                 "iv_jump_points", "level_score", "strong_score", "min_coverage", "high_agreement",
                 "moderate_agreement", "flat_day_pct", "opening_range_buffer_pct", "ema_slope_pct", "vwap_cross_limit",
                 "vwap_cross_window", "news_fresh_minutes")
WEIGHT_FIELDS = tuple("weight_" + f for f in FACTORS)
FIELDS = NUMBER_FIELDS + WEIGHT_FIELDS
DirectionParams = namedtuple("DirectionParams", FIELDS + ("fingerprint",))


def build_params(values):
    unknown, missing = sorted(set(values) - set(FIELDS)), sorted(set(FIELDS) - set(values))
    if unknown or missing:
        raise ConfigError("direction thresholds: unknown %s, missing %s" % (unknown, missing))
    clean = {}
    for name in NUMBER_FIELDS:
        v = values[name]
        if isinstance(v, bool) or not isinstance(v, (int, Decimal)) or Decimal(v) <= 0:
            raise ConfigError("direction threshold %s must be a number above zero, got %r" % (name, v))
        clean[name] = Decimal(v)
    for name in WEIGHT_FIELDS:
        v = values[name]
        if isinstance(v, bool) or not isinstance(v, int) or v < 0:
            raise ConfigError("direction weight %s must be a whole number of 0 or more, got %r" % (name, v))
        clean[name] = v
    if not (clean["level_score"] < clean["strong_score"] <= 1 and clean["pcr_low"] < clean["pcr_high"]
            and clean["previous_day_close_low"] < clean["previous_day_close_high"] <= 1):
        raise ConfigError("direction thresholds: need level_score < strong_score <= 1, pcr_low < pcr_high and "
                          "previous_day_close_low < previous_day_close_high <= 1")
    blob = json.dumps({k: str(v) for k, v in clean.items()}, sort_keys=True).encode("utf-8")
    return DirectionParams(fingerprint=hashlib.sha256(blob).hexdigest()[:16], **clean)


def load_params(path=None):
    doc = load_json(path or DEFAULT_PATH, "direction thresholds")
    if doc.get("schema_version") != 1 or doc.get("kind") != "STRATEGY_ASSUMPTIONS":
        raise ConfigError('direction thresholds need "schema_version": 1 and "kind": "STRATEGY_ASSUMPTIONS"')
    return build_params(doc.get("values") or {})
