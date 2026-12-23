"""
src/agents/modeler_agent.py
────────────────────────────
Deterministic impact evaluation layer — zero LLM calls.

Reads pre-cached data from local Postgres and applies algebraic
formulas to produce the composite Supply Disruption Index (SDI)
and supporting impact metrics.

SDI = w1·P_risk + w2·ΔD_vessel + w3·ΔP_price + w4·ΔP_freight

All outputs are structured dicts consumed directly by app.py.
"""

from __future__ import annotations

import logging
import os
import re
from datetime import datetime, timezone
from typing import Any

from src.database.postgres_db import (
    fetch_risk_events,
    fetch_chokepoint_transits,
)
from src.ingestion.market_trawler import get_brent_rolling_stats
from src.ingestion.freight_trawler import get_freight_rolling_stats
from src.utils.metrics import (
    supply_disruption_index,
    normalise_price_delta,
    normalise_freight_delta,
    normalise_vessel_density_delta,
    estimate_price_impact,
    compute_resilience_score,
    flow_weighted_risk,
    _W1, _W2, _W3, _W4,
)
from src.utils.constants import (
    ELEVATED_RISK_THRESHOLD,
    sdi_band,
    FIXER_BRENT_FALLBACK_USD,
    CHOKEPOINT_TANKER_BASELINE,
    MODELER_BASELINE_RISK,
    PRODUCER_CHOKEPOINT_INFER_DISCOUNT,
    CHOKEPOINT_INDIRECT_MENTION_DISCOUNT,
    PRODUCER_NATIONS,
    PRODUCER_TO_CHOKEPOINTS,
    RISK_EVENT_HALF_LIFE_DAYS_BY_TYPE,
    canonical_country_name,
    canonical_chokepoint_name,
)

logger = logging.getLogger(__name__)

# Chokepoint daily oil flow (million barrels/day) for price impact calculation
_CHOKEPOINT_FLOWS: dict[str, float] = {
    "Strait of Hormuz":    21.0,
    "Strait of Malacca":   16.0,
    "Suez Canal":           9.5,
    "Bab-el-Mandeb":        8.8,
    "Cape of Good Hope":    5.0,
    "Turkish Straits":      2.9,
    "Strait of Gibraltar":  1.5,
    "Panama Canal":         0.8,
}

_MARKET_MAX_AGE_DAYS = int(os.getenv("MARKET_MAX_AGE_DAYS", "5"))
#: Tanker transits: average the newest 7 published days, need at least 4 of
#: them, and ignore a chokepoint whose newest day is older than 10 days
#: (PortWatch normally lags about 3).
_TRANSIT_WINDOW_DAYS = 7
_TRANSIT_MIN_DAYS = 4
_TRANSIT_MAX_AGE_DAYS = 10
_TRANSIT_MIN_CHOKEPOINTS = 3
_MAX_RISK_SCORE = 0.95



def _as_utc_datetime(value: Any) -> datetime | None:
    """Normalise DB/JSON timestamps without treating processing time as source time."""
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _event_timestamp(event: dict[str, Any]) -> datetime | None:
    """Prefer article fetch time; created_at may only be delayed processing time."""
    return _as_utc_datetime(event.get("source_fetched_at") or event.get("created_at"))


def _decayed_risk(
    raw_risk: float,
    event_time: datetime | None,
    now: datetime,
    disruption_type: str | None = None,
) -> float:
    """Decay excess risk toward baseline rather than cancelling decay in an average."""
    bounded = max(MODELER_BASELINE_RISK, min(_MAX_RISK_SCORE, raw_risk))
    age_days = (
        max(0.0, (now - event_time).total_seconds() / 86400.0)
        if event_time
        else 3.0
    )
    event_type = str(disruption_type or "unknown").strip().lower()
    half_life_days = RISK_EVENT_HALF_LIFE_DAYS_BY_TYPE.get(
        event_type,
        RISK_EVENT_HALF_LIFE_DAYS_BY_TYPE["default"],
    )
    decay = 0.5 ** (age_days / half_life_days)
    return MODELER_BASELINE_RISK + (bounded - MODELER_BASELINE_RISK) * decay


