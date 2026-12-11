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
             | alarm_id | status | clear_time  (v1.1 报警生命周期，老库自动迁移补列)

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

#: v1.1 报警生命周期扩展列；老库（建表时还没有这些列）在 open() 时由
#: ensure_alerts_schema() 逐个 ALTER TABLE 补上（SQLite 只支持 ADD COLUMN，够用）
_ALERTS_V2_COLUMNS = {
    "alarm_id": "TEXT",
    "status": "TEXT DEFAULT 'instant'",
    "clear_time": "REAL",
}


def ensure_alerts_schema(conn: sqlite3.Connection) -> None:
    """幂等迁移：给 alerts 表补齐 v2 生命周期列，可重复调用"""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(alerts)")}
    if not cols:
        return  # 表还不存在（全新库随后由 SCHEMA_SQL 建 v2 表），无需迁移
    for name, decl in _ALERTS_V2_COLUMNS.items():
        if name not in cols:
            conn.execute(f"ALTER TABLE alerts ADD COLUMN {name} {decl}")
    conn.commit()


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
        details TEXT DEFAULT '{}',
        alarm_id TEXT,
        status TEXT DEFAULT 'instant',
        clear_time REAL
    );

    CREATE INDEX IF NOT EXISTS idx_alerts_time
        ON alerts(timestamp);

    CREATE INDEX IF NOT EXISTS idx_alerts_status
        ON alerts(status);

    CREATE INDEX IF NOT EXISTS idx_alerts_alarm
        ON alerts(alarm_id);
    """

    INSERT_SIGNAL_SQL = """
    INSERT INTO signals (timestamp, vehicle_id, message_name, signal_name, value, unit, raw_value)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """

    INSERT_ALERT_SQL = """
        INSERT INTO alerts (timestamp, vehicle_id, alert_type, severity, details,
                            alarm_id, status, clear_time)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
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

        self._conn: sqlite3.Connection | None = None
        self._signal_buffer: list[tuple] = []
        self._alert_buffer: list[tuple] = []
        self._lock = threading.Lock()
        self._running = False
        self._flush_thread: threading.Thread | None = None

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
        # 老库的 alerts 表由 CREATE TABLE IF NOT EXISTS 跳过，不会自动带上新列
        ensure_alerts_schema(self._conn)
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
        alarm_id: str | None = None,
        status: str = "instant",
        clear_time: float | None = None,
    ) -> None:
        """插入一条告警记录

        v1.1 生命周期字段:
            alarm_id: 报警实例ID（AlarmManager triggered 事件产生，"{key}@{ts:.6f}"）
            status: "active"（进行中，可被 clear_alert 闭环）/ "instant"（旧版逐帧告警）
            clear_time: 恢复时间戳，一般由 clear_alert 回填
        """
        details_json = json.dumps(details or {}, ensure_ascii=False)
        row = (timestamp, vehicle_id, alert_type, severity, details_json,
               alarm_id, status, clear_time)
        with self._lock:
            self._alert_buffer.append(row)
            self._total_alerts += 1
            self._flush_alerts_unlocked()  # Alerts flush immediately

    def clear_alert(self, alarm_id: str, clear_time: float) -> int:
        """闭环一条进行中的告警：status → 'cleared' 并记录恢复时间；返回影响行数"""
        if self._conn is None:
            raise RuntimeError("Store 未打开，先调用 open()")
        with self._lock:
            cur = self._conn.execute(
                "UPDATE alerts SET status='cleared', clear_time=? "
                "WHERE alarm_id=? AND status='active'",
                (clear_time, alarm_id),
            )
            self._conn.commit()
            return cur.rowcount

    def update_alert_severity(self, alarm_id: str, severity: str) -> int:
        """升级一条进行中的告警严重级（escalated 事件）；返回影响行数"""
        if self._conn is None:
            raise RuntimeError("Store 未打开，先调用 open()")
        with self._lock:
            cur = self._conn.execute(
                "UPDATE alerts SET severity=? WHERE alarm_id=? AND status='active'",
                (severity, alarm_id),
            )
            self._conn.commit()
            return cur.rowcount

    def _fetch_alerts(self, sql: str, params: list) -> list[dict]:
        """执行告警查询并组装为 dict 列表（details 解析为 JSON）"""
        if self._conn is None:
            raise RuntimeError("Store 未打开，先调用 open()")
        with self._lock:
            cur = self._conn.execute(sql, params)
            columns = [c[0] for c in cur.description]
            rows = cur.fetchall()
        results = []
        for row in rows:
            d = dict(zip(columns, row))
            try:
                d["details"] = json.loads(d["details"])
            except (json.JSONDecodeError, TypeError):
                pass
            results.append(d)
        return results

    _ALERT_SELECT_COLS = (
        "id, timestamp, vehicle_id, alert_type, severity, details, "
        "alarm_id, status, clear_time"
    )

    def get_active_alerts(self, vehicle_id: str | None = None, limit: int = 200) -> list[dict]:
        """查询当前活跃（triggered 且未 cleared）的告警，按时间降序"""
        sql = f"SELECT {self._ALERT_SELECT_COLS} FROM alerts WHERE status='active'"
        params: list = []
        if vehicle_id is not None:
            sql += " AND vehicle_id=?"
            params.append(vehicle_id)
        sql += " ORDER BY timestamp DESC LIMIT ?"
        params.append(limit)
        return self._fetch_alerts(sql, params)

    def get_alert_history(self, vehicle_id: str | None = None, limit: int = 100) -> list[dict]:
        """查询告警历史（active/cleared/instant 全部状态），按时间降序"""
        sql = f"SELECT {self._ALERT_SELECT_COLS} FROM alerts WHERE 1=1"
        params: list = []
        if vehicle_id is not None:
            sql += " AND vehicle_id=?"
            params.append(vehicle_id)
        sql += " ORDER BY timestamp DESC LIMIT ?"
        params.append(limit)
        return self._fetch_alerts(sql, params)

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
