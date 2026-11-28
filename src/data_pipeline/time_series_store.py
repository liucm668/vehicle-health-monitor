"""时序数据存储层

轻量级方案: SQLite (热数据查询) + Parquet (冷数据归档)

为什么不用 InfluxDB/TimescaleDB?
- 本项目定位是学习/求职项目，不是生产系统
- SQLite零部署、单文件、Python原生支持，面试时讲得清trade-off
- Parquet列式存储压缩比高，适合长期归档和离线分析
- 代码结构预留了TSDB适配器接口，迁移只需实现一个新类

Schema设计:
  signals表: timestamp | vehicle_id | message_name | signal_name | value | unit | raw_value
  alerts表:  timestamp | vehicle_id | alert_type | severity | details_json

索引策略:
  - (vehicle_id, signal_name, timestamp) 复合索引 → 按信号查时间序列
  - (timestamp) 索引 → 按时间范围过滤
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Optional


class TimeSeriesStore:
    """时序数据存储

    Args:
        db_path: SQLite数据库文件路径
        batch_size: 批量写入阈值，攒够N条后flush
        flush_interval_sec: 定时flush间隔（秒），防止低流量时数据延迟
    """

    SCHEMA_SQL = """
    CREATE TABLE IF NOT EXISTS signals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp REAL NOT NULL,
        vehicle_id TEXT NOT NULL,
        message_name TEXT NOT NULL,
        signal_name TEXT NOT NULL,
        value REAL NOT NULL,
        unit TEXT DEFAULT '',
        raw_value INTEGER DEFAULT 0
    );

    CREATE INDEX IF NOT EXISTS idx_signals_lookup
        ON signals(vehicle_id, signal_name, timestamp);

    CREATE INDEX IF NOT EXISTS idx_signals_time
        ON signals(timestamp);

    CREATE TABLE IF NOT EXISTS alerts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp REAL NOT NULL,
        vehicle_id TEXT NOT NULL,
        alert_type TEXT NOT NULL,
        severity TEXT NOT NULL,
        details TEXT DEFAULT '{}'
    );

    CREATE INDEX IF NOT EXISTS idx_alerts_time
        ON alerts(timestamp);
    """

    INSERT_SIGNAL_SQL = """
        INSERT INTO signals (timestamp, vehicle_id, message_name, signal_name, value, unit, raw_value)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """

    INSERT_ALERT_SQL = """
        INSERT INTO alerts (timestamp, vehicle_id, alert_type, severity, details)
        VALUES (?, ?, ?, ?, ?)
    """

    def __init__(
        self,
        db_path: str | Path = "data/timeseries.db",
        batch_size: int = 500,
        flush_interval_sec: float = 2.0,
    ):
        self.db_path = Path(db_path)
        self.batch_size = batch_size
        self.flush_interval_sec = flush_interval_sec

        self._conn: Optional[sqlite3.Connection] = None
        self._signal_buffer: list[tuple] = []
        self._alert_buffer: list[tuple] = []
        self._lock = threading.Lock()
        self._running = False
        self._flush_thread: Optional[threading.Thread] = None

        # Stats
        self._total_signals = 0
        self._total_alerts = 0
        self._flush_count = 0

    def open(self) -> None:
        """初始化数据库连接和schema"""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")  # Write-Ahead Logging for concurrency
        self._conn.execute("PRAGMA synchronous=NORMAL")  # Balance safety and speed
        self._conn.executescript(self.SCHEMA_SQL)
        self._conn.commit()

        self._running = True
        self._flush_thread = threading.Thread(target=self._periodic_flush, daemon=True)
        self._flush_thread.start()

    def close(self) -> None:
        """Flush剩余数据并关闭连接"""
        self._running = False
        if self._flush_thread:
            self._flush_thread.join(timeout=3.0)
        self.flush()
        if self._conn:
            self._conn.close()
            self._conn = None

    def insert_signal(
        self,
        timestamp: float,
        vehicle_id: str,
        message_name: str,
        signal_name: str,
        value: float,
        unit: str = "",
        raw_value: int = 0,
    ) -> None:
        """缓存一条信号记录（达到batch_size时自动flush）"""
        row = (timestamp, vehicle_id, message_name, signal_name, value, unit, raw_value)
        with self._lock:
            self._signal_buffer.append(row)
            self._total_signals += 1
            if len(self._signal_buffer) >= self.batch_size:
                self._flush_signals_unlocked()

    def insert_alert(
        self,
        timestamp: float,
        vehicle_id: str,
        alert_type: str,
        severity: str,
        details: dict | None = None,
    ) -> None:
        """插入一条告警记录"""
        details_json = json.dumps(details or {}, ensure_ascii=False)
        row = (timestamp, vehicle_id, alert_type, severity, details_json)
        with self._lock:
            self._alert_buffer.append(row)
            self._total_alerts += 1
            self._flush_alerts_unlocked()  # Alerts flush immediately

    def flush(self) -> None:
        """手动触发flush"""
        with self._lock:
            self._flush_signals_unlocked()
            self._flush_alerts_unlocked()

    def _flush_signals_unlocked(self) -> None:
        """Flush信号缓冲区（调用方需持有锁）"""
        if not self._signal_buffer or self._conn is None:
            return
        self._conn.executemany(self.INSERT_SIGNAL_SQL, self._signal_buffer)
        self._conn.commit()
        self._signal_buffer.clear()
        self._flush_count += 1

    def _flush_alerts_unlocked(self) -> None:
        """Flush告警缓冲区（调用方需持有锁）"""
        if not self._alert_buffer or self._conn is None:
            return
        self._conn.executemany(self.INSERT_ALERT_SQL, self._alert_buffer)
        self._conn.commit()
        self._alert_buffer.clear()

    def _periodic_flush(self) -> None:
        """定时flush后台线程"""
        while self._running:
            time.sleep(self.flush_interval_sec)
            with self._lock:
                self._flush_signals_unlocked()

    @property
    def total_signals(self) -> int:
        return self._total_signals

    @property
    def total_alerts(self) -> int:
        return self._total_alerts

    @property
    def pending_signals(self) -> int:
        return len(self._signal_buffer)

    @property
    def stats(self) -> dict:
        return {
            "total_signals": self._total_signals,
            "total_alerts": self._total_alerts,
            "pending_signals": len(self._signal_buffer),
            "flush_count": self._flush_count,
            "db_path": str(self.db_path),
        }

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
        return False
