#!/usr/bin/env python3
"""Synthetic test: hello -> 72 batches with deterministic pseudo prices -> done."""

import json
import subprocess
import sys

ASSETS = ("FARTCOIN", "JITOSOL", "POPCAT", "RAY", "SOL", "WETH", "WIF")

# Deterministic pseudo prices with dips/recoveries
# Each asset gets a base price and a pattern
BASE_PRICES = {
    "FARTCOIN": 1.0,
    "JITOSOL": 180.0,
    "POPCAT": 0.5,
    "RAY": 2.5,
    "SOL": 150.0,
    "WETH": 2000.0,
    "WIF": 2.0,
}

def generate_price(asset: str, bar: int) -> float:
    """Deterministic price with engineered dips at specific bars."""
    base = BASE_PRICES[asset]
    # Create different patterns per asset using bar index
    # Dip patterns at bars: 10-12, 25-27, 40-42, 55-57 (washout/dip zones)
    cycle = bar % 72
    
    # Asset-specific phase offset
    phase = {"FARTCOIN": 0, "JITOSOL": 5, "POPCAT": 10, "RAY": 15, "SOL": 20, "WETH": 25, "WIF": 30}[asset]
    c = (cycle + phase) % 72
    
    # Base trend: slight upward drift
    trend = 1.0 + bar * 0.0005
    
    # Dip zones: deep washout at 10-12 (33-bar high context), dip at 25-27, etc.
    dip = 1.0
    if 10 <= c <= 12:      # Deep washout zone (~ -10%)
        dip = 0.90
    elif 13 <= c <= 15:    # Recovery
        dip = 0.97
    elif 25 <= c <= 27:    # Dip zone (~ -5%)
        dip = 0.95
    elif 28 <= c <= 30:    # Recovery
        dip = 1.01
    elif 40 <= c <= 42:    # Another dip
        dip = 0.96
    elif 43 <= c <= 45:
        dip = 1.02
    elif 55 <= c <= 57:    # Late dip
        dip = 0.94
    elif 58 <= c <= 60:
        dip = 1.03
    
    # Micro-noise (deterministic)
    noise = 1.0 + ((bar * 7 + hash(asset) % 100) % 200 - 100) / 100000.0
    
    return base * trend * dip * noise

def build_batch(seq: int) -> dict:
    bars = []
    for asset in ASSETS:
        # Generate 33+ bars of history for each batch
        # We'll send current bar only; the bot accumulates history
        close = generate_price(asset, seq)
        bars.append({
            "asset": asset,
            "close": close,
            "open": close * 0.999,
            "high": close * 1.002,
            "low": close * 0.998,
            "volume": 1000000,
        })
    return {
        "type": "batch",
        "seq": seq,
        "bars": bars,
        "account": {
            "cash_usdc": 1000000000,  # 1000 USDC in micro
            "equity": 1000000000,
        }
    }

def main():
    # Build input
    lines = []
    lines.append(json.dumps({"type": "hello"}))
    for seq in range(1, 73):
        lines.append(json.dumps(build_batch(seq)))
    lines.append("")  # empty line
    lines.append("not json")  # non-JSON line
    lines.append(json.dumps({"type": "unknown", "seq": 999}))  # unknown type
    lines.append(json.dumps({"type": "done"}))
    
    input_data = "\n".join(lines) + "\n"
    
    # Run the bot
    proc = subprocess.run(
        [sys.executable, "main.py"],
        input=input_data.encode(),
        capture_output=True,
        cwd="/home/hatch/workspace/makefun/solana-washout-kestrel-20261217",
    )
    
    stdout = proc.stdout.decode()
    stderr = proc.stderr.decode()
    
    print("=== STDOUT ===")
    print(stdout)
    print("=== STDERR ===")
    print(stderr)
    print(f"=== EXIT CODE: {proc.returncode} ===")
    
    # Parse replies
    replies = []
    for line in stdout.strip().split("\n"):
        if line.strip():
            try:
                replies.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    
    print(f"\n=== REPLIES COUNT: {len(replies)} ===")
    seqs = [r.get("seq") for r in replies]
    print(f"Seqs: {seqs}")
    
    total_orders = sum(len(r.get("orders", [])) for r in replies)
    print(f"Total orders: {total_orders}")
    
    # Check buy/sell counts
    buys = 0
    sells = 0
    for r in replies:
        for o in r.get("orders", []):
            if o.get("side") == "buy":
                buys += 1
            elif o.get("side") == "sell":
                sells += 1
    print(f"Buys: {buys}, Sells: {sells}, Completed trades (sells): {sells}")
    
    # Verify seqs are 1..72
    expected = list(range(1, 73))
    if seqs == expected:
        print("✓ Seqs match 1..72")
    else:
        print(f"✗ Seqs mismatch! Expected {expected[:10]}... got {seqs[:10]}...")
    
    if total_orders >= 8:
        print("✓ Orders >= 8 (guardrail check)")
    else:
        print(f"✗ Orders < 8: {total_orders}")
    
    if proc.returncode == 0:
        print("✓ Exit code 0")
    else:
        print(f"✗ Exit code {proc.returncode}")
    
    return stdout, replies

if __name__ == "__main__":
    main()