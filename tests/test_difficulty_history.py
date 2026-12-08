"""Tests for Best Difficulty milestone tracking, persistence, and API endpoints."""

from fastapi.testclient import TestClient

from app.difficulty_history import DifficultyHistoryManager
from app.models import MinerConfig, MinerTelemetry
from app.server import app

client = TestClient(app)


def test_difficulty_history_manager_records_and_persists(tmp_path):
    """Verify All-Time and Session milestones are recorded, deduplicated, and persisted."""
    hist_file = tmp_path / "difficulty_history.json"
    mgr = DifficultyHistoryManager(history_path=str(hist_file))

    # Initial observation for Miner A
    kind = mgr.record_telemetry("192.168.1.10", "Gamma-10", 1_500_000_000, 500_000_000)
    assert kind is None  # initial seed, not an increase over previous all-time
    assert hist_file.exists()

    # Duplicate poll with same values should not add entries
    mgr.record_telemetry("192.168.1.10", "Gamma-10", 1_500_000_000, 500_000_000)
    summary = mgr.get_summary([], [])
    assert summary["total_count"] == 2  # 1 all_time + 1 session

    # Session increase without beating all-time
    kind2 = mgr.record_telemetry("192.168.1.10", "Gamma-10", 1_500_000_000, 800_000_000)
    assert kind2 == "session"

    # New All-Time record for Miner A
    kind3 = mgr.record_telemetry("192.168.1.10", "Gamma-10", 2_500_000_000, 2_500_000_000)
    assert kind3 == "all_time"

    # Miner B with higher difficulty
    mgr.record_telemetry("192.168.1.11", "Supra-11", 5_000_000_000, 1_000_000_000)

    # Reload from disk into a fresh manager
    reloaded = DifficultyHistoryManager(history_path=str(hist_file))
    configs = [
        MinerConfig(ip="192.168.1.10", nickname="Gamma-10"),
        MinerConfig(ip="192.168.1.11", nickname="Supra-11"),
    ]
    telemetry = [
        MinerTelemetry(ip="192.168.1.10", connected=True, best_diff=2_500_000_000, best_session_diff=2_500_000_000),
        MinerTelemetry(ip="192.168.1.11", connected=True, best_diff=5_000_000_000, best_session_diff=1_000_000_000),
    ]

    global_summary = reloaded.get_summary(telemetry, configs)
    assert global_summary["global_best"]["ip"] == "192.168.1.11"
    assert global_summary["global_best"]["best_diff"] == 5_000_000_000
    assert len(global_summary["miner_bests"]) == 2
    assert global_summary["miner_bests"][0]["best_diff"] == 5_000_000_000

    miner_a_summary = reloaded.get_summary(telemetry, configs, ip="192.168.1.10")
    assert miner_a_summary["filter_ip"] == "192.168.1.10"
    assert all(e["ip"] == "192.168.1.10" for e in miner_a_summary["entries"])
    assert miner_a_summary["total_count"] == 4


def test_difficulty_history_api_endpoint():
    """Verify /api/difficulty/history returns expected JSON structure."""
    res = client.get("/api/difficulty/history")
    assert res.status_code == 200
    data = res.json()
    assert "global_best" in data
    assert "miner_bests" in data
    assert "entries" in data
    assert "total_count" in data

    res_filtered = client.get("/api/difficulty/history?ip=192.168.1.10")
    assert res_filtered.status_code == 200
    filtered = res_filtered.json()
    assert filtered["filter_ip"] == "192.168.1.10"


def test_dashboard_contains_difficulty_tile_and_dialog():
    """Verify the dashboard HTML includes the Best Difficulty tile and history dialog."""
    res = client.get("/")
    assert res.status_code == 200
    html = res.text
    assert 'id="card-best-difficulty"' in html
    assert 'id="kpi-best-difficulty"' in html
    assert 'id="modal-difficulty-history"' in html
