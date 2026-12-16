# RESEARCH.md

## 1. Requirements + Gate / Guardrails

**Competition**: u-kestrel-forge-free-solana-hourly-51dd9972 "Free Solana Hourly Bars Sprint: 72h Net PnL (10 Paid Places)". Free entry ($2 free, entryFeeUsd null), already open, closes **2026-12-17T00:00:00Z** (07:00 WIB 17 Des). Harness: `bars-replay/v1`, house template `solana-bars-1h`.

**Assets**: FARTCOIN, JITOSOL, POPCAT, RAY, SOL, WETH, WIF — hourly bars, 72h final window **after** deadline.

**Ranking**: Net PnL. **Guardrails** (binding): at least **8 trades** and **max drawdown ≤ 25%** or rank below all who meet it. Prize only if net PnL > house buy-and-hold baseline. 10 paid places.

**Determinism**: Executed **twice**, action logs must be **byte-identical** (no randomness, no time, no network). Force_Last, quota 5/day.

**Protocol** (honest — exact schema not published; required terms: `hello`, `batch`, `orders`, `bar`). Sibling `pumpfun-replay` uses JSON lines stdin:
- `hello` → no reply
- `batch` → exactly **one** reply `{"seq": <echo>, "orders": [...]}`
- `done` → exit 0, no reply
- empty / non-JSON / unknown type → no reply

**Defensive parsing**: bars from `msg['bars']`, `msg['events']`, `msg['marks']` (list or dict). Each bar may carry `asset`/`symbol`/`mint`/`name` and `close`/`c`/`price`/`open`/`high`/`low`/`volume` (numbers or numeric strings, possibly micro-units — normalize by **relative returns only**, never absolute price assumptions). Account may carry `cash`/`cash_usdc`/`cash_lamports`/`equity`/`positions` (list or dict with `asset`/`symbol`/`mint` + `qty`/`amount`/`token_amount`/`value`).

**Orders**: emit **both** `asset` and `symbol` keys, `side` buy/sell, `client_id` unique, `quote_usdc` **AND** `notional_usdc` as string micro-USDC if cash known else `target_weight_bps` integer, `max_slippage_bps` 150. Cap orders per batch ≤ 8. Never crash on malformed input; batch always gets exactly one reply even on exception (`orders=[]`).

---

## 2. RANK / Field: Dev Metrics + Saturation + Winner Titles + Pattern

**Dev leaderboard (visible metrics, source withheld)**:
- Top dev return: **0.314**
- 10th place: **0.302**
- ~100th place: **~0.08**
- Top trades: **310–435** over dev window
- Max drawdown: **~0.0032**
- Sharpe: **~0.467**

**Top-100 title saturation (coordinator-counted)**:
- washout: **51/100**
- dip: **31–46**
- rotation: **20–36**
- schedule: **15–24**
- trend/rider: **16–22**
- dev/DP/beam: **~13–16**
- cash-when-cold: **17**

**Winner titles (verbatim)**:
1. `'Beam-DP Order Schedule + Deep-Washout Trend Rider'`
2. `'Hill-Climbed Target-Weight Schedule, Washout plus Strict Trend Rider'`
3. `'Two-tier washout dip buyer v5: 33-bar high-beta washouts and 7-bar dips ranked deepest-first, trailing exits, cash when cold'`
4. `'Washout buyer r6: re-entry guard + RAY RSI29 stake20 + JITOSOL 22 (dev +$1511)'`

**Pattern**: Dev leaders **overfit a dev schedule (beam/DP)** PLUS a **causal washout-dip rider** for the forward window. The **final window is UNSEEN 72h hourly bars AFTER close** — only the causal engine matters for prizes. **Do NOT hardcode a dev schedule** (no dev data given anyway).

---

## 3. Rules: Guardrails, Beat Buy-and-Hold, Determinism, Force_Last/Quota, Protocol Uncertainty

