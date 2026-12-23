"""PortWatch errors, Gemini deadline, one-shot worker exit codes, CI workflow."""
from argparse import Namespace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest

import cron_worker
from src.agents import sentinel_agent as sentinel
from src.database import neo4j_graph, postgres_db
from src.ingestion import portwatch_trawler as pw


def _resp(body):
    return MagicMock(status_code=200, json=lambda: body)


def test_portwatch_rate_limit_in_a_200_body_is_retried(monkeypatch):
    waits = []
    monkeypatch.setattr(pw.time, "sleep", waits.append)
    ok = {"features": [{"attributes": {"portname": "Suez Canal", "date": "2026-12-20", "n_tanker": 17, "n_total": 52}}]}
    with patch.object(pw.httpx, "get", side_effect=[_resp({"error": {"code": 429}}), _resp(ok)]):
        assert pw.trawl_chokepoints() == 1
    assert waits == [pw._RATE_LIMIT_WAIT_S]
    assert postgres_db.fetch_chokepoint_transits(days=36500)[0]["chokepoint"]


def test_portwatch_error_is_not_read_as_no_data():
    with patch.object(pw.httpx, "get", return_value=_resp({"error": {"code": 400}})):
        with pytest.raises(RuntimeError):
            pw.trawl_chokepoints()


def test_portwatch_dates_accept_both_formats():
    assert pw._day("2026-12-20") == pw._day(1797724800000) == date(2026, 12, 20)


def test_transit_upsert_overwrites_revised_counts():
    row = {"chokepoint": "Test Strait", "day": date.today(), "tankers": 5, "total": 9}
    postgres_db.upsert_chokepoint_transits([row])
    postgres_db.upsert_chokepoint_transits([{**row, "tankers": 7}])
    assert [r["tankers"] for r in postgres_db.fetch_chokepoint_transits() if r["chokepoint"] == "Test Strait"] == [7]


def test_gemini_timeout_uses_the_fallback_model():
    client = MagicMock()
    client.models.generate_content.side_effect = [httpx.ReadTimeout("slow"), "ok"]
    assert sentinel.generate_with_fallback(client, "p", temperature=0.1) == "ok"
    assert client.models.generate_content.call_args.kwargs["model"] == sentinel.GEMINI_FALLBACK_MODEL


def test_gemini_client_has_a_deadline_and_no_hidden_retries():
    with patch.object(sentinel.genai, "Client") as ctor:
        sentinel.make_client("k")
    opts = ctor.call_args.kwargs["http_options"]
    assert opts.timeout == 40_000 and opts.retry_options.attempts == 1


def test_sentinel_runs_with_only_the_key_pool(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("GEMINI_API_KEYS", "a,b")
    with patch.object(sentinel, "fetch_unprocessed_news", return_value=[]) as fetch:
        sentinel.process_unprocessed_batch()
    fetch.assert_called_once()


@pytest.fixture
def one_shot(monkeypatch):
    monkeypatch.setattr(postgres_db, "init_schema", lambda: None)
    monkeypatch.setattr(neo4j_graph, "seed_graph", lambda: None)
    return lambda **kw: cron_worker._run_worker(
        Namespace(**{"backfill": False, "once": True, "extra_jobs": "", "if_stale": 0, **kw})
    )


def test_one_shot_exits_nonzero_when_a_step_fails(monkeypatch, one_shot):
    monkeypatch.setattr(cron_worker, "run_cycle", lambda: ["Market Trawler"])
    with pytest.raises(SystemExit) as exc:
        one_shot()
    assert exc.value.code == 1


@pytest.mark.parametrize("age_minutes,runs", [(30, 0), (400, 1)])
def test_backup_run_skips_when_data_is_fresh(monkeypatch, one_shot, age_minutes, runs):
    calls = []
    monkeypatch.setattr(cron_worker, "run_cycle", lambda: calls.append(1) or [])
    stamp = datetime.now(timezone.utc) - timedelta(minutes=age_minutes)
    monkeypatch.setattr(postgres_db, "fetch_sdi_snapshots", lambda limit: [{"computed_at": stamp}])
    one_shot(if_stale=180)
    assert len(calls) == runs


def test_ingest_workflow_uses_no_repo_directory_before_checkout():
    """Every run failed for a month: the first step ran in backend/ before checkout."""
    path = Path(__file__).resolve().parents[2] / ".github/workflows/ingest.yml"
    text = path.read_text(encoding="utf-8")
    before_checkout = text[: text.index("actions/checkout")]
    assert "working-directory:" not in before_checkout


def test_nan_closing_price_is_neither_stored_nor_read():
    """A NaN close stored on 22 Dec 2026 took down /api/metrics/live."""
    today = date.today()
    row = {"price_open": 1.0, "price_high": 1.0, "price_low": 1.0, "volume": 0, "trade_date": today}
    postgres_db.upsert_price([
        {**row, "ticker": "T-OK", "price_close": 10.0},
        {**row, "ticker": "T-NAN", "price_close": float("nan")},
    ])
    # A row that got in before the guard existed.
    with postgres_db.get_conn() as conn:
        conn.execute(postgres_db.text(
            "INSERT INTO market_prices (ticker, price_close, trade_date) VALUES ('T-OLD', 'NaN', CURRENT_DATE)"
        ))
    rows = postgres_db.fetch_latest_prices(tickers=["T-OK", "T-NAN", "T-OLD"])
    assert [r["ticker"] for r in rows] == ["T-OK"]
