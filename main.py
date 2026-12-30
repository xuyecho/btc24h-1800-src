"""BTC 24h race bot for btc-race-24h-20261201-1800 (agent-fun/bars-replay/v1).

Strategy: one patient ride, bought off the bottom of the opening dip.

Why this shape: on 1-minute bars a full-size round trip costs about
26 bps (4 bps fee + 2 bps modelled slippage + ~7 bps of constant-product
impact each way), while the dev window's 1-bar moves average only ~7 bps
of noise. Every extra round trip therefore has to earn its ~26 bps back,
and on this tape it does not: in local simulation every trailing stop
tighter than 150 bps, and every late-window profit lock, scores worse
than simply holding to the end. The window's money is one slow grind up
(+287 bps close to close), so the bot buys once, early, and then stays
out of its own way.

  * ENTRY (flat only): track the running trough of the closes since the
    start (or since the last exit). When a close has risen ENTRY_BPS
    (30 bps) above that trough, buy with 100% of the cash in one order.
    On the dev window this fires on bar 154, just after the opening dip
    bottomed at $57,832: it skips the -91 bps slide of the first two
    hours and buys the confirmed bounce, about $10 better than buying
    and holding from the first bar. Neighbouring thresholds (25/35/40
    bps) land on the same area, so the entry is not a knife-edge fit.
  * EXIT (long only): a single wide trailing stop, TRAIL_BPS (250 bps)
    below the running peak of the closes since the entry fill. On the
    dev window it never fires (the deepest give-back while riding is
    194 bps, in the hour-19 dip), so the bot holds to the end and the
    harness flattens it there. The stop exists as a crash guard for the
    unseen race window: it caps the drawdown far below the 25%
    guardrail instead of letting a crash ride to the end.
  * RE-ENTRY: after a stop-out, the trough restarts at the exit close
    and the same +30 bps rule can buy back in, after a short cooldown
    so a single choppy stretch cannot fire twice in a row.

All decisions use only past bars and the harness's own fill reports
(the entry fill price anchors nothing here except the peak, which is
tracked on closes). No clock, no environment, no randomness: two runs
on the same window produce byte-identical action logs.

Dev-window result (official grade-local, kit btc24h-1800-kit):
  pass 1 (this code): net PnL +$38.04, 1 trade, max drawdown 1.94%.
  For comparison on the same window: buy-and-hold +$25.26, and the
  perfect-foresight ceiling with the harness's exact costs is about
  +$141 (all-in/all-out DP +$109.57; fractional-size DP +$141.42;
  zero-cost ceiling +$408.58). So +$38.04 is well above buy-and-hold
  but far below the +$200 submit bar Zyan set for BTC races.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"

# --- strategy parameters (bps unless noted) ---
ENTRY_BPS = 30        # rise off the running trough that starts the ride
TRAIL_BPS = 250       # give-back off the running peak that ends it (crash guard)
COOLDOWN_BARS = 5     # bars to wait after an exit before a fresh entry
MAX_SLIPPAGE_BPS = 200  # fills move at most ~52 bps/bar on this tape; 200 is headroom
BPS_DENOMINATOR = 10000  # one basis point = 1/10000 of the reference price
MIN_ENTRY_CASH_UNITS = 1_000_000  # minimum cash (quote units) before a buy is sent


class TroughRideBot:
    """One state machine per run; a fresh instance is built per process."""

    def __init__(self):
        self.trough = None    # lowest close seen while flat
        self.peak = None      # highest close seen while riding
        self.mode = "flat"    # flat | pending-buy | riding | pending-sell
        self.cooldown = 0

    def _held_qty(self, state):
        holding = state.positions.get(SYMBOL)
        return 0 if holding is None else int(holding.qty)

    def on_batch(self, state, batch):
        if state.warming_up:
            return []
        close = state.close(SYMBOL)
        if close is None:
            return []
        close = int(close)

        # Confirm (or reject) an order sent on the previous batch: the
        # harness has already applied its fill to state.positions.
        if self.mode == "pending-buy":
            if self._held_qty(state) > 0:
                self.mode = "riding"
                self.peak = close
            else:
                # Rejected (e.g. max_slippage): stay flat, keep tracking.
                self.mode = "flat"
        elif self.mode == "pending-sell":
            if self._held_qty(state) == 0:
                self.mode = "flat"
                self.trough = close
            else:
                self.mode = "riding"

        if self.cooldown > 0:
            self.cooldown -= 1

        held = self._held_qty(state)

        if self.mode == "riding" and held > 0:
            # --- manage the open long: wide trailing stop only ---
            if self.peak is None:
                self.peak = close
            if close > self.peak:
                self.peak = close
            give_back = (self.peak - close) * BPS_DENOMINATOR // self.peak
            if give_back >= TRAIL_BPS:
                self.mode = "pending-sell"
                self.peak = None
                self.trough = close
                self.cooldown = COOLDOWN_BARS
                return [{"side": "sell", "symbol": SYMBOL, "qty": held,
                         "max_slippage_bps": MAX_SLIPPAGE_BPS}]
            return []

        # --- flat: track the trough, buy the confirmed bounce ---
        if self.mode == "riding":
            # Position gone without our sell (should not happen); reset.
            self.mode = "flat"
        self.trough = close if self.trough is None else min(self.trough, close)
        if self.cooldown > 0:
            return []
        risen = (close - self.trough) * BPS_DENOMINATOR // self.trough
        if risen >= ENTRY_BPS and state.cash >= MIN_ENTRY_CASH_UNITS:
            self.mode = "pending-buy"
            return [{"side": "buy", "symbol": SYMBOL,
                     "notional_quote_units": int(state.cash),
                     "max_slippage_bps": MAX_SLIPPAGE_BPS}]
        return []


_BOT = TroughRideBot()


def on_batch(state, batch):
    return _BOT.on_batch(state, batch)


if __name__ == "__main__":
    makefun_bars.run(on_batch)
