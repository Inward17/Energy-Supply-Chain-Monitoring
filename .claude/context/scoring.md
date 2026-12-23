# Scoring model

**SDI** = 100 × (w1·P_risk + w2·ΔD_vessel + w3·ΔP_price + w4·ΔP_freight)
weights 0.50 / 0.25 / 0.10 / 0.15 (`SDI_W1..W4`, `src/utils/metrics.py`).

Bands (`constants.SDI_BANDS`, returned as `sdi_band`):
LOW <30 · MODERATE <50 · ELEVATED <65 · SEVERE <80 · CRITICAL.

- **P_risk**: max (not sum) of decayed event contributions. Half-life by
  `disruption_type`. Indirect chokepoint exposure ×0.5; producer reached only via
  a transit chokepoint ×0.7. `directly_affected_chokepoints` NULL = legacy row →
  full severity; `[]` = indirect.
- **ΔD_vessel**: PortWatch tanker transits, 7-day mean vs the fixed 2025 average
  (rolling would normalise the 2026 Hormuz closure). Gates: ≥4 days, ≤10 days
  old, ≥3 chokepoints; else `ais_status` partial/unavailable.
- **ΔP**: Brent z-score vs 30-day mean/σ; **ΔF**: BOAT ETF stress.
- Confidence band applies only to the geopolitical component.
- Backtests use a 3-signal composite (vessel weight redistributed); live does not.

Sentinel returns `{"events":[...]}` → list; types normalised to a fixed set,
severity/confidence clamped, text truncated. Backtest takes the max-severity
event per day (`run_backtest.pick_day_event`).

**Data health** (frontend `feedHealth`): transits ok/partial/down; news stale when nothing was scored for
24 h (`event_source_at` only dates the event driving the score);
market stale >3 calendar days; Gemini configured. Missing vessel term is shown
as "no data", never as 0.