def _event_risk(
    event: dict[str, Any],
    now: datetime,
    multiplier: float = 1.0,
) -> float:
    severity = float(event.get("severity", 0.0) or 0.0)
    return _decayed_risk(
        severity * multiplier,
        _event_timestamp(event),
        now,
        event.get("disruption_type"),
    )


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _market_feed_is_fresh(stats: dict[str, Any], now: datetime) -> bool:
    if (
        stats.get("status") != "available"
        or float(stats.get("current_price", 0.0) or 0.0) <= 0
        or not stats.get("latest_date")
    ):
        return False
    try:
        latest = datetime.fromisoformat(str(stats["latest_date"])[:10]).date()
    except ValueError:
        return False
    age_days = (now.date() - latest).days
    return 0 <= age_days <= _MARKET_MAX_AGE_DAYS


def get_current_freight_index(
    now: datetime | None = None,
    stats: dict[str, Any] | None = None,
) -> float:
    """Return the cache-backed freight stress index, or neutral when unavailable.

    Fixer consumes this narrow helper so procurement freight pricing uses the
    same normalised BOAT signal as the SDI without rebuilding the full score.
    """
    current_time = now or datetime.now(timezone.utc)
    freight = stats if stats is not None else get_freight_rolling_stats()
    if not _market_feed_is_fresh(freight, current_time):
        return 0.5
    return normalise_freight_delta(
        current_freight=float(freight["current_price"]),
        rolling_mean=float(freight["rolling_mean"]),
        rolling_std=float(freight["rolling_std"]),
    )


def _known_producer_countries() -> set[str]:
    """Read the matrix population from the graph, with a deterministic fallback."""
    countries: set[str] = set()
    try:
        from src.database.neo4j_graph import get_driver

        driver = get_driver()
        if driver:
            with driver.session() as session:
                result = session.run(
                    "MATCH (p:ExportPort) RETURN DISTINCT p.country AS c"
                )
                countries = {
                    canonical_country_name(row["c"])
                    for row in result
                    if row["c"]
                }
    except Exception as exc:
        logger.warning("Producer graph unavailable; using registry fallback: %s", exc)

    if not countries:
        countries = {
            canonical_country_name(country)
            for country in PRODUCER_NATIONS
        }
    return {country for country in countries if country}


def _producer_transit_map() -> dict[str, set[str]]:
    result: dict[str, set[str]] = {}
    for country, chokepoints in PRODUCER_TO_CHOKEPOINTS.items():
        canonical = canonical_country_name(country)
        result.setdefault(canonical, set()).update(chokepoints)
    return result


def _transit_density(now: datetime) -> tuple[float, str, dict[str, Any]]:
    """Drop in tanker transits against each chokepoint's 2025 average.

    Returns (delta_d, status, per-chokepoint detail). Status is "available"
    with at least three current chokepoints, "partial" with one or two, and
    "unavailable" with none; only "available" contributes to the SDI.
    """
    by_name: dict[str, list[dict[str, Any]]] = {}
    for row in fetch_chokepoint_transits():
        by_name.setdefault(str(row["chokepoint"]), []).append(row)

    detail: dict[str, Any] = {}
    for name, rows in by_name.items():
        baseline = CHOKEPOINT_TANKER_BASELINE.get(name)
        rows = sorted(rows, key=lambda r: r["day"], reverse=True)[:_TRANSIT_WINDOW_DAYS]
        if (
            not baseline
            or len(rows) < _TRANSIT_MIN_DAYS
            or (now.date() - rows[0]["day"]).days > _TRANSIT_MAX_AGE_DAYS
        ):
            continue
        current = sum(r["tankers"] for r in rows) / len(rows)
        detail[name] = {
            "tankers_per_day": round(current, 1),
            "baseline_per_day": baseline,
            "delta": round(normalise_vessel_density_delta(current, baseline), 3),
            "latest_day": rows[0]["day"].isoformat(),
        }

    if not detail:
        return 0.0, "unavailable", {}
    if len(detail) < _TRANSIT_MIN_CHOKEPOINTS:
        return 0.0, "partial", detail
    # Flow-weighted so a drop at Hormuz outweighs one at a minor passage.
    delta_d = flow_weighted_risk(
        [_CHOKEPOINT_FLOWS.get(name, 1.0) for name in detail],
        [d["delta"] for d in detail.values()],
    )
    return delta_d, "available", detail


