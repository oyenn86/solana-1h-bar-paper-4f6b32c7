"""Deterministic paper-trading bot for make.fun's solana-bars-1h template.

Strategy (chosen by backtesting the kit's dev window; see analisis.md):
cross-sectional 9-hour momentum, rebalanced every 12 hourly bars. Hold up to
four symbols whose 9h return exceeds +1%, at a 24% target weight each, sell
whatever drops out of the selection, and trail each position with a 3% stop
from its highest close since entry. Cash is the default in a falling market,
which is what lets it beat the buy-and-hold baseline there; late in the
window the momentum threshold relaxes to zero if too few orders have been
sent, so the minimum-trades guardrail stays reachable. No clock, no network,
no randomness: identical bars give identical orders, every run.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

LOOKBACK = 9            # bars of momentum history
REBALANCE_EVERY = 12    # bars between rebalances
MAX_PICKS = 4
MOMENTUM_MIN = 0.01     # +1% over the lookback
TARGET_WEIGHT_BPS = 2400
TRAILING_STOP = 0.03    # exit 3% below the highest close since entry
MAX_SLIPPAGE_BPS = 100
LATE_BAR = 54           # relax the threshold after this many tradable bars
MIN_ORDERS = 8

closes = {}             # symbol -> list of closes, oldest first
peaks = {}              # symbol -> highest close since entry
orders_sent = 0
tradable_bars = 0


def sell_order(state, symbol):
    return {
        "side": "sell",
        "symbol": symbol,
        "qty": state.positions[symbol].qty,
        "max_slippage_bps": MAX_SLIPPAGE_BPS,
    }


def momentum(symbol):
    series = closes.get(symbol, [])
    if len(series) <= LOOKBACK or series[-1 - LOOKBACK] <= 0:
        return None
    return series[-1] / series[-1 - LOOKBACK] - 1.0


def on_batch(state, batch):
    global orders_sent, tradable_bars
    for bar in batch["bars"]:
        closes.setdefault(bar["symbol"], []).append(int(bar["c"]))
    if state.warming_up:
        return []
    tradable_bars += 1

    held = set(state.positions)
    # Keep peak tracking in sync with what is actually held.
    for symbol in list(peaks):
        if symbol not in held:
            del peaks[symbol]
    for symbol in held:
        close = state.close(symbol)
        if close is not None:
            peaks[symbol] = max(peaks.get(symbol, close), close)

    orders = []
    # Trailing stop first: it can fire on any bar, not only rebalances.
    stopped = {
        symbol
        for symbol in held
        if symbol in peaks
        and state.close(symbol) is not None
        and state.close(symbol) < peaks[symbol] * (1.0 - TRAILING_STOP)
    }
    for symbol in sorted(stopped):
        orders.append(sell_order(state, symbol))

    is_rebalance = (
        tradable_bars > LOOKBACK
        and (tradable_bars - LOOKBACK - 1) % REBALANCE_EVERY == 0
    )
    if is_rebalance:
        threshold = MOMENTUM_MIN
        if tradable_bars > LATE_BAR and orders_sent + len(orders) < MIN_ORDERS:
            threshold = 0.0
        scored = []
        for symbol in state.symbols:
            score = momentum(symbol)
            if score is not None:
                scored.append((score, symbol))
        scored.sort(key=lambda item: (-item[0], item[1]))
        picks = [symbol for score, symbol in scored[:MAX_PICKS] if score > threshold]

        for symbol in sorted(held - stopped - set(picks)):
            orders.append(sell_order(state, symbol))
        caps = state.hello["caps"]
        min_notional = int(state.hello["fees"]["min_notional_quote_units"])
        cash = state.cash
        for symbol in picks:
            if symbol in held or len(orders) >= caps["max_orders_per_bar"]:
                continue
            spend = min(
                TARGET_WEIGHT_BPS * state.equity // 10_000,
                state.weight_room(symbol),
                cash,
            )
            if spend < min_notional:
                continue
            orders.append({
                "side": "buy",
                "symbol": symbol,
                "notional_quote_units": spend,
                "max_slippage_bps": MAX_SLIPPAGE_BPS,
            })
            cash -= spend
            close = state.close(symbol)
            if close is not None:
                peaks[symbol] = close

    orders = orders[: state.hello["caps"]["max_orders_per_bar"]]
    orders_sent += len(orders)
    return orders


if __name__ == "__main__":
    makefun_bars.run(on_batch)
