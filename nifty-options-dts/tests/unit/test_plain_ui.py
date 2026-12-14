"""The plain-words top of the Live page says one thing, and never offers a trade it should not. Offline."""
import datetime as dt

from tests._base import NoNetworkTestCase
from tools import plain_ui

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
NOW = dt.datetime(2026, 12, 14, 10, 0, 30, tzinfo=IST)

TRADE = {"expiry": "2026-12-22", "time_exit": "15:15", "max_loss_net_inr": "2434.78", "max_profit_net_inr": "815.22",
         "stop": {"loss_inr": "1010.75"}, "target": {"profit_inr": "505.38"},
         "legs": [{"action": "BUY", "strike": "26250", "type": "CE", "limit_price": "109.6", "quantity": 65},
                  {"action": "SELL", "strike": "26200", "type": "CE", "limit_price": "125.15", "quantity": 65}]}
OPEN_TRADE = {"closed": False, "net_pnl_inr": "-301.91", "entry_time": "2026-12-14T09:50:34+05:30",
              "legs": [{"contract": "NIFTY26122226200CE", "side": "SELL", "entry": "124.65"},
                       {"contract": "NIFTY26122226250CE", "side": "BUY", "entry": "110.1"}]}


def state(**changes):
    st = {"mode": "LIVE", "status": "RUNNING", "day": "2026-12-14", "market_session": "OPEN",
          "written_at": NOW.isoformat(), "updated_at": NOW.isoformat(),
          "slots": {"first": "2026-12-14T09:45:00+05:30", "next": "2026-12-14T10:05:00+05:30"},
          "market": {"spot": "25942.15"}, "direction": {"level": "BEARISH"}, "advice_book": {"trades": []},
          "expected_range": {"base_points": "242.38"},
          "advice": {"status": "NO_TRADE", "decision_time": NOW.isoformat(),
                     "reasons": [{"code": "NEEDS_MORE_RISK", "text": "x"}]}}
    st.update(changes)
    return st


def suggestion(seconds_left=60):
    return {"status": "TRADE", "decision_time": NOW.isoformat(), "trade": TRADE, "reasons": [],
            "prices_valid_until": (NOW + dt.timedelta(seconds=seconds_left)).isoformat()}


class DecideTests(NoNetworkTestCase):
    def word(self, st, now=NOW):
        return plain_ui.decide(st, now)[0]

    def test_no_trade_is_said_in_plain_words(self):
        word, _, sentence, extra = plain_ui.decide(state(), NOW)
        self.assertEqual((word, extra), ("DO NOTHING", ""))
        self.assertIn("more than your limit", sentence)

    def test_a_fresh_suggestion_says_what_it_needs_then_the_orders_and_the_money(self):
        word, _, sentence, extra = plain_ui.decide(state(advice=suggestion()), NOW)
        self.assertEqual(word, "SUGGESTED TRADE")
        self.assertIn("60 more seconds", sentence)
        self.assertIn("gains if NIFTY stays below 26200", extra)
        self.assertLess(extra.index("BUY 26250 Call"), extra.index("SELL 26200 Call"))
        self.assertIn("₹2,435", extra)

    def test_expired_prices_offer_nothing(self):
        word, _, _, extra = plain_ui.decide(state(advice=suggestion(seconds_left=-1)), NOW)
        self.assertEqual((word, extra), ("DO NOTHING", ""))

    def test_an_open_practice_trade_replaces_the_suggestion_once_its_prices_expire(self):
        st = state(advice=suggestion(seconds_left=-1), advice_book={"trades": [OPEN_TRADE]})
        word, _, sentence, extra = plain_ui.decide(st, NOW)
        self.assertEqual(word, "TRADE OPEN")
        self.assertIn("Do nothing", sentence)
        self.assertIn("26200 Call", extra)
        self.assertIn("−₹302", extra)

    def test_a_stopped_or_silent_runner_is_never_shown_as_live(self):
        later = NOW + dt.timedelta(seconds=600)
        self.assertEqual(self.word(state(advice=suggestion()), later), "NOT RUNNING")
        self.assertEqual(self.word(state(status="FINISHED", advice=suggestion())), "NOT RUNNING")
        _, _, sentence, _ = plain_ui.decide(state(advice_book={"trades": [OPEN_TRADE]}), later)
        self.assertIn("nothing is watching it", sentence)

    def test_market_hours_and_waiting(self):
        self.assertEqual(self.word(state(market_session="CLOSED", status="FINISHED")), "MARKET CLOSED")
        next_day = NOW + dt.timedelta(days=1)
        self.assertEqual(self.word(state(market_session="CLOSED", status="FINISHED"), next_day), "NOT RUNNING")
        self.assertEqual(self.word(state(advice={"status": "WAITING_CONFIRMATION",
                                                 "decision_time": NOW.isoformat()})), "WAIT")
        self.assertEqual(self.word(state(advice=None)), "WAIT")


class SummaryTests(NoNetworkTestCase):
    def test_the_summary_explains_the_market_the_trades_and_the_words(self):
        closed = dict(OPEN_TRADE, closed=True, exit_reason="STOP_LOSS", net_pnl_inr="-1100")
        html = plain_ui.summary(state(advice_book={"trades": [closed]}), NOW)
        for text in ("25,942", "going down", "about 242 points", "sold 26200 Call", "loss limit reached", "−₹1,100",
                     "What do these words mean?"):
            self.assertIn(text, html)
        self.assertIn("None yet.", plain_ui.summary(state(), NOW))