def _active_chokepoint_risks(
    events: list[dict[str, Any]],
    now: datetime,
) -> tuple[dict[str, float], dict[str, str]]:
    """Return the strongest active risk and provenance for each chokepoint."""
    chokepoint_risk: dict[str, float] = {}
    inference_source: dict[str, str] = {}
    for event in events:
        affected = set(event.get("affected_chokepoints") or [])
        direct_field = event.get("directly_affected_chokepoints")
        if direct_field is None:
            # Legacy rows (SQL NULL) predate the direct/indirect split: their
            # chokepoint attributions were written at full severity, so
            # discounting them retroactively would understate known incidents.
            # An explicit empty list means the scorer judged every mention
            # indirect and keeps the discount.
            direct = affected
        else:
            direct = set(direct_field)
        indirect = affected - direct
        
        # Apply full risk to directly affected chokepoints
        direct_risk = _event_risk(event, now)
        for chokepoint in direct:
            if direct_risk > chokepoint_risk.get(chokepoint, MODELER_BASELINE_RISK):
                chokepoint_risk[chokepoint] = direct_risk
                
        # Apply discounted risk to indirectly affected (regional mention) chokepoints
        indirect_risk = _event_risk(event, now, CHOKEPOINT_INDIRECT_MENTION_DISCOUNT)
        for chokepoint in indirect:
            if indirect_risk > chokepoint_risk.get(chokepoint, MODELER_BASELINE_RISK):
                chokepoint_risk[chokepoint] = indirect_risk

    transit_map = _producer_transit_map()
    for event in events:
        if event.get("affected_chokepoints"):
            continue
        for country in event.get("affected_producer_countries") or []:
            canonical = canonical_country_name(country)
            inferred_risk = _event_risk(
                event,
                now,
                PRODUCER_CHOKEPOINT_INFER_DISCOUNT,
            )
            for chokepoint in transit_map.get(canonical, set()):
                if inferred_risk > chokepoint_risk.get(
                    chokepoint,
                    MODELER_BASELINE_RISK,
                ):
                    chokepoint_risk[chokepoint] = inferred_risk
                    inference_source[chokepoint] = f"inferred from {canonical}"
    return chokepoint_risk, inference_source


# ---------------------------------------------------------------------------
# Current SDI Snapshot
# ---------------------------------------------------------------------------

