"""CAN实时数据采集模块

提供三种数据源适配器（统一接口）：
- VirtualECU: 虚拟ECU仿真器，无需硬件即可开发调试
- CANBusReader: python-can适配层，对接真实OBD-II/CAN分析仪
- LogReplayer: 回放历史CAN日志文件

Usage:
    source = VirtualECU(dbc_path="data/dbc_files/sample_powertrain.dbc")
    for frame in source.stream():
        print(frame)
"""

from .base import CANDataSource, CANFrame
from .can_bus_reader import CANBusReader
from .log_replayer import LogReplayer
from .virtual_ecu import VirtualECU

__all__ = [
    "CANBusReader",
    "CANFrame",
    "CANDataSource",
    "VirtualECU",
    "LogReplayer",
]
