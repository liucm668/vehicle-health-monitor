"""MQTT消息桥接层

提供进程内MQTT模拟器和真实paho-mqtt适配器的统一接口。
开发/测试时用InProcessBroker（零依赖），部署时切换到真实broker只需改配置。

消息协议 (JSON):
{
    "timestamp": 1701234567.890,
    "frame_id": "0x0CF00400",
    "message_name": "ENGINE_DATA_01",
    "signals": {
        "EngineSpeed": {"value": 1500.0, "unit": "rpm", "raw": 12000},
        "EngineCoolantTemp": {"value": 85.0, "unit": "degC", "raw": 125}
    }
}

Topic约定:
  vehicle/{vehicle_id}/can/decoded   — 解码后的信号数据
  vehicle/{vehicle_id}/can/raw       — 原始CAN帧(hex)
  vehicle/{vehicle_id}/alert         — 异常告警
"""

from __future__ import annotations

import json
import queue
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


@dataclass
class MqttMessage:
    """MQTT消息封装"""
    topic: str
    payload: dict[str, Any]
    timestamp: float = field(default_factory=time.time)
    qos: int = 0
    retained: bool = False

    def to_json(self) -> str:
        return json.dumps(self.payload, ensure_ascii=False)

    @classmethod
    def from_json(cls, topic: str, json_str: str) -> MqttMessage:
        return cls(topic=topic, payload=json.loads(json_str))


def topic_matches(pattern: str, topic: str) -> bool:
    """MQTT topic匹配规则: + 匹配单层, # 匹配多层

    提取成模块级函数是为了让真实 broker 适配器（mqtt_real_broker.MqttBroker）复用同一套
    匹配语义——即使真 broker 已在服务端做过订阅过滤，本地仍需按 pattern 把消息分发给
    对应的多个回调，两边规则必须一致，否则换 broker 会改变投递行为。
    """
    pattern_parts = pattern.split("/")
    topic_parts = topic.split("/")

    for i, pp in enumerate(pattern_parts):
        if pp == "#":
            return True  # # matches everything after
        if i >= len(topic_parts):
            return False
        if pp != "+" and pp != topic_parts[i]:
            return False

    return len(pattern_parts) == len(topic_parts)


class MessageBroker(ABC):
    """消息代理抽象基类"""

    @abstractmethod
    def publish(self, message: MqttMessage) -> None: ...

    @abstractmethod
    def subscribe(self, topic: str, callback: Callable[[MqttMessage], None]) -> None: ...

    @abstractmethod
    def start(self) -> None: ...

    @abstractmethod
    def stop(self) -> None: ...

    @property
    def stats(self) -> dict[str, Any]:
        """运行统计。默认空实现，子类按需覆盖（InProcessBroker/MqttBroker 都有）"""
        return {}


class InProcessBroker(MessageBroker):
    """进程内消息代理（零外部依赖）

    使用thread-safe Queue实现pub/sub，适合开发和单机测试。
    支持通配符订阅 (+ 和 #)。
    """

    def __init__(self, max_queue_size: int = 10000):
        self._queue: queue.Queue[MqttMessage] = queue.Queue(maxsize=max_queue_size)
        self._subscribers: list[tuple[str, Callable[[MqttMessage], None]]] = []
        self._running = False
        self._dispatch_thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._stats = {"published": 0, "delivered": 0, "dropped": 0}

    def publish(self, message: MqttMessage) -> None:
        try:
            self._queue.put_nowait(message)
            self._stats["published"] += 1
        except queue.Full:
            self._stats["dropped"] += 1

    def subscribe(self, topic: str, callback: Callable[[MqttMessage], None]) -> None:
        with self._lock:
            self._subscribers.append((topic, callback))

    def start(self) -> None:
        self._running = True
        self._dispatch_thread = threading.Thread(target=self._dispatch_loop, daemon=True)
        self._dispatch_thread.start()

    def stop(self) -> None:
        self._running = False
        if self._dispatch_thread:
            self._dispatch_thread.join(timeout=2.0)

    def _dispatch_loop(self) -> None:
        """后台分发线程：从队列取消息，匹配topic，调用回调"""
        while self._running:
            try:
                msg = self._queue.get(timeout=0.1)
            except queue.Empty:
                continue

            with self._lock:
                for pattern, callback in self._subscribers:
                    if self._topic_matches(pattern, msg.topic):
                        try:
                            callback(msg)
                            self._stats["delivered"] += 1
                        except Exception:
                            pass  # Don't let subscriber errors crash the broker

    @staticmethod
    def _topic_matches(pattern: str, topic: str) -> bool:
        """MQTT topic匹配规则: + 匹配单层, # 匹配多层

        保留此静态方法是为了兼容既有调用方（tests/test_data_pipeline.py 直接测它），
        实现已统一到模块级 topic_matches()。
        """
        return topic_matches(pattern, topic)

    @property
    def stats(self) -> dict[str, int]:
        return self._stats.copy()


