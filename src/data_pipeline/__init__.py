"""数据采集与存储管道模块 (P2)

架构:
  CAN Source → MQTT Publisher → MQTT Subscriber → TimeSeriesStore → Query API → Dashboard

设计原则:
- 单机零依赖: 进程内Queue模拟MQTT, SQLite+Parquet替代时序数据库
- 可替换: InProcessBroker 与 MqttBroker 实现同一个 MessageBroker ABC，
  换 broker 实例即可从单机开发切到云端部署，上层代码零改动
- 批量写入: 攒批后一次性写入SQLite/Parquet，减少IO开销
- 查询友好: 按时间范围、信号名、异常标记多维过滤
"""

from .mqtt_bridge import (
    InProcessBroker,
    MessageBroker,
    MqttMessage,
    MqttPublisher,
    MqttSubscriber,
    topic_matches,
)
from .mqtt_real_broker import MqttBroker
from .query_api import DataQueryAPI
from .time_series_store import TimeSeriesStore

__all__ = [
    "MessageBroker",
    "MqttBroker",
    "MqttMessage",
    "MqttPublisher",
    "MqttSubscriber",
    "InProcessBroker",
    "TimeSeriesStore",
    "DataQueryAPI",
    "topic_matches",
]
