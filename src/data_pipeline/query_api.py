"""数据查询API

提供对时序存储的多维查询能力，供Dashboard和外部分析脚本使用。

查询维度:
- 时间范围 (start_time, end_time)
- 信号名过滤 (signal_names列表)
- 车辆ID过滤
- 消息名过滤
- 告警级别过滤
- 分页 (limit/offset)

返回格式: list[dict]，每个dict对应一行记录。
后续可扩展为pandas DataFrame输出。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Optional


class DataQueryAPI:
    """时序数据查询接口

    Args:
        db_path: SQLite数据库路径（与TimeSeriesStore共用同一个库）
    """

    def __init__(self, db_path: str | Path = "data/timeseries.db"):
        self.db_path = Path(db_path)
        self._conn: Optional[sqlite3.Connection] = None

    def open(self) -> None:
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row

    def close(self) -> None:
        if self._conn:
            self._conn.close()
            self._conn = None

    def query_signals(
        self,
        start_time: Optional[float] = None,
        end_time: Optional[float] = None,
        vehicle_id: Optional[str] = None,
        message_name: Optional[str] = None,
        signal_names: Optional[list[str]] = None,
        limit: int = 10000,
        offset: int = 0,
    ) -> list[dict]:
        """查询信号数据

        Returns:
            [{"timestamp": ..., "vehicle_id": ..., "message_name": ...,
              "signal_name": ..., "value": ..., "unit": ..., "raw_value": ...}, ...]
        """
        if self._conn is None:
            raise RuntimeError("Call open() before querying")

        conditions: list[str] = []
        params: list = []

        if start_time is not None:
            conditions.append("timestamp >= ?")
            params.append(start_time)
        if end_time is not None:
            conditions.append("timestamp <= ?")
            params.append(end_time)
        if vehicle_id is not None:
            conditions.append("vehicle_id = ?")
            params.append(vehicle_id)
        if message_name is not None:
            conditions.append("message_name = ?")
            params.append(message_name)
        if signal_names:
            placeholders = ", ".join("?" for _ in signal_names)
            conditions.append(f"signal_name IN ({placeholders})")
            params.extend(signal_names)

        where_clause = " AND ".join(conditions) if conditions else "1=1"
        sql = f"""
            SELECT timestamp, vehicle_id, message_name, signal_name, value, unit, raw_value
            FROM signals
            WHERE {where_clause}
            ORDER BY timestamp ASC
            LIMIT ? OFFSET ?
        """
        params.extend([limit, offset])

        rows = self._conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def query_alerts(
        self,
        start_time: Optional[float] = None,
        end_time: Optional[float] = None,
        vehicle_id: Optional[str] = None,
        severity: Optional[str] = None,
        alert_type: Optional[str] = None,
        limit: int = 1000,
    ) -> list[dict]:
        """查询告警数据"""
        if self._conn is None:
            raise RuntimeError("Call open() before querying")

        conditions: list[str] = []
        params: list = []

        if start_time is not None:
            conditions.append("timestamp >= ?")
            params.append(start_time)
        if end_time is not None:
            conditions.append("timestamp <= ?")
            params.append(end_time)
        if vehicle_id is not None:
            conditions.append("vehicle_id = ?")
            params.append(vehicle_id)
        if severity is not None:
            conditions.append("severity = ?")
            params.append(severity)
        if alert_type is not None:
            conditions.append("alert_type = ?")
            params.append(alert_type)

        where_clause = " AND ".join(conditions) if conditions else "1=1"
        sql = f"""
            SELECT timestamp, vehicle_id, alert_type, severity, details
            FROM alerts
            WHERE {where_clause}
            ORDER BY timestamp DESC
            LIMIT ?
        """
        params.append(limit)

        rows = self._conn.execute(sql, params).fetchall()
        results = []
        for row in rows:
            d = dict(row)
            try:
                d["details"] = json.loads(d["details"])
            except (json.JSONDecodeError, TypeError):
                pass
            results.append(d)
        return results

    def get_signal_summary(
        self,
        signal_name: str,
        vehicle_id: Optional[str] = None,
        start_time: Optional[float] = None,
        end_time: Optional[float] = None,
    ) -> dict:
        """获取单个信号的统计摘要 (min/max/avg/count/latest)"""
        if self._conn is None:
            raise RuntimeError("Call open() before querying")

        conditions = ["signal_name = ?"]
        params: list = [signal_name]

        if vehicle_id:
            conditions.append("vehicle_id = ?")
            params.append(vehicle_id)
        if start_time is not None:
            conditions.append("timestamp >= ?")
            params.append(start_time)
        if end_time is not None:
            conditions.append("timestamp <= ?")
            params.append(end_time)

        where_clause = " AND ".join(conditions)
        sql = f"""
            SELECT
                MIN(value) as min_val,
                MAX(value) as max_val,
                AVG(value) as avg_val,
                COUNT(*) as sample_count,
                MIN(timestamp) as first_ts,
                MAX(timestamp) as last_ts
            FROM signals
            WHERE {where_clause}
        """
        row = self._conn.execute(sql, params).fetchone()
        if row is None or row["sample_count"] == 0:
            return {"signal_name": signal_name, "sample_count": 0}

        return {
            "signal_name": signal_name,
            "min": row["min_val"],
            "max": row["max_val"],
            "avg": round(row["avg_val"], 4) if row["avg_val"] else None,
            "sample_count": row["sample_count"],
            "first_timestamp": row["first_ts"],
            "last_timestamp": row["last_ts"],
            "duration_sec": round(row["last_ts"] - row["first_ts"], 2) if row["first_ts"] and row["last_ts"] else 0,
        }

    def list_available_signals(self, vehicle_id: Optional[str] = None) -> list[dict]:
        """列出所有可用信号及其基本信息"""
        if self._conn is None:
            raise RuntimeError("Call open() before querying")

        if vehicle_id:
            sql = """
                SELECT DISTINCT message_name, signal_name, unit
                FROM signals WHERE vehicle_id = ?
                ORDER BY message_name, signal_name
            """
            rows = self._conn.execute(sql, [vehicle_id]).fetchall()
        else:
            sql = """
                SELECT DISTINCT message_name, signal_name, unit
                FROM signals
                ORDER BY message_name, signal_name
            """
            rows = self._conn.execute(sql).fetchall()

        return [dict(row) for row in rows]

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
        return False
