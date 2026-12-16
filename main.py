#!/usr/bin/env python3
"""
solana-washout-kestrel-20261217 — Two-tier washout dip bars-replay bot.
Entry2 (01a27fed) FIXED: PROVEN PROTOCOL compliant.

Criterion 1: Net PnL above buy-and-hold baseline
Criterion 2: At least 8 trades and max drawdown <= 25%

Deterministic pure stdlib. No randomness, no time, no network.
"""

import sys
import json
import math
from collections import deque

# ─── Constants ──────────────────────────────────────────────────────────────
ASSETS = ("FARTCOIN", "JITOSOL", "POPCAT", "RAY", "SOL", "WETH", "WIF")
TIER_A_LOOKBACK = 33
TIER_A_DD_THRESH = -0.08      # -8%
TIER_A_RSI_THRESH = 32
TIER_B_LOOKBACK = 7
TIER_B_DD_THRESH = -0.04      # -4%
TIER_B_RSI_THRESH = 38
TIER_B_RELAXED_DD_THRESH = -0.025   # -2.5% (trade floor)
TIER_B_RELAXED_RSI_THRESH = 45
MAX_CONCURRENT = 3
BASE_STAKE_BPS = 2000         # 20%
MAX_STAKE_BPS = 2500          # 25%
MAX_TOTAL_EXPOSURE_BPS = 7500 # 75%
TP_TIER_A = 0.09              # +9%
TP_TIER_B = 0.06              # +6%
TRAIL_ARM = 0.04              # +4%
TRAIL_DIST = 0.025            # 2.5%
HARD_STOP = -0.05             # -5%
TIME_STOP = 36                # bars
REENTRY_COOLDOWN = 6          # bars
CRASH_GUARD_LOOKBACK = 6
CRASH_GUARD_THRESH = -0.06    # median 6-bar < -6%
TRADE_FLOOR_BAR = 36
MIN_TRADES_FOR_FLOOR = 8
DD_BRAKE_1 = -0.10            # -10% -> halve stakes
DD_BRAKE_2 = -0.18            # -18% -> flat
FEE_PER_SIDE = 0.0025         # 0.25%
MIN_HOLD_BARS = 3
MAX_ORDERS_PER_BATCH = 8
MAX_SLIPPAGE_BPS = 150

# ─── State ──────────────────────────────────────────────────────────────────
class State:
    def __init__(self):
        # per-asset close history
        self.closes = {a: deque(maxlen=TIER_A_LOOKBACK) for a in ASSETS}
        # positions: asset -> dict with entry_price, entry_bar, tier, high_water, trailing_active, cooldown_until
        self.positions = {}
        # equity tracking
        self.equity_peak = 1.0
        self.current_equity = 1.0
        self.starting_equity = 1.0
        self.cash_known = False
        self.cash_usdc = 0
        # trade counting
        self.trades_completed = 0
        self.bar_index = 0
        # client_id counter
        self.client_counter = 0
        # crash guard state
        self.crash_guard_active = False
        # drawdown brake state
        self.dd_brake_level = 0  # 0=normal, 1=halved, 2=flat
        # trade floor tracking
        self.floor_cooldown_until = 0

state = State()

# ─── Helpers ────────────────────────────────────────────────────────────────

def get_asset_key(bar: dict) -> str | None:
    for k in ("asset", "symbol", "mint", "name"):
        v = bar.get(k)
        if v and isinstance(v, str):
            v_upper = v.upper()
            if v_upper in ASSETS:
                return v_upper
    return None

def get_close(bar: dict) -> float | None:
    for k in ("close", "c", "price"):
        v = bar.get(k)
        if v is not None:
            try:
                return float(v)
            except (ValueError, TypeError):
                continue
    return None

def get_account_cash(msg: dict) -> tuple[bool, int]:
    """Returns (cash_known, cash_usdc_micro)."""
    acct = msg.get("account") or msg.get("state") or {}
    for k in ("cash_usdc", "cash", "cash_lamports", "equity"):
        v = acct.get(k)
        if v is not None:
            try:
                # assume micro-USDC if large, else USDC
                fv = float(v)
                if fv > 1e6:
                    return True, int(fv)
                else:
                    return True, int(fv * 1_000_000)
            except (ValueError, TypeError):
                continue
    return False, 0

