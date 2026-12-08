"""Is the data feed actually moving? Dates quotes by evidence, not by when this computer asked for them.

The Upstox option-chain response carries no timestamp, so a stamp taken at the poll would make frozen data look new.
Two independent signs are used instead:

    1. the chain itself: while every quote and the spot are identical to the previous poll, the quotes keep the time at
       which those values were first seen;
    2. the exchange's clock: the last-trade time of the NIFTY future (it trades every few seconds). If it is further behind
       than the limit, the quotes are dated with it.

Either way the ordinary staleness rule (data_stale_after_seconds) then refuses the data. No network and no clock here.
PAPER trading only.
"""

SIGNATURE_FIELDS = ("strike", "type", "bid", "ask", "ltp", "bid_qty", "ask_qty", "volume")


class FeedFreshness(object):
    def __init__(self, limit_seconds):
        self.limit = limit_seconds
        self._signature, self._since = None, None

    def quoted_at(self, now, spot, rows, exchange_time=None):
        """The time to stamp these rows with: never after `now`."""
        signature = (str(spot), tuple(tuple(str(r.get(k)) for k in SIGNATURE_FIELDS) for r in rows))
        if signature != self._signature:
            self._signature, self._since = signature, now
        at = self._since
        if exchange_time is not None and (at - exchange_time).total_seconds() > self.limit:
            at = exchange_time
        return min(at, now)

    def problem(self, now, exchange_time):
        """Why no NEW entry may be decided on the feed right now, or None."""
        if exchange_time is None:
            return "no exchange time was received from the NIFTY future, so the age of the data cannot be proven"
        behind = (now - exchange_time).total_seconds()
        if behind > self.limit:
            return ("the exchange's last trade is %d s behind this computer's clock (limit %d s): the feed is delayed or "
                    "frozen, or the clock is wrong" % (behind, self.limit))
        if self._since is not None and (now - self._since).total_seconds() > self.limit:
            return "the option chain has not changed for %d s (limit %d s)" % (
                (now - self._since).total_seconds(), self.limit)
        return None
