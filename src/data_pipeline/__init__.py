"""数据采集与存储管道模块 (P2)

架构:
  CAN Source → MQTT Publisher → MQTT Subscriber → TimeSeriesStore → Query API → Dashboard

设计原则:
- 零外部依赖: 进程内Queue模拟MQTT, SQLite+Parquet替代时序数据库
- 可替换: MqttPublisher/MqttSubscriber 接口兼容 paho-mqtt 真实broker
- 批量写入: 攒批后一次性写入SQLite/Parquet，减少IO开销
- 查询友好: 按时间范围、信号名、异常标记多维过滤
"""

from .mqtt_bridge import MqttPublisher, MqttSubscriber, InProcessBroker
from .time_series_store import TimeSeriesStore
from .query_api import DataQueryAPI

__all__ = [
    "MqttPublisher",
    "MqttSubscriber",
    "InProcessBroker",
    "TimeSeriesStore",
    "DataQueryAPI",
]
