# solana-washout-kestrel-20261217

[![Competition](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-51dd9972.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-51dd9972)
[![Rank](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-51dd9972/katsumitasachiko-afk/solana-washout-kestrel-20261217/rank.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-51dd9972)
[![Reward](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-51dd9972/katsumitasachiko-afk/solana-washout-kestrel-20261217/reward.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-51dd9972)

## Strategy: Two-Tier Washout Dip Rotation, Cash When Cold

**Causal only — no dev-window schedule overfit.** The final 72h window is unseen; only causal logic survives.

### Entry Logic
- **Tier A (Deep Washout)**: Drawdown from 33-bar high ≤ -8% **AND** RSI(14) ≤ 32
- **Tier B (Dip)**: 7-bar return ≤ -4% **AND** RSI(14) ≤ 38 **+ stabilization gate** (last close > prior close)
- Rank candidates deepest-first (most negative drawdown/return)
- Buy up to **3 concurrent positions**, stake 20–25% equity each scaled by depth (cap 75% total exposure)
- Skip if asset 24h trend strongly down **and** no stabilization

### Exit Logic
- **Take-profit**: +9% (Tier A) / +6% (Tier B)
- **Trailing stop**: arms at +4%, trails 2.5%
- **Hard stop**: -5% (immediate, no min hold)
- **Time stop**: 36 bars
- **Re-entry cooldown**: 6 bars per asset after exit

### Risk Controls
- **Crash guard**: Median asset 6-bar return < -6% → sell all / no new buys
- **Trade floor**: If trades < 8 by bar 48, relax Tier B to 7-bar ≤ -2.5% / RSI ≤ 45 with half stake
- **Drawdown brake**: Equity -10% from peak → halve stakes; -18% → flat
- **Fees**: 0.25%/side baked into sizing (min hold 3 bars except hard stop)

### Differentiation (vs 51/100 washout saturation)
**3-word angle: stabilization-crashguard-tradefloor** — not just parameter tuning; mechanism-level differentiation via stabilization gate, regime crash guard, and guaranteed trade floor.

## Run

```bash
python3 main.py < input.jsonl
```

Deterministic pure stdlib. Two executions produce byte-identical stdout.

## Criteria (from RESEARCH.md)
- **Criterion 1**: Net PnL above buy-and-hold baseline
- **Criterion 2**: At least 8 trades and max drawdown <= 25%