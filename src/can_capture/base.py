"""CAN数据源抽象基类

定义统一接口，所有数据源（虚拟ECU、真实CAN总线、日志回放）都实现此协议。
这样上层采集/解码/存储代码不需要关心数据来源。

设计原则:
- 面向接口编程：上层只依赖 CANDataSource 协议
- 可替换性：开发时用 VirtualECU，测试时用 LogReplayer，部署时切 CANBusReader
- 零拷贝：CANFrame 使用 dataclass + slots 减少GC压力（10Hz采集场景）
"""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Iterator, Optional


@dataclass(slots=True)
class CANFrame:
    """原始CAN帧（未解码）

    Attributes:
        frame_id: CAN仲裁ID (11-bit standard or 29-bit extended)
        data: 报文数据域 (0-8 bytes for classic CAN, 0-64 for CAN-FD)
        timestamp: 接收时间戳 (Unix epoch seconds, float precision)
        is_extended: True = 29-bit extended ID, False = 11-bit standard
        channel: CAN通道标识 (如 "can0", "vcan0", None for virtual)
    """
    frame_id: int
    data: bytes
    timestamp: float
    is_extended: bool = False
    channel: Optional[str] = None

    @property
    def dlc(self) -> int:
        """Data Length Code"""
        return len(self.data)

    def __repr__(self) -> str:
        hex_data = " ".join(f"{b:02X}" for b in self.data)
        id_fmt = f"0x{self.frame_id:08X}" if self.is_extended else f"0x{self.frame_id:03X}"
        return f"CANFrame(id={id_fmt}, dlc={self.dlc}, data=[{hex_data}], ts={self.timestamp:.6f})"


class CANDataSource(ABC):
    """CAN数据源抽象基类

    所有具体数据源必须实现 stream() 方法，返回 CANFrame 迭代器。
    支持 with 语句自动管理资源（打开/关闭CAN接口）。
    """

    @abstractmethod
    def open(self) -> None:
        """初始化数据源（打开CAN接口/加载文件/启动仿真）"""
        ...

    @abstractmethod
    def close(self) -> None:
        """释放资源（关闭CAN接口/文件句柄/停止仿真）"""
        ...

    @abstractmethod
    def stream(self) -> Iterator[CANFrame]:
        """生成CAN帧流

        Yields:
            CANFrame: 按时间顺序产出的原始CAN帧

        Note:
            - 实时数据源（VirtualECU/CANBusReader）会阻塞等待下一帧
            - 离线数据源（LogReplayer）按日志时间戳或全速回放
            - 调用方应在循环中检查退出条件（KeyboardInterrupt等）
        """
        ...

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
        return False

    @staticmethod
    def now() -> float:
        """高精度时间戳（秒），统一使用 time.time()"""
        return time.time()