def compute_current_sdi() -> dict[str, Any]:
    """
    Compute the current global Supply Disruption Index from local cache data.

    No network calls are allowed here. Missing feeds contribute zero and are
    surfaced through status fields instead of being interpreted as disruption.
    """
    now = datetime.now(timezone.utc)

    # Decay each event's severity from the article timestamp. Confidence is
    # not folded into the risk itself; it only widens the confidence band.
    # Max aggregation models the worst active incident without letting repeated
    # headlines inflate the result.
    events = fetch_risk_events(limit=50)
    ranked_events = [(_event_risk(event, now), event) for event in events]
    p_risk, max_event = max(
        ranked_events,
        key=lambda item: item[0],
        default=(MODELER_BASELINE_RISK, None),
    )
    confidence_for_band = (
        (
            0.5
            if max_event.get("confidence") is None
            else float(max_event["confidence"])
        )
        if max_event
        else 0.3
    )
    event_source_at = _event_timestamp(max_event) if max_event else None
    top_region = max_event.get("region", "-") if max_event else "-"
    top_chokepoints = (
        (max_event.get("affected_chokepoints", []) or []) if max_event else []
    )

    delta_d, ais_status, transit_detail = _transit_density(now)
    vessel_source_at = max(
        (_as_utc_datetime(d["latest_day"]) for d in transit_detail.values()), default=None
    )

    # Market statistics are cache-backed. A missing feed contributes zero and
    # is exposed as unavailable rather than silently receiving a neutral score.
    brent = get_brent_rolling_stats()
    freight = get_freight_rolling_stats()
    brent_present = brent.get("status") == "available"
    freight_present = freight.get("status") == "available"
    brent_available = _market_feed_is_fresh(brent, now)
    freight_available = _market_feed_is_fresh(freight, now)
    delta_p = (
        normalise_price_delta(
            current_price=brent["current_price"],
            rolling_mean=brent["rolling_mean"],
            rolling_std=brent["rolling_std"],
        )
        if brent_available
        else 0.0
    )
    delta_f = get_current_freight_index(now=now, stats=freight) if freight_available else 0.0
    if brent_available and freight_available:
        market_status = "available"
    elif brent_available or freight_available:
        market_status = "partial"
    elif brent_present or freight_present:
        market_status = "stale"
    else:
        market_status = "unavailable"

    market_dates = [
        str(value)
        for value in (brent.get("latest_date"), freight.get("latest_date"))
        if value
    ]
    market_source_date = min(market_dates) if market_dates else None

    sdi = supply_disruption_index(
        p_risk=p_risk,
        delta_d_vessel=delta_d,
        delta_p_price=delta_p,
        delta_p_freight=delta_f,
    )

    # Apply uncertainty only to the geopolitical component's actual weight.
    sdi_component = p_risk * _W1 * 100.0
    margin = sdi_component * (1.0 - confidence_for_band)
    confidence_low = max(0.0, sdi - margin)
    confidence_high = min(100.0, sdi + margin)

    chokepoint_risks, _ = _active_chokepoint_risks(events, now)
    risk_weighted_affected_flow = sum(
        _CHOKEPOINT_FLOWS[chokepoint] * risk
        for chokepoint, risk in chokepoint_risks.items()
        if chokepoint in _CHOKEPOINT_FLOWS and risk > ELEVATED_RISK_THRESHOLD
    )
    price_impact = estimate_price_impact(
        disruption_probability=1.0,
        chokepoint_flow_mb_per_day=risk_weighted_affected_flow,
    ) if risk_weighted_affected_flow else 0.0

    return {
        "sdi_score": sdi,
        "sdi_band": sdi_band(sdi),
        "confidence_low": round(confidence_low, 1),
        "confidence_high": round(confidence_high, 1),
        "p_risk": round(p_risk, 3),
        "delta_d": round(delta_d, 3),
        "delta_p": round(delta_p, 3),
        "delta_f": round(delta_f, 3),
        "current_brent": brent.get("current_price", 0.0),
        "current_freight": freight.get("current_price", 0.0),
        "price_impact_usd": price_impact,
        "top_region": top_region,
        "top_chokepoints": top_chokepoints,
        # Tankers per day through all monitored chokepoints (7-day average).
        "vessel_count": round(sum(d["tankers_per_day"] for d in transit_detail.values())),
        "vessel_density_detail": transit_detail,
        "active_alerts": sum(risk > ELEVATED_RISK_THRESHOLD for risk, _ in ranked_events),
        "gemini_configured": bool(os.getenv("GEMINI_API_KEY") or os.getenv("GEMINI_API_KEYS")),
        "ais_status": ais_status,
        "market_status": market_status,
        "event_source_at": _iso(event_source_at),
        "vessel_source_at": _iso(vessel_source_at),
        "market_source_date": market_source_date,
        "computed_at": now.isoformat(),
        "updated_at": _iso(event_source_at) or now.isoformat(),
        "w1": _W1,
        "w2": _W2,
        "w3": _W3,
        "w4": _W4,
        "confidence": confidence_for_band,
    }


# ---------------------------------------------------------------------------
# Per-Chokepoint Risk Summary
# ---------------------------------------------------------------------------
def compute_chokepoint_risk_matrix() -> list[dict[str, Any]]:
    """
    Build a per-chokepoint risk matrix for the Reroute Matrix tab.

    Returns:
        List of dicts: name, flow_mb_day, risk_score, sdi_contribution,
        vessels_current, vessels_baseline, price_impact_usd.
    """
    events = fetch_risk_events(limit=20)
    now = datetime.now(timezone.utc)
    _, transit_status, transits = _transit_density(now)

    chokepoint_risk, chokepoint_inference_source = _active_chokepoint_risks(
        events,
        now,
    )

    matrix = []
    for cp_name, flow_mb in _CHOKEPOINT_FLOWS.items():
        risk = chokepoint_risk.get(cp_name, MODELER_BASELINE_RISK)
        transit = transits.get(cp_name)
        signal_used = transit is not None and transit_status == "available"
        delta_d = transit["delta"] if signal_used else 0.0
        sdi_contrib = supply_disruption_index(
            p_risk=risk,
            delta_d_vessel=delta_d,
            delta_p_price=0.0,
            delta_p_freight=0.0,
        )
        matrix.append({
            "name":             cp_name,
            "flow_mb_day":      flow_mb,
            "risk_score":       round(risk, 3),
            "inference_source": chokepoint_inference_source.get(cp_name),
            "sdi_contribution": sdi_contrib,
            # Tankers per day, or None when PortWatch has no current data.
            "vessels_current":  transit["tankers_per_day"] if transit else None,
            "vessels_baseline": transit["baseline_per_day"] if transit else None,
            "transit_signal_used": signal_used,
            "price_impact_usd": estimate_price_impact(risk, flow_mb),
        })

    return sorted(matrix, key=lambda x: (x["risk_score"], x["flow_mb_day"]), reverse=True)