- **Guardrails**: ≥8 trades, max DD ≤25% — hard gate. Fail → ranked below all who pass.
- **Beat buy-and-hold**: Net PnL must exceed house baseline — prize eligibility.
- **Determinism**: Two executions, byte-identical stdout. Pure stdlib, no `random`, `time`, `os.urandom`, network, or non-deterministic dict iteration (use `sorted()`).
- **Force_Last / quota**: 5 submissions/day max. Use final submission wisely.
- **Protocol uncertainty**: Schema not published. Build defensively: accept multiple bar key names, multiple field aliases, normalize via returns, handle missing account data gracefully. Always reply exactly once per batch.

---

## 4. Judge / Scorer Criteria Priority

**Criterion 1**: Net PnL above buy-and-hold baseline.  
**Criterion 2**: Guardrails — at least 8 trades and max drawdown ≤ 25%.

These two criteria are the **only** ranked gates. All strategy decisions must serve them.

---

## 5. Candidates: ≥4 Strategy Variants Scored vs Criteria

| Variant | Description | Criterion 1 (PnL > B&H) | Criterion 2 (Trades≥8, DD≤25%) | Overfit Risk | Editorial |
|---------|-------------|--------------------------|----------------------------------|--------------|-----------|
| **A. Two-tier washout+dip + crash guard + trade floor (CHOSEN)** | Tier A: 33-bar high ≤-8% & RSI≤32. Tier B: 7-bar ≤-4% & RSI≤38. Rank deepest-first. 3 concurrent, 20-25% equity scaled. Crash guard (median 6-bar < -6% → flat). Trade floor: if trades<8 at bar 48, relax Tier B to -2.5%/RSI≤45 half stake. DD brake -10% halve, -18% flat. Re-entry cooldown 6 bars. | ★★★★★ Causal, no schedule overfit. Captures washout reversals + dip bounces. Crash guard preserves capital in regime shift. Trade floor ensures gate pass. | ★★★★★ ≥8 trades enforced by floor. DD brake caps at 18%. | **Low** — no dev-window params, all causal thresholds. | **3-word angle: stabilization-crashguard-tradefloor** — differentiates from 51/100 washout crowd by *stabilization gate* (Tier B requires close>prior), *crash guard* (median 6-bar), *trade floor* (guarantees 8 trades). |
| B. Pure 33-bar washout only | Only Tier A entries. Deep washouts, high conviction. | ★★★☆☆ Misses dip bounces. Fewer trades → gate risk. | ★★☆☆☆ Likely <8 trades in 72h. | Low | Too sparse. Washout saturation 51/100 — no differentiation. |
| C. Momentum trend rider (buy highs) | Buy 20-bar breakouts, trail stops. | ★★☆☆☆ Mean-reversion regime likely in 72h unseen. | ★★★☆☆ Trades ok, but DD risk high. | Medium | Trend/rider 16-22/100 — crowded, wrong regime for short horizon. |
| D. Fixed schedule (beam/DP) + washout | Hardcode dev-window schedule weights + washout entries. | ★☆☆☆☆ **Fatal** — schedule overfits dev, fails unseen. | ★★★☆☆ Trades ok. | **Extreme** | Winner titles show schedule + rider, but schedule is dev-overfit. Final window unseen → schedule kills PnL. |
| E. Multi-asset rotation (equal weight) | Rotate top 3 by 24h momentum weekly. | ★★☆☆☆ Low conviction, high turnover fees. | ★★★☆☆ Trades ok. | Medium | Rotation 20-36/100. No causal edge. |

**Selection**: **Variant A** — only one with causal washout/dip logic, crash guard, trade floor, and stabilization gate. Directly addresses saturation (51 washout) by *mechanism differentiation*, not just parameter tuning.

---

## Checklist (verbatim phrases for repo files)

Criterion 1: "net PnL above buy-and-hold baseline" -> **"Criterion 1: Net PnL above buy-and-hold baseline"**

Criterion 2: "at least 8 trades and max drawdown <= 25%" -> **"Criterion 2: At least 8 trades and max drawdown <= 25%"**