class MqttPublisher:
    """MQTT发布器

    Args:
        broker: 消息代理实例
        vehicle_id: 车辆标识符
        topic_prefix: topic前缀，默认 "vehicle/{vehicle_id}"
    """

    def __init__(
        self,
        broker: MessageBroker,
        vehicle_id: str = "veh001",
        topic_prefix: str | None = None,
    ):
        self.broker = broker
        self.vehicle_id = vehicle_id
        self.topic_prefix = topic_prefix or f"vehicle/{vehicle_id}"
        self._msg_count = 0

    def publish_decoded(
        self, message_name: str, signals: dict[str, dict], timestamp: float
    ) -> None:
        """发布解码后的信号数据"""
        payload = {
            "timestamp": timestamp,
            "message_name": message_name,
            "vehicle_id": self.vehicle_id,
            "signals": signals,
        }
        msg = MqttMessage(
            topic=f"{self.topic_prefix}/can/decoded",
            payload=payload,
            timestamp=timestamp,
        )
        self.broker.publish(msg)
        self._msg_count += 1

    def publish_alert(
        self,
        alert_type: str,
        details: dict,
        severity: str = "warning",
        *,
        timestamp: float | None = None,
        alarm_id: str | None = None,
        lifecycle: str = "instant",
    ) -> None:
        """发布异常告警

        v1.1 生命周期扩展（均可选，缺省即旧版逐帧告警行为）:
            timestamp: 事件时间（默认取 now）；cleared 事件必须带观测时间，
                       否则闭环时长会用落库时刻计算而不准
            alarm_id: 报警实例ID，triggered/escalated/cleared 事件配对用
            lifecycle: "instant"(旧行为) / "triggered" / "escalated" / "cleared"
        """
        ts = timestamp if timestamp is not None else time.time()
        payload = {
            "timestamp": ts,
            "vehicle_id": self.vehicle_id,
            "alert_type": alert_type,
            "severity": severity,
            "details": details,
            "alarm_id": alarm_id,
            "lifecycle": lifecycle,
        }
        msg = MqttMessage(
            topic=f"{self.topic_prefix}/alert",
            payload=payload,
            timestamp=ts,
        )
        self.broker.publish(msg)
        # 与 publish_decoded 保持一致：漏了这一行会让 messages_published 少算所有告警，
        # 而 PipelineOrchestrator 正是靠它对外汇报发出去多少条消息
        self._msg_count += 1

    def publish_soh(
        self,
        soh: float,
        grade: str,
        components: dict,
        reasons: list,
        timestamp: float | None = None,
    ) -> None:
        """发布电池健康度快照 (v1.1-③)

        SOH 是慢变量：按评估周期（min_interval_sec）发布一条而非逐帧。
        下游（看板/云端）订阅 {prefix}/soh 即可拿到健康度趋势。
        """
        ts = timestamp if timestamp is not None else time.time()
        payload = {
            "timestamp": ts,
            "vehicle_id": self.vehicle_id,
            "soh": soh,
            "grade": grade,
            "components": components,
            "reasons": reasons,
        }
        msg = MqttMessage(
            topic=f"{self.topic_prefix}/soh",
            payload=payload,
            timestamp=ts,
        )
        self.broker.publish(msg)
        self._msg_count += 1

    def publish_soc(
        self,
        soc: float,
        sigma: float,
        soc_ocv: float | None = None,
        soc_display: float | None = None,
        soh_used: float = 1.0,
        kalman_gain: float = 0.0,
        timestamp: float | None = None,
    ) -> None:
        """发布 SOC 荷电状态估计快照 (v1.1-④)

        SOC 是快变量但估计值本身平滑（EKF 已滤波），按节流周期发布一条。
        下游订阅 {prefix}/soc 拿到融合 SOC + 不确定度 σ + 两路观测锚点
        （OCV 映射值、BMS 自报值）+ 所用 SOH。sigma 大表示当前不确定
        （刚冷启动/长时间断档/久无 OCV 观测）。
        """
        ts = timestamp if timestamp is not None else time.time()
        payload = {
            "timestamp": ts,
            "vehicle_id": self.vehicle_id,
            "soc": soc,
            "sigma": sigma,
            "soc_ocv": soc_ocv,
            "soc_display": soc_display,
            "soh_used": soh_used,
            "kalman_gain": kalman_gain,
        }
        msg = MqttMessage(
            topic=f"{self.topic_prefix}/soc",
            payload=payload,
            timestamp=ts,
        )
        self.broker.publish(msg)
        self._msg_count += 1

    @property
    def messages_published(self) -> int:
        return self._msg_count


class MqttSubscriber:
    """MQTT订阅器

    Args:
        broker: 消息代理实例
        topic: 订阅topic (支持 + 和 # 通配符)
        callback: 收到消息时的回调函数
    """

    def __init__(
        self,
        broker: MessageBroker,
        topic: str,
        callback: Callable[[MqttMessage], None],
    ):
        self.broker = broker
        self.topic = topic
        self.callback = callback
        self._received_count = 0

    def start(self) -> None:
        """注册订阅"""
        def _wrapped_callback(msg: MqttMessage) -> None:
            self._received_count += 1
            self.callback(msg)

        self.broker.subscribe(self.topic, _wrapped_callback)

    @property
    def messages_received(self) -> int:
        return self._received_count
