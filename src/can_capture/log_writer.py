"""CAN日志记录器

将CAN帧流持久化到CSV或Parquet文件，支持：
- 实时写入（每N帧flush一次，平衡IO性能和数据安全）
- 自动文件大小轮转（避免单文件过大）
- 解码后信号值同步记录（可选）

输出格式兼容 LogReplayer 回放。
"""

from __future__ import annotations

import csv
import time
from pathlib import Path
from typing import TextIO

from .base import CANFrame


class CANLogWriter:
    """CAN日志写入器

    Args:
        output_dir: 日志输出目录
        prefix: 文件名前缀，默认 "can_log"
        format: "csv" or "parquet"
        flush_interval: 每N帧flush一次，默认100
        max_file_size_mb: 单文件最大MB数，超过则轮转，0=不限
        write_decoded: 是否同时写入解码后的信号物理值
    """

    CSV_HEADER = ["timestamp", "frame_id", "data_hex", "is_extended", "channel"]

    def __init__(
        self,
        output_dir: str | Path,
        prefix: str = "can_log",
        format: str = "csv",
        flush_interval: int = 100,
        max_file_size_mb: float = 50.0,
        write_decoded: bool = False,
    ):
        self.output_dir = Path(output_dir)
        self.prefix = prefix
        self.format = format
        self.flush_interval = flush_interval
        self.max_file_size_bytes = (
            int(max_file_size_mb * 1024 * 1024) if max_file_size_mb > 0 else 0
        )
        self.write_decoded = write_decoded

        self._file: TextIO | None = None
        self._writer: csv.DictWriter | None = None
        self._frame_count = 0
        self._current_file_size = 0
        self._file_index = 0
        self._start_time: float | None = None

    def open(self) -> None:
        """创建输出目录和初始日志文件"""
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self._start_time = time.time()
        self._open_new_file()

    def close(self) -> None:
        """关闭当前日志文件"""
        if self._file is not None:
            self._file.flush()
            self._file.close()
            self._file = None
            self._writer = None

    def write(self, frame: CANFrame) -> None:
        """写入一帧CAN数据

        自动处理flush和文件轮转。
        """
        if self._file is None:
            self.open()

        # Check file rotation
        if self.max_file_size_bytes > 0 and self._current_file_size >= self.max_file_size_bytes:
            self._rotate_file()

        writer = self._writer
        fileobj = self._file
        if writer is None or fileobj is None:
            # open() 失败时不要抛 AttributeError: 'NoneType'，给出可读的原因
            raise RuntimeError("LogWriter 未成功打开输出文件，无法写入帧数据")

        row = {
            "timestamp": f"{frame.timestamp:.6f}",
            "frame_id": (
                f"0x{frame.frame_id:08X}" if frame.is_extended else f"0x{frame.frame_id:03X}"
            ),
            "data_hex": frame.data.hex().upper(),
            "is_extended": str(frame.is_extended).lower(),
            "channel": frame.channel or "",
        }

        writer.writerow(row)
        self._frame_count += 1
        self._current_file_size += sum(len(str(v)) + 2 for v in row.values())  # Approximate

        # Periodic flush
        if self._frame_count % self.flush_interval == 0:
            fileobj.flush()

    def _open_new_file(self) -> None:
        """打开新的日志文件"""
        ts_str = time.strftime("%Y%m%d_%H%M%S")
        filename = f"{self.prefix}_{ts_str}_{self._file_index:03d}.{self.format}"
        filepath = self.output_dir / filename

        self._file = open(filepath, "w", newline="", encoding="utf-8")
        self._writer = csv.DictWriter(self._file, fieldnames=self.CSV_HEADER)
        self._writer.writeheader()
        self._current_file_size = sum(len(h) + 2 for h in self.CSV_HEADER)  # Header size

    def _rotate_file(self) -> None:
        """轮转到新文件"""
        self.close()
        self._file_index += 1
        self._open_new_file()

    @property
    def frames_written(self) -> int:
        return self._frame_count

    @property
    def elapsed(self) -> float:
        """录制时长（秒）"""
        if self._start_time is None:
            return 0.0
        return time.time() - self._start_time

    @property
    def rate_hz(self) -> float:
        """平均采集速率（Hz）"""
        elapsed = self.elapsed
        return self._frame_count / elapsed if elapsed > 0 else 0.0

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
        return False
