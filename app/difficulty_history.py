"""Persistent tracking and querying of Best Difficulty milestones across all Bitaxe miners."""

import json
import os
import time
import logging
import threading
from datetime import datetime
from typing import Any, Dict, List, Optional

from app.config import BASE_DIR
from app.models import MinerConfig, MinerTelemetry

logger = logging.getLogger("BitAxeTool.difficulty_history")

DIFFICULTY_HISTORY_PATH = os.path.join(BASE_DIR, "difficulty_history.json")
MAX_HISTORY_ENTRIES = 2000


class DifficultyHistoryManager:
    """Tracks and persists All-Time and Session Best Difficulty milestones per miner."""

    def __init__(self, history_path: str = DIFFICULTY_HISTORY_PATH):
        self.history_path = history_path
        self._lock = threading.Lock()
        self._entries: List[Dict[str, Any]] = []
        self._max_all_time_by_ip: Dict[str, int] = {}
        self._last_session_by_ip: Dict[str, int] = {}
        self.load()

    def load(self) -> None:
        """Load persisted difficulty history from disk."""
        with self._lock:
            self._entries = []
            self._max_all_time_by_ip = {}
            self._last_session_by_ip = {}
            if not os.path.exists(self.history_path):
                return
            try:
                with open(self.history_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                raw_entries = data.get("entries", []) if isinstance(data, dict) else []
                if isinstance(raw_entries, list):
                    for item in raw_entries:
                        if not isinstance(item, dict):
                            continue
                        ip = str(item.get("ip", "")).strip()
                        diff = int(item.get("difficulty", 0) or 0)
                        diff_type = str(item.get("diff_type", "all_time"))
                        if not ip or diff <= 0:
                            continue
                        self._entries.append({
                            "ip": ip,
                            "nickname": str(item.get("nickname") or ip),
                            "difficulty": diff,
                            "diff_type": diff_type if diff_type in ("all_time", "session") else "all_time",
                            "timestamp": float(item.get("timestamp", 0.0) or 0.0),
                            "achieved_at": str(item.get("achieved_at") or ""),
                        })
                        if diff_type == "all_time":
                            prev = self._max_all_time_by_ip.get(ip, 0)
                            if diff > prev:
                                self._max_all_time_by_ip[ip] = diff
            except Exception as e:
                logger.warning(f"Failed to load difficulty history from {self.history_path}: {e}")

    def save(self) -> bool:
        """Atomically persist difficulty history to disk."""
        try:
            parent = os.path.dirname(self.history_path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            temp_path = f"{self.history_path}.tmp"
            payload = {"entries": self._entries}
            with open(temp_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2, ensure_ascii=False)
            os.replace(temp_path, self.history_path)
            return True
        except Exception as e:
            logger.error(f"Failed to save difficulty history: {e}")
            return False

    def record_telemetry(
        self,
        ip: str,
        nickname: str,
        best_diff: Optional[int],
        best_session_diff: Optional[int],
    ) -> Optional[str]:
        """Record new All-Time or Session difficulty milestones.

        Returns 'all_time' or 'session' if a new milestone was recorded, else None.
        """
        if not ip:
            return None

        best_val = int(best_diff or 0)
        session_val = int(best_session_diff or 0)
        now = time.time()
        achieved_at = datetime.fromtimestamp(now).strftime("%Y-%m-%dT%H:%M:%S")
        recorded_kind: Optional[str] = None
        changed = False

        with self._lock:
            # 1. Track All-Time Best Difficulty increases
            if best_val > 0:
                prev_best = self._max_all_time_by_ip.get(ip, 0)
                if best_val > prev_best:
                    self._entries.append({
                        "ip": ip,
                        "nickname": nickname or ip,
                        "difficulty": best_val,
                        "diff_type": "all_time",
                        "timestamp": now,
                        "achieved_at": achieved_at,
                    })
                    self._max_all_time_by_ip[ip] = best_val
                    changed = True
                    if prev_best > 0:
                        recorded_kind = "all_time"

            # 2. Track Session/Boot Best Difficulty increases (avoid duplicating identical all-time entry)
            if session_val > 0:
                prev_session = self._last_session_by_ip.get(ip)
                if prev_session is None:
                    # First observation in this app run
                    self._last_session_by_ip[ip] = session_val
                    if session_val != best_val:
                        has_same_session = any(
                            e["ip"] == ip and e["diff_type"] == "session" and e["difficulty"] == session_val
                            for e in self._entries[-50:]
                        )
                        if not has_same_session:
                            self._entries.append({
                                "ip": ip,
                                "nickname": nickname or ip,
                                "difficulty": session_val,
                                "diff_type": "session",
                                "timestamp": now,
                                "achieved_at": achieved_at,
                            })
                            changed = True
                else:
                    # Reset tracker if miner rebooted (session diff dropped)
                    if session_val < prev_session:
                        prev_session = 0
                    if session_val > prev_session:
                        self._last_session_by_ip[ip] = session_val
                        if session_val != best_val or recorded_kind != "all_time":
                            if session_val != best_val:
                                self._entries.append({
                                    "ip": ip,
                                    "nickname": nickname or ip,
                                    "difficulty": session_val,
                                    "diff_type": "session",
                                    "timestamp": now,
                                    "achieved_at": achieved_at,
                                })
                                changed = True
                                if recorded_kind is None and prev_session > 0:
                                    recorded_kind = "session"

            if changed:
                if len(self._entries) > MAX_HISTORY_ENTRIES:
                    self._entries = self._entries[-MAX_HISTORY_ENTRIES:]
                self.save()

        return recorded_kind

    def get_summary(
        self,
        telemetry_list: List[MinerTelemetry],
        configs: List[MinerConfig],
        ip: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Return global best, per-miner bests, and chronological milestone history."""
        nickname_map: Dict[str, str] = {
            c.ip: (c.nickname or c.ip) for c in configs
        }
        telemetry_map: Dict[str, MinerTelemetry] = {
            t.ip: t for t in telemetry_list
        }

        with self._lock:
            entries_copy = [dict(e) for e in self._entries]

        # Enrich entries with current nickname if known
        for entry in entries_copy:
            if entry["ip"] in nickname_map:
                entry["nickname"] = nickname_map[entry["ip"]]

        # Build per-miner bests across known configs, live telemetry, and persisted history
        all_ips = set(nickname_map.keys()) | set(telemetry_map.keys()) | {e["ip"] for e in entries_copy}
        miner_bests: List[Dict[str, Any]] = []

        for miner_ip in all_ips:
            t = telemetry_map.get(miner_ip)
            live_best = int(t.best_diff or 0) if t else 0
            live_session = int(t.best_session_diff or 0) if t else 0

            miner_all_time_entries = [
                e for e in entries_copy if e["ip"] == miner_ip and e["diff_type"] == "all_time"
            ]
            latest_all_time = max(
                miner_all_time_entries,
                key=lambda e: (e["difficulty"], e["timestamp"]),
                default=None,
            )

            best_diff = max(live_best, latest_all_time["difficulty"] if latest_all_time else 0)
            achieved_at = latest_all_time["achieved_at"] if latest_all_time else ""
            ts = latest_all_time["timestamp"] if latest_all_time else 0.0

            miner_bests.append({
                "ip": miner_ip,
                "nickname": nickname_map.get(miner_ip) or (latest_all_time["nickname"] if latest_all_time else miner_ip),
                "best_diff": best_diff,
                "best_session_diff": live_session,
                "achieved_at": achieved_at,
                "timestamp": ts,
                "connected": bool(t.connected) if t else False,
            })

        miner_bests.sort(key=lambda m: m["best_diff"], reverse=True)

        global_best = miner_bests[0] if miner_bests and miner_bests[0]["best_diff"] > 0 else {
            "ip": None,
            "nickname": "--",
            "best_diff": 0,
            "best_session_diff": 0,
            "achieved_at": "",
            "timestamp": 0.0,
            "connected": False,
        }

        if ip:
            filtered_entries = [e for e in entries_copy if e["ip"] == ip]
        else:
            filtered_entries = entries_copy

        filtered_entries.sort(key=lambda e: (e["timestamp"], e["difficulty"]), reverse=True)

        return {
            "global_best": global_best,
            "miner_bests": miner_bests,
            "entries": filtered_entries,
            "total_count": len(filtered_entries),
            "filter_ip": ip,
        }


difficulty_history_mgr = DifficultyHistoryManager()