# ---------------------------------------------------------------------------
# Score Attribution (drill-down)
# ---------------------------------------------------------------------------

def _event_stub(event: dict[str, Any], now: datetime) -> dict[str, Any]:
    """Compact event record for a drill-down list."""
    ts = _event_timestamp(event)
    return {
        "id": event.get("id"),
        "region": event.get("region"),
        "disruption_type": event.get("disruption_type"),
        "severity": round(float(event.get("severity") or 0.0), 3),
        "confidence": event.get("confidence"),
        "summary": event.get("summary"),
        "source_urls": event.get("source_urls") or [],
        "source_fetched_at": _iso(ts),
        "age_hours": round((now - ts).total_seconds() / 3600.0, 1) if ts else None,
    }


def explain_chokepoint_risk(name: str) -> dict[str, Any] | None:
    """Break down how a chokepoint's risk score was produced.

    Risk is a max, not a sum, so exactly one event sets the score. This returns
    that event plus every other contender and the multiplier each received, so
    the number can be audited rather than trusted.
    """
    canonical = canonical_chokepoint_name(name)
    if canonical not in _CHOKEPOINT_FLOWS:
        return None

    now = datetime.now(timezone.utc)
    events = fetch_risk_events(limit=50)
    transit_map = _producer_transit_map()

    contributors: list[dict[str, Any]] = []
    for event in events:
        direct_field = event.get("directly_affected_chokepoints")
        affected = set(event.get("affected_chokepoints") or [])
        direct = affected if direct_field is None else set(direct_field)

        contribution: float | None = None
        basis = ""
        multiplier = 1.0

        if canonical in direct:
            contribution = _event_risk(event, now)
            basis = "directly named as affected"
        elif canonical in affected:
            multiplier = CHOKEPOINT_INDIRECT_MENTION_DISCOUNT
            contribution = _event_risk(event, now, multiplier)
            basis = "mentioned regionally, not directly targeted"
        elif not affected:
            for raw_country in event.get("affected_producer_countries") or []:
                country = canonical_country_name(raw_country)
                if canonical in transit_map.get(country, set()):
                    multiplier = PRODUCER_CHOKEPOINT_INFER_DISCOUNT
                    contribution = _event_risk(event, now, multiplier)
                    basis = f"inferred from {country} export routing"
                    break

        if contribution is None:
            continue
        contributors.append({
            **_event_stub(event, now),
            "contribution": round(contribution, 3),
            "multiplier": multiplier,
            "basis": basis,
        })

    contributors.sort(key=lambda c: c["contribution"], reverse=True)
    risk = contributors[0]["contribution"] if contributors else MODELER_BASELINE_RISK
    flow = _CHOKEPOINT_FLOWS[canonical]

    return {
        "name": canonical,
        "risk_score": round(risk, 3),
        "flow_mb_day": flow,
        "price_impact_usd": estimate_price_impact(risk, flow),
        "is_baseline": not contributors,
        "baseline_risk": MODELER_BASELINE_RISK,
        "elevated_threshold": ELEVATED_RISK_THRESHOLD,
        "driver": contributors[0] if contributors else None,
        "contributors": contributors[:8],
        "dependent_producers": sorted(
            country for country, cps in transit_map.items() if canonical in cps
        ),
        "explanation": (
            f"Score is the highest single active event contribution. "
            f"Aggregation is max, not sum, so repeated coverage of one incident "
            f"cannot inflate it."
            if contributors
            else "No active event references this chokepoint; it sits at the baseline floor."
        ),
    }


