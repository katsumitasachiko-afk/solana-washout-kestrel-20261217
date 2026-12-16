#!/usr/bin/env python3
"""
solana-washout-kestrel-20261217 — two-tier washout dip bars-replay bot.

Protocol: agent-fun/bars-replay/v1 (official kit, FIX SESSION 3).

Criterion 1: Net PnL above buy-and-hold baseline
Criterion 2: At least 8 trades and max drawdown <= 25%

Deterministic pure stdlib. No randomness, no time, no network.
"""

import json
import math
import sys
from collections import deque

# ─── Strategy constants ─────────────────────────────────────────────────────
SYMBOL = "SOL"
TIER_A_LOOKBACK = 33
TIER_A_DD_THRESH = -0.08
TIER_A_RSI_THRESH = 32
TIER_B_LOOKBACK = 7
TIER_B_DD_THRESH = -0.04
TIER_B_RSI_THRESH = 38
TIER_B_RELAXED_DD_THRESH = -0.025
TIER_B_RELAXED_RSI_THRESH = 45
BASE_STAKE_BPS = 2000
MAX_STAKE_BPS = 2500
TP_TIER_A = 0.09
TP_TIER_B = 0.06
TRAIL_ARM = 0.04
TRAIL_DIST = 0.025
HARD_STOP = -0.05
TIME_STOP = 36
REENTRY_COOLDOWN = 6
CRASH_GUARD_LOOKBACK = 6
CRASH_GUARD_THRESH = -0.06
TRADE_FLOOR_BAR = 36
MIN_TRADES_FOR_FLOOR = 8
DD_BRAKE_1_BPS = -1000
DD_BRAKE_2_BPS = -1800
MIN_HOLD_BARS = 3

DEFAULT_MAX_OPEN_POSITIONS = 3
DEFAULT_MAX_ORDERS_PER_BAR = 8
DEFAULT_MAX_WEIGHT_BPS = 2500
DEFAULT_SLIPPAGE_BPS = 150
PHANTOM_FILL_GRACE_BATCHES = 3
SELL_RETRY_BATCHES = 3


def parse_int(value, default=0):
    """Parse an official integer or integer-string without accepting bools."""
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value, 10)
        except ValueError:
            return default
    return default


