"""数据管道编排器

将 CAN采集 → MQTT发布 → 订阅存储 串联为完整数据流。

典型用法:
    broker = InProcessBroker()
    store = TimeSeriesStore("data/timeseries.db")
    pipeline = PipelineOrchestrator(broker, store, vehicle_id="veh001")
    pipeline.start()
    # ... CAN采集循环中调用 pipeline.on_decoded_frame(...) ...
    pipeline.stop()
"""

from __future__ import annotations

import time
from typing import Any, Optional

from .mqtt_bridge import InProcessBroker, MessageBroker, MqttMessage, MqttPublisher, MqttSubscriber
from .time_series_store import TimeSeriesStore


class PipelineOrchestrator:
    """数据管道编排器

    职责:
    1. 接收解码后的CAN帧数据，通过MQTT发布
    2. 订阅MQTT消息，写入时序存储
    3. 管理broker/store生命周期
    """

    def __init__(
        self,
        broker: Optional[MessageBroker] = None,
        store: Optional[TimeSeriesStore] = None,
        vehicle_id: str = "veh001",
    ):
        self.broker = broker or InProcessBroker()
        self.store = store or TimeSeriesStore()
        self.vehicle_id = vehicle_id

        self.publisher = MqttPublisher(self.broker, vehicle_id=vehicle_id)
        self._subscriber: Optional[MqttSubscriber] = None
        self._started = False

    def start(self) -> None:
        """启动管道: 开启broker、store、注册订阅"""
        self.broker.start()
        self.store.open()

        # 订阅解码数据topic，写入store
        topic = f"vehicle/{self.vehicle_id}/can/decoded"
        self._subscriber = MqttSubscriber(
            broker=self.broker,
            topic=topic,
            callback=self._on_decoded_message,
        )
        self._subscriber.start()

        # 订阅告警topic
        alert_topic = f"vehicle/{self.vehicle_id}/alert"
        self._alert_subscriber = MqttSubscriber(
            broker=self.broker,
            topic=alert_topic,
            callback=self._on_alert_message,
        )
        self._alert_subscriber.start()

        self._started = True

    def stop(self) -> None:
        """停止管道: flush存储、关闭broker"""
        self._started = False
        self.store.close()
        self.broker.stop()

    def on_decoded_frame(
        self,
        message_name: str,
        signals: dict[str, dict[str, Any]],
        timestamp: Optional[float] = None,
    ) -> None:
        """外部调用: 传入一帧解码后的CAN数据

        Args:
            message_name: DBC消息名 (如 "ENGINE_DATA_01")
            signals: {"SignalName": {"value": 1500.0, "unit": "rpm", "raw": 12000}, ...}
            timestamp: Unix时间戳，默认当前时间
        """
        ts = timestamp or time.time()
        self.publisher.publish_decoded(message_name, signals, ts)

    def on_alert(
        self,
        alert_type: str,
        details: dict,
        severity: str = "warning",
    ) -> None:
        """外部调用: 传入一条告警"""
        self.publisher.publish_alert(alert_type, details, severity)

    def _on_decoded_message(self, msg: MqttMessage) -> None:
        """MQTT回调: 将解码数据写入时序存储"""
        payload = msg.payload
        ts = payload.get("timestamp", time.time())
        msg_name = payload.get("message_name", "UNKNOWN")
        vid = payload.get("vehicle_id", self.vehicle_id)
        signals = payload.get("signals", {})

        for sig_name, sig_data in signals.items():
            value = sig_data.get("value", 0.0)
            unit = sig_data.get("unit", "")
            raw = sig_data.get("raw", 0)
            self.store.insert_signal(
                timestamp=ts,
                vehicle_id=vid,
                message_name=msg_name,
                signal_name=sig_name,
                value=value,
                unit=unit,
                raw_value=raw,
            )

    def _on_alert_message(self, msg: MqttMessage) -> None:
        """MQTT回调: 将告警写入时序存储"""
        payload = msg.payload
        self.store.insert_alert(
            timestamp=payload.get("timestamp", time.time()),
            vehicle_id=payload.get("vehicle_id", self.vehicle_id),
            alert_type=payload.get("alert_type", "unknown"),
            severity=payload.get("severity", "warning"),
            details=payload.get("details", {}),
        )

    @property
    def stats(self) -> dict:
        return {
            "publisher_messages": self.publisher.messages_published,
            "subscriber_messages": self._subscriber.messages_received if self._subscriber else 0,
            "store": self.store.stats,
            "broker": self.broker.stats if isinstance(self.broker, InProcessBroker) else {},
        }

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.stop()
        return False
