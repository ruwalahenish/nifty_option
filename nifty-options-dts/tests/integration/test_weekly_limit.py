"""The weekly loss limit: optional in the config, enforced by the risk gate, restored from the week's journals. Offline."""
import datetime
import json
import os
from decimal import Decimal as Dec

from nifty_core import config as config_mod
from nifty_core import pipeline
from nifty_core.errors import ConfigError
from nifty_core.journal import journal as J
from nifty_core.market.ist import ist_datetime, parse_ist
from nifty_core.risk import engine as risk_engine
from tests import _scenarios as sc
from tests._base import NoNetworkTestCase
from tests.integration.test_adaptive_pipeline import DAY, Base, adaptive_ctx
from tests.integration.test_pipeline import big_cfg

T1230 = parse_ist("%s 12:30" % DAY)
FIVE = datetime.timedelta(minutes=5)


def raw_config(**override):
    with open(config_mod.DEFAULT_PATH, encoding="utf-8") as fh:
        raw = json.load(fh, parse_float=Dec)
    raw.update(override)
    return raw


class WeeklyConfigTests(NoNetworkTestCase):
    def test_it_is_optional_and_older_fingerprints_do_not_change(self):
        raw = raw_config()
        del raw["max_weekly_loss_pct"]
        old = config_mod.validate(raw, env={})
        self.assertIsNone(old.max_weekly_loss_inr)
        new = config_mod.validate(raw_config(), env={})
        self.assertEqual(new.max_weekly_loss_inr, Dec("7500"))
        self.assertNotEqual(risk_engine.config_fingerprint(old), risk_engine.config_fingerprint(new))

    def test_it_cannot_be_below_the_daily_limit(self):
        with self.assertRaises(ConfigError):
            config_mod.validate(raw_config(max_weekly_loss_pct=Dec("1.0")), env={})


class WeeklyRiskTests(Base):
    def run_two_slots(self, prior_week_loss):
        cfg = big_cfg()._replace(max_weekly_loss_pct=Dec("4"), max_weekly_loss_inr=Dec("20000"))
        scen = sc.scenario("sideways")
        r = pipeline.DayRunner(sc.provider("sideways"), scen.day, adaptive_ctx()._replace(cfg=cfg),
                               os.path.join(self.dir, "trader"), J.Journal(self.path, "fixture", "r1"), auto_entry=True,
                               prior_week_loss=prior_week_loss)
        r.start(T1230)
        r.tick(T1230)
        r.tick(T1230 + datetime.timedelta(seconds=10))   # one snapshot serves both checks
        return r

    def test_a_trade_that_could_break_the_weekly_limit_is_blocked(self):
        r = self.run_two_slots(Dec("19999"))
        self.assertEqual(r.entries, 0)
        self.assertIn("WEEKLY_RISK_CAPACITY_EXCEEDED", self.decisions()[-1]["risk"]["reason_codes"])

    def test_a_week_already_at_the_limit_is_locked(self):
        r = self.run_two_slots(Dec("20000"))
        self.assertEqual((r.entries, len(self.decisions())), (0, 0))
        self.assertEqual(self.records("DAY_LOCKED")[0]["payload"]["reason"], "weekly loss limit reached")

    def test_room_left_in_the_week_still_trades(self):
        self.assertEqual(self.run_two_slots(Dec("1000")).entries, 1)


class WeekJournalTests(Base):
    def traded(self, day, net):
        journal = J.Journal(os.path.join(self.dir, "live_%s.jsonl" % day), "fixture", "run-%s" % day)
        at = ist_datetime(day, datetime.time(11, 0))
        journal.append("RUN_START", at, {"day": day.isoformat()})
        journal.append("EXECUTION", at, {
            "kind": "ENTRY", "status": "FILLED", "execution_id": "p-%s" % day, "approval_id": "a", "candidate_id": "c",
            "executed_at": at.isoformat(),
            "legs": [{"contract": "X", "side": "BUY", "units": 65, "fill_price": "1", "lots": 1}]})
        journal.append("EXIT", at + FIVE, {"position_id": "p-%s" % day, "exit_reason": "TARGET", "gross_pnl_inr": net,
                                           "net_pnl_inr": net})

    def test_only_this_weeks_losing_days_count_and_profit_does_not_offset(self):
        wednesday = datetime.date(2026, 11, 11)
        self.traded(datetime.date(2026, 11, 6), "-900.00")           # last week
        self.traded(datetime.date(2026, 11, 9), "-700.00")
        self.traded(datetime.date(2026, 11, 10), "400.00")
        self.traded(wednesday, "-50.00")                             # today is counted by the day's own ledger
        self.assertEqual(pipeline.week_loss_before(self.dir, wednesday), Dec("700.00"))
        self.assertEqual(pipeline.week_loss_before(self.dir, datetime.date(2026, 11, 16)), Dec("0"))