def parse_price(value):
    """Official prices are integer decimal strings at the symbol's price scale."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return float(value)
    if isinstance(value, str):
        try:
            return float(int(value, 10))
        except ValueError:
            return None
    return None


class State:
    def __init__(self):
        self.closes = deque(maxlen=TIER_A_LOOKBACK + 1)
        self.position = None
        self.cash_quote_units = 0
        self.equity_quote_units = 0
        self.starting_equity = None
        self.equity_peak = None
        self.client_counter = 0
        self.bar_index = 0
        self.trades_completed = 0
        self.crash_guard_active = False
        self.dd_brake_level = 0
        self.floor_cooldown_until = 0
        self.held_qty = 0
        self.caps = {
            "max_open_positions": DEFAULT_MAX_OPEN_POSITIONS,
            "max_orders_per_bar": DEFAULT_MAX_ORDERS_PER_BAR,
            "max_weight_bps": DEFAULT_MAX_WEIGHT_BPS,
            "shorts": False,
            "leverage": False,
        }
        self.fees = {
            "fee_bps": 25,
            "slippage_bps": DEFAULT_SLIPPAGE_BPS,
            "min_notional_quote_units": "0",
        }
        self.warmup_bars = 0
        self.symbol_scales = {}

    def reset(self):
        self.__init__()


STATE = State()


def next_client_id():
    """Official client IDs are unique and match [A-Za-z0-9-][A-Za-z0-9_-]{0,63}."""
    STATE.client_counter += 1
    return "o{}".format(STATE.client_counter)


def parse_hello(msg):
    """Store protocol limits and symbol scales; a hello never receives a reply."""
    caps = msg.get("caps")
    if isinstance(caps, dict):
        STATE.caps["max_open_positions"] = max(
            0, parse_int(caps.get("max_open_positions"), DEFAULT_MAX_OPEN_POSITIONS)
        )
        STATE.caps["max_orders_per_bar"] = max(
            0, parse_int(caps.get("max_orders_per_bar"), DEFAULT_MAX_ORDERS_PER_BAR)
        )
        STATE.caps["max_weight_bps"] = max(
            0, parse_int(caps.get("max_weight_bps"), DEFAULT_MAX_WEIGHT_BPS)
        )
        STATE.caps["shorts"] = bool(caps.get("shorts", False))
        STATE.caps["leverage"] = bool(caps.get("leverage", False))

    fees = msg.get("fees")
    if isinstance(fees, dict):
        STATE.fees["fee_bps"] = max(0, parse_int(fees.get("fee_bps"), 25))
        STATE.fees["slippage_bps"] = min(
            10000, max(0, parse_int(fees.get("slippage_bps"), DEFAULT_SLIPPAGE_BPS))
        )
        STATE.fees["min_notional_quote_units"] = str(
            max(0, parse_int(fees.get("min_notional_quote_units"), 0))
        )

    warmup = parse_int(msg.get("warmup_bars"), 0)
    STATE.warmup_bars = max(0, warmup)

    symbols = msg.get("symbols")
    if isinstance(symbols, list):
        for item in symbols:
            if not isinstance(item, dict):
                continue
            symbol = item.get("symbol")
            if not isinstance(symbol, str) or not symbol:
                continue
            STATE.symbol_scales[symbol] = {
                "mint": item.get("mint"),
                "price_scale": parse_int(item.get("price_scale"), 0),
                "qty_scale": parse_int(item.get("qty_scale"), 0),
            }


def parse_account(msg):
    """Read the official quote-unit cash, equity, and SOL held quantity."""
    account = msg.get("account")
    if not isinstance(account, dict):
        account = {}
    cash = max(0, parse_int(account.get("cash_quote_units"), 0))
    equity = max(0, parse_int(account.get("equity_quote_units"), 0))
    held_qty = 0
    positions = account.get("positions")
    if isinstance(positions, list):
        for position in positions:
            if not isinstance(position, dict) or position.get("symbol") != SYMBOL:
                continue
            qty = max(0, parse_int(position.get("qty"), 0))
            if qty > held_qty:
                held_qty = qty
    return cash, equity, held_qty


def update_close_history(msg):
    bars = msg.get("bars")
    if not isinstance(bars, list):
        return
    for bar in bars:
        if not isinstance(bar, dict) or bar.get("symbol") != SYMBOL:
            continue
        close = parse_price(bar.get("c"))
        if close is not None and close > 0:
            STATE.closes.append(close)


def compute_rsi(closes, period=14):
    if len(closes) < period + 1:
        return None
    gains = 0.0
    losses = 0.0
    values = list(closes)
    for index in range(-period, 0):
        change = values[index] - values[index - 1]
        if change >= 0:
            gains += change
        else:
            losses -= change
    if losses == 0:
        return 100.0
    return 100.0 - (100.0 / (1.0 + gains / losses))


def compute_return(closes, lookback):
    if len(closes) < lookback + 1:
        return None
    base = closes[-lookback - 1]
    if base <= 0:
        return None
    return (closes[-1] - base) / base


def compute_drawdown_from_high(closes, lookback):
    if len(closes) < lookback:
        return None
    high = max(list(closes)[-lookback:])
    if high <= 0:
        return None
    return (closes[-1] - high) / high


def update_equity_and_brakes(equity):
    if equity <= 0:
        return
    STATE.equity_quote_units = equity
    if STATE.starting_equity is None:
        STATE.starting_equity = equity
    if STATE.equity_peak is None or equity > STATE.equity_peak:
        STATE.equity_peak = equity
    peak = STATE.equity_peak
    drawdown_bps = ((equity - peak) * 10000) // peak if peak > 0 else 0
    if drawdown_bps <= DD_BRAKE_2_BPS:
        STATE.dd_brake_level = 2
    elif drawdown_bps <= DD_BRAKE_1_BPS:
        STATE.dd_brake_level = 1
    else:
        STATE.dd_brake_level = 0


def update_crash_guard():
    if len(STATE.closes) < CRASH_GUARD_LOOKBACK + 1:
        STATE.crash_guard_active = False
        return
    result = compute_return(STATE.closes, CRASH_GUARD_LOOKBACK)
    STATE.crash_guard_active = result is not None and result < CRASH_GUARD_THRESH


def clear_position():
    STATE.position = None


def adopt_external_position(held_qty):
    """Reconcile an authoritative account position that predates local state."""
    if held_qty <= 0 or STATE.position is not None or not STATE.closes:
        return
    entry = STATE.closes[-1]
    STATE.position = {
        "entry_price": entry,
        "entry_bar": STATE.bar_index,
        "tier": "B",
        "high_water": entry,
        "trailing_active": False,
        "trail_price": None,
        "pending_buy": False,
        "held_seen": True,
        "sell_pending": False,
        "sell_wait_batches": 0,
    }


def reconcile_positions(held_qty):
    """Reconcile pending fills, actual holdings, and delayed sell retries."""
    STATE.held_qty = held_qty
    position = STATE.position
    if position is None:
        adopt_external_position(held_qty)
        return

    if held_qty > 0:
        position["pending_buy"] = False
        position["held_seen"] = True
        if position.get("sell_pending"):
            position["sell_wait_batches"] = position.get("sell_wait_batches", 0) + 1
        return

    if position.get("sell_pending"):
        # A zero authoritative quantity confirms that the sell filled.
        clear_position()
        return

    if position.get("pending_buy"):
        position["pending_buy_batches"] = position.get("pending_buy_batches", 0) + 1
        if position["pending_buy_batches"] >= PHANTOM_FILL_GRACE_BATCHES:
            # No account quantity three batches later means the buy was rejected.
            clear_position()
        return

    if position.get("held_seen"):
        # The account no longer reports the position (external close or liquidation).
        clear_position()


def check_exit_conditions(position, current_price):
    entry = position["entry_price"]
    tier = position["tier"]
    bars_held = STATE.bar_index - position["entry_bar"]
    result = (current_price - entry) / entry

    if result <= HARD_STOP:
        return "hard_stop"
    if bars_held < MIN_HOLD_BARS:
        return None

    if current_price > position.get("high_water", entry):
        position["high_water"] = current_price

    take_profit = TP_TIER_A if tier == "A" else TP_TIER_B
    if result >= take_profit:
        return "take_profit"

    if not position.get("trailing_active", False):
        if result >= TRAIL_ARM:
            position["trailing_active"] = True
            position["trail_price"] = current_price * (1.0 - TRAIL_DIST)
    else:
        trail_price = current_price * (1.0 - TRAIL_DIST)
        if trail_price > position["trail_price"]:
            position["trail_price"] = trail_price
        if current_price <= position["trail_price"]:
            return "trailing_stop"

    if bars_held >= TIME_STOP:
        return "time_stop"
    return None


def stake_bps_for_tier(tier, relaxed=False):
    stake = MAX_STAKE_BPS if tier == "A" else BASE_STAKE_BPS
    if STATE.dd_brake_level == 1:
        stake //= 2
    elif STATE.dd_brake_level >= 2:
        return 0
    if relaxed:
        stake //= 2
    return min(stake, MAX_STAKE_BPS)


def choose_entry():
    """Return (tier, relaxed, depth) for a SOL Tier A/B washout signal."""
    closes = STATE.closes
    rsi = compute_rsi(closes, 14)
    relaxed = (
        STATE.bar_index >= TRADE_FLOOR_BAR
        and STATE.trades_completed < MIN_TRADES_FOR_FLOOR
        and STATE.floor_cooldown_until <= STATE.bar_index
    )

    tier_a_depth = compute_drawdown_from_high(closes, TIER_A_LOOKBACK)
    if (
        tier_a_depth is not None
        and tier_a_depth <= TIER_A_DD_THRESH
        and rsi is not None
        and rsi <= TIER_A_RSI_THRESH
    ):
        return "A", False, tier_a_depth

    tier_b_depth = compute_return(closes, TIER_B_LOOKBACK)
    threshold = TIER_B_RELAXED_DD_THRESH if relaxed else TIER_B_DD_THRESH
    rsi_threshold = TIER_B_RELAXED_RSI_THRESH if relaxed else TIER_B_RSI_THRESH
    stabilized = len(closes) >= 2 and closes[-1] > closes[-2]
    if (
        tier_b_depth is not None
        and tier_b_depth <= threshold
        and (rsi is None or rsi <= rsi_threshold)
        and (stabilized or relaxed)
    ):
        return "B", relaxed, tier_b_depth
    return None


def build_order(side, qty=None, notional=None):
    """Construct and validate one official order with exactly five keys."""
    if side == "buy":
        order = {
            "side": "buy",
            "client_id": next_client_id(),
            "symbol": SYMBOL,
            "notional_quote_units": str(int(notional)),
            "max_slippage_bps": int(STATE.fees["slippage_bps"]),
        }
    else:
        order = {
            "side": "sell",
            "client_id": next_client_id(),
            "symbol": SYMBOL,
            "qty": str(int(qty)),
            "max_slippage_bps": int(STATE.fees["slippage_bps"]),
        }
    allowed = {
        "side",
        "client_id",
        "symbol",
        "notional_quote_units",
        "max_slippage_bps",
    } if side == "buy" else {
        "side",
        "client_id",
        "symbol",
        "qty",
        "max_slippage_bps",
    }
    if set(order) != allowed:
        raise ValueError("invalid official order shape")
    return order


def process_batch(msg):
    seq = msg.get("seq")
    orders = []
    try:
        STATE.bar_index += 1
        cash, equity, held_qty = parse_account(msg)
        STATE.cash_quote_units = cash
        update_close_history(msg)
        update_equity_and_brakes(equity)
        update_crash_guard()
        reconcile_positions(held_qty)

        # Warmup batches must still build history, but every warmup order is rejected.
        if not isinstance(seq, int) or seq < STATE.warmup_bars:
            return {"type": "reply", "seq": seq, "orders": []}

        # Exits use only the authoritative held quantity.
        position = STATE.position
        if (
            position is not None
            and held_qty > 0
            and not position.get("sell_pending")
            and STATE.closes
        ):
            reason = check_exit_conditions(position, STATE.closes[-1])
            if reason is not None:
                orders.append(build_order("sell", qty=held_qty))
                position["sell_pending"] = True
                position["sell_wait_batches"] = 0
                position["last_exit_reason"] = reason
                STATE.trades_completed += 1

        # Entries require no live/pending position and available protocol caps.
        may_enter = (
            STATE.position is None
            and held_qty == 0
            and not STATE.crash_guard_active
            and STATE.dd_brake_level < 2
            and STATE.caps["max_open_positions"] > 0
            and STATE.caps["max_orders_per_bar"] > 0
            and STATE.caps["max_weight_bps"] > 0
        )
        if may_enter:
            signal = choose_entry()
            if signal is not None:
                tier, relaxed, depth = signal
                stake_bps = stake_bps_for_tier(tier, relaxed)
                stake_bps = min(stake_bps, STATE.caps["max_weight_bps"])
                desired = (STATE.equity_quote_units * stake_bps) // 10000
                weight_cap = (
                    STATE.equity_quote_units * STATE.caps["max_weight_bps"]
                ) // 10000
                committed = sum(
                    int(order["notional_quote_units"])
                    for order in orders
                    if order["side"] == "buy"
                )
                cash_available = max(0, STATE.cash_quote_units - committed)
                notional = min(desired, weight_cap, cash_available)
                minimum = parse_int(STATE.fees["min_notional_quote_units"], 0)
                if notional >= minimum and notional > 0:
                    orders.append(build_order("buy", notional=notional))
                    entry = STATE.closes[-1]
                    STATE.position = {
                        "entry_price": entry,
                        "entry_bar": STATE.bar_index,
                        "tier": tier,
                        "high_water": entry,
                        "trailing_active": False,
                        "trail_price": None,
                        "pending_buy": True,
                        "pending_buy_batches": 0,
                        "held_seen": False,
                        "sell_pending": False,
                        "sell_wait_batches": 0,
                    }
                    if relaxed:
                        STATE.floor_cooldown_until = STATE.bar_index + 4

        max_orders = STATE.caps["max_orders_per_bar"]
        orders = orders[:max_orders]
    except Exception:
        # A valid batch always receives exactly one protocol-shaped reply.
        orders = []
    return {"type": "reply", "seq": seq, "orders": orders}


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(msg, dict):
            continue

        message_type = msg.get("type")
        if message_type == "hello":
            parse_hello(msg)
        elif message_type == "batch":
            reply = process_batch(msg)
            sys.stdout.write(json.dumps(reply, separators=(",", ":")) + "\n")
            sys.stdout.flush()
        elif message_type == "done":
            return
        # Unknown types receive no reply.


if __name__ == "__main__":
    main()
