"""CAN日志回放器

从CSV/Parquet文件回放历史CAN数据，用于：
- 复现特定工况下的异常行为
- 离线测试异常检测算法
- 对比不同解码器版本的输出一致性

支持的日志格式:
- CSV: timestamp, frame_id, data_hex, is_extended, channel
- Parquet: 同上列名，高效压缩存储
"""

from __future__ import annotations

import csv
import time
from pathlib import Path
from typing import Iterator, Optional

from .base import CANDataSource, CANFrame


class LogReplayer(CANDataSource):
    """CAN日志回放器

    Args:
        log_path: 日志文件路径 (.csv or .parquet)
        realtime: True=按原始时间戳间隔回放, False=全速回放
        speed_factor: 回放速度倍率 (1.0=原速, 2.0=两倍速, 0.5=半速)
        loop: True=循环回放, False=播完停止
        start_time: 从指定时间戳开始回放 (None=从头开始)
        end_time: 回放到指定时间戳结束 (None=到文件末尾)
    """

    def __init__(
        self,
        log_path: str | Path,
        realtime: bool = True,
        speed_factor: float = 1.0,
        loop: bool = False,
        start_time: Optional[float] = None,
        end_time: Optional[float] = None,
    ):
        self.log_path = Path(log_path)
        self.realtime = realtime
        self.speed_factor = speed_factor
        self.loop = loop
        self.start_time = start_time
        self.end_time = end_time

        self._running = False
        self._frames: list[CANFrame] = []

    def open(self) -> None:
        """加载日志文件到内存"""
        if not self.log_path.exists():
            raise FileNotFoundError(f"Log file not found: {self.log_path}")

        suffix = self.log_path.suffix.lower()
        if suffix == ".csv":
            self._frames = self._load_csv()
        elif suffix in (".parquet", ".pq"):
            self._frames = self._load_parquet()
        else:
            raise ValueError(f"Unsupported log format: {suffix} (use .csv or .parquet)")

        # Apply time filters
        if self.start_time is not None:
            self._frames = [f for f in self._frames if f.timestamp >= self.start_time]
        if self.end_time is not None:
            self._frames = [f for f in self._frames if f.timestamp <= self.end_time]

        if not self._frames:
            raise ValueError("No frames match the specified time range")

        # Sort by timestamp
        self._frames.sort(key=lambda f: f.timestamp)
        self._running = True

    def close(self) -> None:
        self._running = False
        self._frames.clear()

    def stream(self) -> Iterator[CANFrame]:
        """回放CAN帧流"""
        if not self._running:
            self.open()

        while self._running and self._frames:
            wall_start = time.time()
            log_base_ts = self._frames[0].timestamp

            for i, frame in enumerate(self._frames):
                if not self._running:
                    break

                if self.realtime and i > 0:
                    # Calculate delay based on original inter-frame timing
                    dt_log = frame.timestamp - self._frames[i - 1].timestamp
                    dt_wall = dt_log / self.speed_factor
                    if dt_wall > 0:
                        time.sleep(dt_wall)

                yield frame

            if not self.loop:
                break

    def _load_csv(self) -> list[CANFrame]:
        """从CSV文件加载CAN帧"""
        frames = []
        with open(self.log_path, "r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                frame = CANFrame(
                    frame_id=int(row["frame_id"], 0),  # Support hex (0x...) and decimal
                    data=bytes.fromhex(row["data_hex"].replace(" ", "")),
                    timestamp=float(row["timestamp"]),
                    is_extended=row.get("is_extended", "false").lower() == "true",
                    channel=row.get("channel"),
                )
                frames.append(frame)
        return frames

    def _load_parquet(self) -> list[CANFrame]:
        """从Parquet文件加载CAN帧"""
        try:
            import pyarrow.parquet as pq
        except ImportError:
            raise ImportError("pyarrow is required for Parquet support: pip install pyarrow")

        table = pq.read_table(self.log_path)
        df = table.to_pandas()

        frames = []
        for _, row in df.iterrows():
            data_hex = row["data_hex"]
            if isinstance(data_hex, bytes):
                data = data_hex
            else:
                data = bytes.fromhex(str(data_hex).replace(" ", ""))

            frame = CANFrame(
                frame_id=int(row["frame_id"]),
                data=data,
                timestamp=float(row["timestamp"]),
                is_extended=bool(row.get("is_extended", False)),
                channel=row.get("channel"),
            )
            frames.append(frame)
        return frames

    @property
    def frame_count(self) -> int:
        """已加载的帧数（open()后可用）"""
        return len(self._frames)

    @property
    def duration(self) -> float:
        """日志时长（秒），open()后可用"""
        if len(self._frames) < 2:
            return 0.0
        return self._frames[-1].timestamp - self._frames[0].timestamp