def explain_producer_risk(name: str) -> dict[str, Any] | None:
    """Break down how a producer country's risk score was produced."""
    canonical = canonical_country_name(name)
    known = _known_producer_countries()
    if canonical not in known:
        return None

    now = datetime.now(timezone.utc)
    events = fetch_risk_events(limit=50)
    transit_map = _producer_transit_map()
    own_chokepoints = sorted(transit_map.get(canonical, set()))

    contributors: list[dict[str, Any]] = []
    for event in events:
        chokepoints = set(event.get("affected_chokepoints") or [])
        explicit_direct = event.get("directly_affected_producer_countries") or []
        if not explicit_direct and not chokepoints:
            explicit_direct = event.get("affected_producer_countries") or []
        if not explicit_direct and not chokepoints:
            explicit_direct = _producers_named_in_region(
                str(event.get("region") or ""), known
            )
        named = {canonical_country_name(c) for c in explicit_direct}

        if canonical in named:
            contributors.append({
                **_event_stub(event, now),
                "contribution": round(_event_risk(event, now), 3),
                "multiplier": 1.0,
                "exposure_type": "direct",
                "basis": "country named as directly impacted",
            })
            continue

        exposed = set(own_chokepoints).intersection(chokepoints)
        if exposed:
            contributors.append({
                **_event_stub(event, now),
                "contribution": round(
                    _event_risk(event, now, PRODUCER_CHOKEPOINT_INFER_DISCOUNT), 3
                ),
                "multiplier": PRODUCER_CHOKEPOINT_INFER_DISCOUNT,
                "exposure_type": "transit",
                "basis": "export routes cross " + ", ".join(sorted(exposed)),
            })

    contributors.sort(key=lambda c: c["contribution"], reverse=True)
    top = contributors[0] if contributors else None

    return {
        "name": canonical,
        "risk_score": round(top["contribution"], 3) if top else MODELER_BASELINE_RISK,
        "exposure_type": top["exposure_type"] if top else "baseline",
        "is_baseline": not contributors,
        "baseline_risk": MODELER_BASELINE_RISK,
        "transit_chokepoints": own_chokepoints,
        "transit_discount": PRODUCER_CHOKEPOINT_INFER_DISCOUNT,
        "driver": top,
        "contributors": contributors[:8],
        "explanation": (
            "Direct impairment scores at full severity; exposure that is only "
            f"via a transiting chokepoint is discounted to "
            f"{PRODUCER_CHOKEPOINT_INFER_DISCOUNT:.0%}. The score is the highest "
            "single contribution, not a sum."
            if contributors
            else "No active event names this producer or its transit routes."
        ),
    }


# ---------------------------------------------------------------------------
# Per-Producer Risk Summary
# ---------------------------------------------------------------------------

def _producers_named_in_region(region: str, known: set[str]) -> list[str]:
    """Producer countries named in a free-text region label.

    Matches on word boundaries so "Russia, Central Asia" resolves to Russia
    while a substring collision (e.g. "Oman" inside "Romania") does not.
    """
    if not region:
        return []
    found = []
    for country in known:
        if not country:
            continue
        if re.search(rf"\b{re.escape(country)}\b", region, flags=re.IGNORECASE):
            found.append(country)
    return found


