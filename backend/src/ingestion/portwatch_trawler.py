"""
src/ingestion/portwatch_trawler.py
──────────────────────────────────
IMF PortWatch (free, no key; data lags about 3 days):
  * daily tanker transits per chokepoint -> the SDI vessel term
  * daily tanker port calls -> port congestion for the Fixer
"""

import logging
import time
from datetime import date, timedelta
from typing import Any

import httpx

from src.database.neo4j_graph import update_port_congestion
from src.database.postgres_db import upsert_chokepoint_transits

logger = logging.getLogger(__name__)

_BASE = "https://services9.arcgis.com/weJ1QsnbMYJlCHdG/arcgis/rest/services"
_RATE_LIMIT_WAIT_S = 65  # the quota is per minute and shared by all PortWatch users

# PortWatch chokepoint name -> our canonical name
CHOKEPOINT_MAPPING = {
    "Strait of Hormuz": "Strait of Hormuz",
    "Malacca Strait": "Strait of Malacca",
    "Suez Canal": "Suez Canal",
    "Bab el-Mandeb Strait": "Bab-el-Mandeb",
    "Cape of Good Hope": "Cape of Good Hope",
    "Bosporus Strait": "Turkish Straits",
    "Gibraltar Strait": "Strait of Gibraltar",
    "Panama Canal": "Panama Canal",
}

# Map Neo4j ExportPort names to IMF PortWatch port names.
# Unmapped ports will be skipped with a warning and default to 0.5 in Fixer logic.
PORT_MAPPING = {
    "Ras Tanura": "Ras Tanura",
    "Mina Al Ahmadi": "Mina Al Ahmadi",
    "Kharg Island": "Kharg Island",
    "Basra Oil Terminal": "Basrah Oil Terminal",
    "Ruwais Export Terminal": "Al Ruwais",
    "Bonny Export Terminal": "Bonny",
    "Escravos Terminal": "Escravos (Oil Terminal)",
    "Galveston/Houston": "Houston",
    "Sullom Voe": "Sullom Voe",
    "Primorsk": "Primorsk",
    "Novorossiysk": "Novorossiysk",
    "Skikda": "Skikda (Port Methanier)",
}

def calculate_congestion_score(history: list[dict]) -> float:
    """
    Calculate congestion proxy using a 7-day vs 30-day trailing average.
    Assumption: A sustained drop in tanker port-calls relative to the 
    30-day baseline acts as a congestion proxy, on the assumption that 
    reduced completed calls reflects vessels backed up rather than reduced demand.
    
    Returns a score 0.0 to 1.0 (higher = worse congestion).
    """
    # House Style Note: Missing or insufficient data defaults to a neutral 
    # midpoint (0.5) to avoid artificially favoring unmonitored ports.
    if not history or len(history) < 14:
        return 0.5  # Neutral default

    if len(history) < 30:
        logger.warning("Short baseline for congestion: only %d days available (ideal is 30).", len(history))
        
    recent_7 = [h["portcalls_tanker"] for h in history[:7] if h.get("portcalls_tanker") is not None]
    baseline_30 = [h["portcalls_tanker"] for h in history[:30] if h.get("portcalls_tanker") is not None]
    
    if not recent_7 or not baseline_30:
        return 0.5
        
    avg_7 = sum(recent_7) / len(recent_7)
    avg_30 = sum(baseline_30) / len(baseline_30)
    
    # Low-Volume Noise Filter:
    # Based on a baseline pull of all 12 ports, 0.5 (1 ship every 2 days) cleanly 
    # separates genuinely active ports (Ras Tanura: 0.77, Primorsk: 1.43) from 
    # genuinely quiet ports (Sullom Voe: 0.07, Escravos: 0.13). For the latter,
    # a drop to zero is just statistical noise, not a reliable congestion signal.
    # House Style: Emit neutral 0.5 rather than penalising them.
    if avg_30 < 0.5:
        return 0.5
        
    ratio = avg_7 / avg_30
    
    # We define congestion_score: 1.0 - min(ratio, 1.0)
    # If ratio >= 1.0 (healthy or clearing), congestion = 0.0
    congestion = max(0.0, 1.0 - ratio)
    
    return round(congestion, 3)

def _query(service: str, names: list[str], fields: str, days: int) -> list[dict[str, Any]]:
    """One request for all names, newest first.

    ArcGIS reports errors, including rate limits, as HTTP 200 with an `error`
    body, so a throttled query must not be mistaken for "no data".
    """
    quoted = ",".join("'" + n.replace("'", "''") + "'" for n in names)
    params = {
        "where": f"portname IN ({quoted}) AND date >= DATE '{date.today() - timedelta(days=days)}'",
        "outFields": f"date,portname,{fields}",
        "orderByFields": "date DESC",
        "f": "json",
    }
    for attempt in range(3):
        resp = httpx.get(f"{_BASE}/{service}/FeatureServer/0/query", params=params, timeout=30)
        body = resp.json() if resp.status_code == 200 else {"error": {"code": resp.status_code}}
        if "error" not in body:
            return [f["attributes"] for f in body.get("features", [])]
        code = body["error"].get("code")
        if code != 429 or attempt == 2:
            raise RuntimeError(f"PortWatch {service} error {code}")
        logger.warning("PortWatch rate limit; retrying in %ds.", _RATE_LIMIT_WAIT_S)
        time.sleep(_RATE_LIMIT_WAIT_S)
    return []


def _day(value: Any) -> date:
    """PortWatch dates arrive as ISO strings or epoch milliseconds."""
    if isinstance(value, (int, float)):
        return date(1970, 1, 1) + timedelta(milliseconds=value)
    return date.fromisoformat(str(value)[:10])


def trawl_chokepoints(days: int = 21) -> int:
    """Store recent daily tanker transits for every chokepoint."""
    rows = [
        {
            "chokepoint": CHOKEPOINT_MAPPING[r["portname"]],
            "day": _day(r["date"]),
            "tankers": int(r["n_tanker"]),
            "total": int(r.get("n_total") or 0),
        }
        for r in _query("Daily_Chokepoints_Data", list(CHOKEPOINT_MAPPING), "n_tanker,n_total", days)
        if r.get("n_tanker") is not None
    ]
    if not rows:
        raise RuntimeError("PortWatch returned no chokepoint rows")
    return upsert_chokepoint_transits(rows)


def trawl_ports() -> int:
    """Refresh port congestion scores in the knowledge graph."""
    history: dict[str, list[dict]] = {}
    for r in _query("Daily_Ports_Data", list(PORT_MAPPING.values()), "portcalls_tanker", 40):
        history.setdefault(r["portname"], []).append(r)
    for graph_name, imf_name in PORT_MAPPING.items():
        rows = history.get(imf_name)
        if not rows:
            logger.warning("No PortWatch data for port '%s'.", imf_name)
            continue
        update_port_congestion(graph_name, calculate_congestion_score(rows[:30]))
    return len(history)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    trawl_chokepoints()
    trawl_ports()