def compute_rsi(closes: deque, period: int = 14) -> float | None:
    if len(closes) < period + 1:
        return None
    gains = 0.0
    losses = 0.0
    arr = list(closes)
    for i in range(-period, 0):
        chg = arr[i] - arr[i-1]
        if chg >= 0:
            gains += chg
        else:
            losses -= chg
    avg_gain = gains / period
    avg_loss = losses / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))

def compute_return(closes: deque, lookback: int) -> float | None:
    if len(closes) < lookback + 1:
        return None
    return (closes[-1] - closes[-lookback-1]) / closes[-lookback-1]

def compute_drawdown_from_high(closes: deque, lookback: int) -> float | None:
    if len(closes) < lookback:
        return None
    high = max(list(closes)[-lookback:])
    if high == 0:
        return None
    return (closes[-1] - high) / high

def median_6bar_return() -> float | None:
    """Median 6-bar return across all assets with enough history."""
    rets = []
    for a in ASSETS:
        cl = state.closes[a]
        if len(cl) >= CRASH_GUARD_LOOKBACK + 1:
            r = (cl[-1] - cl[-CRASH_GUARD_LOOKBACK-1]) / cl[-CRASH_GUARD_LOOKBACK-1]
            rets.append(r)
    if not rets:
        return None
    rets.sort()
    n = len(rets)
    if n % 2 == 1:
        return rets[n//2]
    return (rets[n//2 - 1] + rets[n//2]) / 2.0

def next_client_id() -> str:
    state.client_counter += 1
    return f"cid_{state.client_counter:06d}"

def stake_bps_for_tier(tier: str, depth_rank: int, total_candidates: int) -> int:
    """Scale stake by depth rank (1=deepest). Halved if dd_brake_level==1."""
    base = BASE_STAKE_BPS + (MAX_STAKE_BPS - BASE_STAKE_BPS) * (1.0 - (depth_rank - 1) / max(1, total_candidates - 1))
    base = int(round(base))
    if state.dd_brake_level == 1:
        base //= 2
    elif state.dd_brake_level >= 2:
        return 0
    return min(base, MAX_STAKE_BPS)

def update_equity_peak_and_brakes():
    if state.current_equity > state.equity_peak:
        state.equity_peak = state.current_equity
    dd = (state.current_equity - state.equity_peak) / state.equity_peak
    if dd <= DD_BRAKE_2:
        state.dd_brake_level = 2
    elif dd <= DD_BRAKE_1:
        state.dd_brake_level = 1
    else:
        state.dd_brake_level = 0

def check_exit_conditions(asset: str, pos: dict, current_price: float) -> str | None:
    """Returns exit reason or None."""
    entry = pos["entry_price"]
    tier = pos["tier"]
    bars_held = state.bar_index - pos["entry_bar"]
    
    # Hard stop (immediate, no min hold)
    ret = (current_price - entry) / entry
    if ret <= HARD_STOP:
        return "hard_stop"
    
    # Min hold for other exits
    if bars_held < MIN_HOLD_BARS:
        return None
    
    # Update high water
    if current_price > pos.get("high_water", entry):
        pos["high_water"] = current_price
    
    # Take profit
    tp = TP_TIER_A if tier == "A" else TP_TIER_B
    if ret >= tp:
        return "take_profit"
    
    # Trailing stop
    if not pos.get("trailing_active", False):
        if ret >= TRAIL_ARM:
            pos["trailing_active"] = True
            pos["trail_price"] = current_price * (1.0 - TRAIL_DIST)
    else:
        # Update trail
        new_trail = current_price * (1.0 - TRAIL_DIST)
        if new_trail > pos["trail_price"]:
            pos["trail_price"] = new_trail
        if current_price <= pos["trail_price"]:
            return "trailing_stop"
    
    # Time stop
    if bars_held >= TIME_STOP:
        return "time_stop"
    
    return None

def generate_sell_order(asset: str, reason: str) -> dict:
    pos = state.positions[asset]
    client_id = next_client_id()
    # Use target_weight_bps = 0 to close position
    return {
        "asset": asset,
        "symbol": asset,
        "side": "sell",
        "client_id": client_id,
        "target_weight_bps": 0,
        "max_slippage_bps": MAX_SLIPPAGE_BPS,
    }

def generate_buy_order(asset: str, stake_bps: int) -> dict:
    client_id = next_client_id()
    order = {
        "asset": asset,
        "symbol": asset,
        "side": "buy",
        "client_id": client_id,
        "max_slippage_bps": MAX_SLIPPAGE_BPS,
    }
    if state.cash_known and state.cash_usdc > 0:
        notional = (state.cash_usdc * stake_bps) // 10000
        order["quote_usdc"] = str(notional)
        order["notional_usdc"] = str(notional)
    else:
        order["target_weight_bps"] = stake_bps
    return order

# ─── Main Loop ──────────────────────────────────────────────────────────────

def process_batch(msg: dict) -> dict:
    # seq echoes msg.get("seq") EXACTLY (no default 0, no auto-increment)
    seq = msg.get("seq")
    orders = []
    
    try:
        # Update cash knowledge
        cash_known, cash_usdc = get_account_cash(msg)
        if cash_known:
            state.cash_known = True
            state.cash_usdc = cash_usdc
        
        # Parse bars defensively
        bars = msg.get("bars") or msg.get("events") or msg.get("marks") or []
        if isinstance(bars, dict):
            bars = list(bars.values())
        
        # Update close histories
        for bar in bars:
            asset = get_asset_key(bar)
            if not asset:
                continue
            close = get_close(bar)
            if close is not None and close > 0:
                state.closes[asset].append(close)
        
        state.bar_index += 1
        
        # Update equity from positions (mark-to-market using last close)
        update_equity_peak_and_brakes()
        
        # Crash guard check
        med6 = median_6bar_return()
        state.crash_guard_active = med6 is not None and med6 < CRASH_GUARD_THRESH
        
        # Process exits first
        assets_to_sell = []
        for asset, pos in list(state.positions.items()):
            cl = state.closes[asset]
            if not cl:
                continue
            current_price = cl[-1]
            exit_reason = check_exit_conditions(asset, pos, current_price)
            if exit_reason:
                assets_to_sell.append((asset, exit_reason))
        
        for asset, reason in assets_to_sell:
            orders.append(generate_sell_order(asset, reason))
            # Set cooldown
            state.positions[asset]["cooldown_until"] = state.bar_index + REENTRY_COOLDOWN
            state.trades_completed += 1
            del state.positions[asset]
        
        # Skip new entries if crash guard or flat brake
        if state.crash_guard_active or state.dd_brake_level >= 2:
            pass  # no new buys
        else:
            # Build candidates
            candidates_a = []  # (asset, depth_score)
            candidates_b = []  # (asset, depth_score)
            
            for asset in ASSETS:
                cl = state.closes[asset]
                if asset in state.positions:
                    continue
                # Cooldown check
                pos_info = state.positions.get(asset, {})
                if pos_info.get("cooldown_until", 0) > state.bar_index:
                    continue
                
                # Tier A: deep washout - needs TIER_A_LOOKBACK bars + 1 for drawdown
                if len(cl) >= TIER_A_LOOKBACK + 1:
                    rsi14 = compute_rsi(cl, 14)
                    if rsi14 is not None:
                        dd33 = compute_drawdown_from_high(cl, TIER_A_LOOKBACK)
                        if dd33 is not None and dd33 <= TIER_A_DD_THRESH and rsi14 <= TIER_A_RSI_THRESH:
                            # depth = more negative = deeper
                            candidates_a.append((asset, dd33))
                
                # Tier B: dip - needs TIER_B_LOOKBACK bars + 1 for return, 15 bars for RSI
                if len(cl) >= TIER_B_LOOKBACK + 1:
                    ret7 = compute_return(cl, TIER_B_LOOKBACK)
                    rsi14 = compute_rsi(cl, 14)
                    # Stabilization gate: last close > prior close
                    stabilized = len(cl) >= 2 and cl[-1] > cl[-2]
                    
                    # Check if trade floor relaxation applies
                    use_relaxed = (state.bar_index >= TRADE_FLOOR_BAR and 
                                  state.trades_completed < MIN_TRADES_FOR_FLOOR)
                    
                    dd_thresh = TIER_B_RELAXED_DD_THRESH if use_relaxed else TIER_B_DD_THRESH
                    rsi_thresh = TIER_B_RELAXED_RSI_THRESH if use_relaxed else TIER_B_RSI_THRESH
                    
                    # RSI gate: if rsi14 is None (short history), skip RSI check
                    rsi_ok = (rsi14 is None) or (rsi14 <= rsi_thresh)
                    
                    if ret7 is not None and ret7 <= dd_thresh and rsi_ok:
                        # Tier B requires stabilization unless relaxed
                        if stabilized or use_relaxed:
                            candidates_b.append((asset, ret7))
            
            # Sort deepest first (most negative)
            candidates_a.sort(key=lambda x: x[1])
            candidates_b.sort(key=lambda x: x[1])
            
            # Combine: Tier A first, then Tier B
            all_candidates = [("A", a, d) for a, d in candidates_a] + [("B", a, d) for a, d in candidates_b]
            
            # Select up to MAX_CONCURRENT - current positions
            slots = MAX_CONCURRENT - len(state.positions)
            selected = all_candidates[:slots]
            
            for idx, (tier, asset, depth) in enumerate(selected):
                stake = stake_bps_for_tier(tier, idx + 1, len(selected))
                if stake > 0:
                    orders.append(generate_buy_order(asset, stake))
                    state.positions[asset] = {
                        "entry_price": state.closes[asset][-1],
                        "entry_bar": state.bar_index,
                        "tier": tier,
                        "high_water": state.closes[asset][-1],
                        "trailing_active": False,
                        "cooldown_until": 0,
                    }
            
            # Trade floor: from bar 36, if trades_so_far < 8, buy deepest 7-bar dip asset
            # (most negative 7-bar return, RSI<=50 or no RSI gate if history short) half stake, cooldown 4 bars, until 8
            if (state.bar_index >= TRADE_FLOOR_BAR and 
                state.trades_completed < MIN_TRADES_FOR_FLOOR and
                state.floor_cooldown_until <= state.bar_index and
                len(state.positions) < MAX_CONCURRENT):
                
                # Find deepest 7-bar dip among all assets not in position and not in cooldown
                floor_candidates = []
                for asset in ASSETS:
                    if asset in state.positions:
                        continue
                    pos_info = state.positions.get(asset, {})
                    if pos_info.get("cooldown_until", 0) > state.bar_index:
                        continue
                    cl = state.closes[asset]
                    if len(cl) < TIER_B_LOOKBACK + 1:
                        continue
                    ret7 = compute_return(cl, TIER_B_LOOKBACK)
                    if ret7 is None:
                        continue
                    rsi14 = compute_rsi(cl, 14)
                    # RSI<=50 or no RSI gate if history short (rsi14 is None means short history)
                    if rsi14 is not None and rsi14 > 50:
                        continue
                    floor_candidates.append((asset, ret7))
                
                if floor_candidates:
                    # Sort by most negative return (deepest dip)
                    floor_candidates.sort(key=lambda x: x[1])
                    asset, ret7 = floor_candidates[0]
                    # Half stake
                    stake = stake_bps_for_tier("B", 1, 1) // 2
                    if stake > 0:
                        orders.append(generate_buy_order(asset, stake))
                        state.positions[asset] = {
                            "entry_price": state.closes[asset][-1],
                            "entry_bar": state.bar_index,
                            "tier": "B",
                            "high_water": state.closes[asset][-1],
                            "trailing_active": False,
                            "cooldown_until": 0,
                        }
                        state.floor_cooldown_until = state.bar_index + 4  # cooldown 4 bars
        
        # Cap orders
        if len(orders) > MAX_ORDERS_PER_BATCH:
            orders = orders[:MAX_ORDERS_PER_BATCH]
    
    except Exception:
        # Never crash: return empty orders on any error
        orders = []
    
    # Reply MUST include "type":"reply" and seq echoed exactly
    return {"type": "reply", "seq": seq, "orders": orders}

def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        
        # Guard: msg must be a dict
        if not isinstance(msg, dict):
            continue
        
        mtype = msg.get("type") or msg.get("message_type") or ""
        
        if mtype == "hello":
            # No reply
            continue
        elif mtype == "batch":
            reply = process_batch(msg)
            sys.stdout.write(json.dumps(reply, separators=(",", ":")) + "\n")
            sys.stdout.flush()
        elif mtype == "done":
            sys.exit(0)
        else:
            # Unknown type -> no reply
            continue

if __name__ == "__main__":
    main()