"""数据管道编排器

将 CAN采集 → MQTT发布 → 异常检测 → 订阅存储 串联为完整数据流。

P4升级: 集成异常检测模块，每帧数据自动经过规则引擎+特征工程→融合评分→告警写入。

典型用法:
    broker = InProcessBroker()
    store = TimeSeriesStore("data/timeseries.db")
    pipeline = PipelineOrchestrator(broker, store, vehicle_id="veh001")
    pipeline.enable_anomaly_detection()  # 可选: 启用异常检测
    pipeline.start()
    # ... CAN采集循环中调用 pipeline.on_decoded_frame(...) ...
    pipeline.stop()
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from .mqtt_bridge import InProcessBroker, MessageBroker, MqttMessage, MqttPublisher, MqttSubscriber
from .time_series_store import TimeSeriesStore

if TYPE_CHECKING:  # pragma: no cover
    # 仅供类型注解使用；运行时在 enable_anomaly_detection() 内部惰性 import，
    # 以免本模块硬依赖 scikit-learn
    from anomaly_detection.anomaly_scorer import AnomalyScorer
    from anomaly_detection.feature_engine import SlidingWindowFeatureEngine
    from anomaly_detection.rule_engine import RuleEngine


class PipelineOrchestrator:
    """数据管道编排器

    职责:
    1. 接收解码后的CAN帧数据，通过MQTT发布
    2. (P4) 对每个信号执行异常检测(规则引擎+特征工程)
    3. 订阅MQTT消息，写入时序存储
    4. 异常告警自动写入alerts表
    5. 管理broker/store生命周期
    """

    def __init__(
        self,
        broker: MessageBroker | None = None,
        store: TimeSeriesStore | None = None,
        vehicle_id: str = "veh001",
    ):
        self.broker = broker or InProcessBroker()
        self.store = store or TimeSeriesStore()
        self.vehicle_id = vehicle_id

        self.publisher = MqttPublisher(self.broker, vehicle_id=vehicle_id)
        self._subscriber: MqttSubscriber | None = None
        self._started = False

        # P4: Anomaly detection components (lazy init)
        self._rule_engine: RuleEngine | None = None
        self._feature_engine: SlidingWindowFeatureEngine | None = None
        self._scorer: AnomalyScorer | None = None
        self._anomaly_enabled = False
        self._anomaly_stats = {"evaluated": 0, "warnings": 0, "criticals": 0}

    def enable_anomaly_detection(
        self,
        rule_engine: RuleEngine | None = None,
        feature_engine: SlidingWindowFeatureEngine | None = None,
        scorer: AnomalyScorer | None = None,
    ) -> None:
        """启用异常检测 (P4)

        Args:
            rule_engine: 自定义RuleEngine实例，默认使用BMS标准规则集
            feature_engine: 自定义SlidingWindowFeatureEngine，默认window=30/step=10
            scorer: 自定义AnomalyScorer，默认rule_weight=0.6/ml_weight=0.4
        """
        from anomaly_detection.anomaly_scorer import AnomalyScorer
        from anomaly_detection.feature_engine import SlidingWindowFeatureEngine
        from anomaly_detection.rule_engine import RateOfChangeRule, RuleEngine, ThresholdRule

        if rule_engine is None:
            rule_engine = RuleEngine()
            # BMS标准规则 (GB/T 38661)
            rule_engine.add_rule(ThresholdRule("MaxCellVoltage", upper=4.2))
            rule_engine.add_rule(ThresholdRule("MinCellVoltage", lower=2.5))
            rule_engine.add_rule(ThresholdRule("PackVoltage", lower=240.0, upper=440.0))
            rule_engine.add_rule(ThresholdRule("SOC_Display", lower=0.0, upper=100.0))
            rule_engine.add_rule(ThresholdRule("BatteryTemp", upper=55.0))
            rule_engine.add_rule(RateOfChangeRule("SOC_Display", max_rate=5.0))
            rule_engine.add_rule(RateOfChangeRule("PackVoltage", max_rate=200.0))

        self._rule_engine = rule_engine
        self._feature_engine = feature_engine or SlidingWindowFeatureEngine(
            window_size=30, step_size=10
        )
        self._scorer = scorer or AnomalyScorer(rule_weight=0.6, ml_weight=0.4)
        self._anomaly_enabled = True
        self._anomaly_stats = {"evaluated": 0, "warnings": 0, "criticals": 0}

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
        timestamp: float | None = None,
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
        """MQTT回调: 将解码数据写入时序存储 + 异常检测(P4)"""
        payload = msg.payload
        ts = payload.get("timestamp", time.time())
        msg_name = payload.get("message_name", "UNKNOWN")
        vid = payload.get("vehicle_id", self.vehicle_id)
        signals = payload.get("signals", {})

        for sig_name, sig_data in signals.items():
            value = sig_data.get("value", 0.0)
            unit = sig_data.get("unit", "")
            raw = sig_data.get("raw", 0)

            # Write to time series store
            self.store.insert_signal(
                timestamp=ts,
                vehicle_id=vid,
                message_name=msg_name,
                signal_name=sig_name,
                value=value,
                unit=unit,
                raw_value=raw,
            )

            # P4: Anomaly detection
            if self._anomaly_enabled:
                self._run_anomaly_detection(sig_name, value, ts, vid)

    def _run_anomaly_detection(
        self, signal_name: str, value: float, timestamp: float, vehicle_id: str
    ) -> None:
        """对单个信号执行异常检测并写入告警"""
        rule_engine = self._rule_engine
        feature_engine = self._feature_engine
        scorer = self._scorer
        if rule_engine is None or feature_engine is None or scorer is None:
            # 调用点有 self._anomaly_enabled 门控，正常路径下三者必然已初始化；
            # 这里只做类型收窄兜底，不改变运行行为
            return

        self._anomaly_stats["evaluated"] += 1

        # Rule-based detection
        rule_results = rule_engine.evaluate(signal_name, value, timestamp)

        # Feature engineering (for future ML integration)
        feature_engine.update(signal_name, value, timestamp)

        # Fuse scores (ML score=None for now, can be added later)
        fused = scorer.fuse(signal_name, timestamp, rule_results, ml_score=None)

        if fused.is_anomalous:
            severity = fused.alert_level.value  # "warning" or "critical"
            self._anomaly_stats[f"{severity}s"] = self._anomaly_stats.get(f"{severity}s", 0) + 1

            # Write alert to store via MQTT
            self.publisher.publish_alert(
                alert_type=f"anomaly_{signal_name}",
                details={
                    "signal": signal_name,
                    "score": fused.final_score,
                    "reasons": fused.reasons,
                    "value": value,
                },
                severity=severity,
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
        result = {
            "publisher_messages": self.publisher.messages_published,
            "subscriber_messages": self._subscriber.messages_received if self._subscriber else 0,
            "store": self.store.stats,
            # MessageBroker.stats 有默认空实现，InProcessBroker / MqttBroker 各自覆盖，
            # 所以这里直接取即可，不必再 isinstance 判断具体 broker 类型
            "broker": self.broker.stats,
        }
        if self._anomaly_enabled:
            result["anomaly_detection"] = dict(self._anomaly_stats)
        return result

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.stop()
        return False