def compute_producer_country_risk_matrix() -> list[dict[str, Any]]:
    """
    Build producer risk from direct impairment and discounted transit exposure.

    Countries are canonicalised against the Neo4j export-port population. A
    chokepoint incident raises only producers whose export routes use that
    chokepoint, at a documented discount. Country names merely mentioned as
    actors do not receive the incident's full severity.
    """
    events = fetch_risk_events(limit=50)
    now = datetime.now(timezone.utc)
    known_countries = _known_producer_countries()
    transit_map = _producer_transit_map()

    state: dict[str, dict[str, Any]] = {
        country: {
            "risk_score": MODELER_BASELINE_RISK,
            "exposure_type": "baseline",
            "risk_driver": None,
            "source_event_id": None,
        }
        for country in known_countries
    }

    def apply_candidate(
        country: str,
        candidate: float,
        exposure_type: str,
        driver: str,
        event_id: Any,
    ) -> None:
        if country not in state:
            return
        if candidate > float(state[country]["risk_score"]):
            state[country] = {
                "risk_score": candidate,
                "exposure_type": exposure_type,
                "risk_driver": driver,
                "source_event_id": event_id,
            }

    for event in events:
        chokepoints = set(event.get("affected_chokepoints") or [])
        explicit_direct = (
            event.get("directly_affected_producer_countries") or []
        )

        # Older producer-only rows predate the explicit direct-impact field.
        # They are safe to interpret as direct only when no chokepoint was
        # attached; mixed/chokepoint rows remain transit exposure.
        if not explicit_direct and not chokepoints:
            explicit_direct = event.get("affected_producer_countries") or []

        # Last resort: the scorer sometimes names the country only in `region`
        # ("Russia", "Russia, Central Asia") and leaves both producer arrays
        # empty. Those events previously scored nothing at all, leaving a
        # producer at baseline while its own disruption sat in the feed.
        if not explicit_direct and not chokepoints:
            explicit_direct = _producers_named_in_region(
                str(event.get("region") or ""),
                known_countries,
            )

        for raw_country in explicit_direct:
            country = canonical_country_name(raw_country)
            apply_candidate(
                country,
                _event_risk(event, now),
                "direct",
                str(event.get("summary") or event.get("disruption_type") or ""),
                event.get("id"),
            )

        if chokepoints:
            for country in known_countries:
                exposed = transit_map.get(country, set()).intersection(chokepoints)
                if not exposed:
                    continue
                apply_candidate(
                    country,
                    _event_risk(
                        event,
                        now,
                        PRODUCER_CHOKEPOINT_INFER_DISCOUNT,
                    ),
                    "transit",
                    ", ".join(sorted(exposed)),
                    event.get("id"),
                )

    matrix = [
        {
            "name": country,
            "risk_score": round(float(values["risk_score"]), 3),
            "exposure_type": values["exposure_type"],
            "risk_driver": values["risk_driver"],
            "source_event_id": values["source_event_id"],
        }
        for country, values in state.items()
    ]
    return sorted(
        matrix,
        key=lambda row: (-row["risk_score"], row["name"]),
    )


# ---------------------------------------------------------------------------
# Resilience Score for a Set of Alternatives
# ---------------------------------------------------------------------------
def score_alternatives(alternatives: list[dict[str, Any]]) -> dict[str, Any]:
    """
    Compute a resilience score and enriched metadata for a list of route alternatives.

    Args:
        alternatives: Output from neo4j find_alternative_routes() (legacy route list).

    Returns:
        Dict with resilience_score and annotated alternatives list.
    """
    if not alternatives:
        return {"resilience_score": 0.0, "alternatives": []}

    avg_detour = sum(a.get("detour_days", 0) for a in alternatives) / len(alternatives)
    avg_cost   = sum(a.get("cost_premium_pct", 0) for a in alternatives) / len(alternatives)

    resilience = compute_resilience_score(
        num_alternatives=len(alternatives),
        avg_detour_days=avg_detour,
        avg_cost_premium_pct=avg_cost,
    )

    # Rank alternatives by composite score.
    # If landed_cost_usd is present (full procurement matrix), incorporate it.
    for alt in alternatives:
        landed   = alt.get("landed_cost_usd", 0.0)
        has_cost = landed > 0

        cost_comp   = (1 - min(landed / (FIXER_BRENT_FALLBACK_USD * 1.5), 1)) * 0.15 if has_cost else 0.0
        route_comp  = (1 - alt.get("risk_score", 0.5)) * (0.40 if has_cost else 0.50)
        detour_comp = (1 - min(alt.get("detour_days", 10) / 30, 1)) * (0.25 if has_cost else 0.30)
        prem_comp   = (1 - min(alt.get("cost_premium_pct", 20) / 50, 1)) * 0.20

        alt["composite_score"] = round(route_comp + detour_comp + prem_comp + cost_comp, 3)

    ranked = sorted(alternatives, key=lambda x: x["composite_score"], reverse=True)

    return {"resilience_score": resilience, "alternatives": ranked}
