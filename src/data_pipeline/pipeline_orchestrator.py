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
    from anomaly_detection.alarm_manager import AlarmManager
    from anomaly_detection.anomaly_scorer import AnomalyScorer
    from anomaly_detection.feature_engine import SlidingWindowFeatureEngine
    from anomaly_detection.rule_engine import RuleEngine
    from anomaly_detection.soh_estimator import SohBaseline, SohEstimator, SohScore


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
        # v1.1: 报警生命周期（去抖/升级/恢复/冷却），可选；None 时保持旧版逐帧告警
        self._alarm_manager: AlarmManager | None = None
        # v1.1-②: 热失控前兆规则组标记（规则本身挂在 rule_engine 上）
        self._thermal_enabled = False
        # v1.1-③: SOH 健康度估计器，可选；None 时管道行为与旧版完全一致
        self._soh_estimator: SohEstimator | None = None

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

    def enable_alarm_lifecycle(
        self,
        confirm_frames: int = 3,
        clear_frames: int = 3,
        cooldown_sec: float = 30.0,
        policies: dict[str, Any] | None = None,
    ) -> None:
        """启用报警生命周期管理 (v1.1): 去抖触发、严重级升级、恢复确认、冷却抑制

        需与 enable_anomaly_detection() 配合使用；不启用时保持旧版逐帧告警行为。
        启用后告警记录带 alarm_id/status/clear_time：triggered → status='active'
        落库，cleared → 同一条记录闭环为 'cleared'，escalated → 原位更新 severity，
        一个报警回合只有一条记录，不再逐帧轰炸。

        Args:
            confirm_frames: 去抖窗口，连续 N 帧越限才确认报警
            clear_frames: 连续 M 帧正常才确认恢复
            cooldown_sec: 恢复后的冷却期（秒），期内再次越限不重复触发
            policies: 按信号覆盖策略 {"BatteryTemp": AlarmPolicy(confirm_frames=5)}
        """
        from anomaly_detection.alarm_manager import AlarmManager, AlarmPolicy

        self._alarm_manager = AlarmManager(
            default_policy=AlarmPolicy(
                confirm_frames=confirm_frames,
                clear_frames=clear_frames,
                cooldown_sec=cooldown_sec,
            ),
            policies=policies,
        )

    def enable_thermal_protection(self) -> None:
        """启用热失控前兆规则组 (v1.1-②): dT/dt温升 + 电压骤降 + 绝缘趋势 + 复合判定

        GB 38031 热失控报警场景的四条规则（详见 anomaly_detection.thermal_rules）。
        未调用 enable_anomaly_detection() 时自动先启用（BMS 标准规则组）。
        规则追加进同一个 RuleEngine，与 enable_alarm_lifecycle() 可叠加——
        复合规则 thermal_runaway_precursor 触发即 critical（score>=0.6）。
        """
        from anomaly_detection.thermal_rules import default_thermal_rules

        if self._rule_engine is None:
            self.enable_anomaly_detection()
        rule_engine = self._rule_engine
        if rule_engine is None:
            # enable_anomaly_detection() 必然完成赋值，这里只做 mypy 类型收窄兜底
            return
        for rule in default_thermal_rules():
            rule_engine.add_rule(rule)
        self._thermal_enabled = True

    def enable_soh_estimation(
        self,
        min_interval_sec: float = 60.0,
        baseline: SohBaseline | None = None,
        weights: dict[str, float] | None = None,
    ) -> None:
        """启用电池健康度 SOH 估计 (v1.1-③)

        与 enable_anomaly_detection 相互独立（SOH 观察所有帧，含正常帧），
        与生命周期(v1.1-①)/热失控前兆(v1.1-②)可叠加启用。评估结果:
        - 每 min_interval_sec 发布一条 {prefix}/soh 健康度快照
        - 等级 degraded → warning 告警、replace → critical 告警
          （instant 落库；SOH 是慢变量，不需要去抖/闭环那套）

        Args:
            min_interval_sec: 评估最小间隔秒（SOH 是慢变量，默认 60s）
            baseline: 出厂基线与判废阈值，默认 SohBaseline()（400V 级乘用车包）
            weights: 子项权重覆盖，默认 resistance 0.35 / cycles 0.30 /
                     cell_consistency 0.20 / temp_consistency 0.05 /
                     insulation 0.10（缺失特征自动重归一化）
        """
        from anomaly_detection.soh_estimator import SohEstimator

        self._soh_estimator = SohEstimator(
            baseline=baseline,
            weights=weights,
            min_interval_sec=min_interval_sec,
        )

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

        # v1.1-③: SOH 健康度估计（独立开关；观察所有信号，含正常帧）
        if self._soh_estimator is not None:
            for sig_name, sig_data in signals.items():
                self._soh_estimator.observe(sig_name, sig_data.get("value", 0.0), ts)
            soh_score = self._soh_estimator.maybe_evaluate(ts)
            if soh_score is not None:
                self._publish_soh(soh_score, ts)

    def _publish_soh(self, score: SohScore, ts: float) -> None:
        """发布 SOH 快照；degraded/replace 时另发一条退化告警"""
        self.publisher.publish_soh(
            soh=score.soh,
            grade=score.grade,
            components=score.components,
            reasons=score.reasons,
            timestamp=ts,
        )
        estimator = self._soh_estimator
        if estimator is None:
            return
        alert = estimator.to_alert(score)
        if alert is not None:
            severity, details = alert
            # instant 落库（走 _on_alert_message 旧路径），SOH 告警低频且
            # 每次评估携带最新值，不需要 alarm_id 生命周期那套
            self.publisher.publish_alert(
                alert_type="soh_degradation",
                details=details,
                severity=severity,
                timestamp=ts,
            )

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

        severity = fused.alert_level.value  # "normal" / "warning" / "critical"
        if fused.is_anomalous:
            # 帧级计数保持旧语义，不受生命周期开关影响
            self._anomaly_stats[f"{severity}s"] = self._anomaly_stats.get(f"{severity}s", 0) + 1

        if self._alarm_manager is not None:
            # v1.1 生命周期模式：状态机决定何时发什么事件（去抖/升级/恢复/冷却）
            ev = self._alarm_manager.update(
                key=signal_name,
                violated=fused.is_anomalous,
                timestamp=timestamp,
                severity=severity,
                score=fused.final_score,
                reason="; ".join(fused.reasons) if fused.is_anomalous else "",
                value=value,
            )
            if ev is None:
                return
            details: dict[str, Any]
            if ev.event == "cleared":
                details = {
                    "signal": signal_name,
                    "duration_sec": ev.details.get("duration_sec"),
                    "violation_frames": ev.details.get("violation_frames"),
                    "peak_score": ev.details.get("peak_score"),
                }
            else:
                details = {
                    "signal": signal_name,
                    "score": fused.final_score,
                    "reasons": fused.reasons if fused.is_anomalous else [],
                    "value": value,
                }
                if ev.event == "escalated":
                    details["escalated_from"] = ev.details.get("from")
            self.publisher.publish_alert(
                alert_type=f"anomaly_{signal_name}",
                details=details,
                severity=ev.severity,
                timestamp=timestamp,
                alarm_id=ev.alarm_id,
                lifecycle=ev.event,
            )
            return

        if fused.is_anomalous:
            # 旧版模式: 每个越限帧都单独落一条告警（无去抖/闭环）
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
        """MQTT回调: 将告警写入时序存储 (v1.1: 按 lifecycle 事件分派)"""
        payload = msg.payload
        ts = payload.get("timestamp", time.time())
        alarm_id = payload.get("alarm_id")
        lifecycle = payload.get("lifecycle", "instant")

        if lifecycle == "cleared" and alarm_id:
            # 恢复闭环: 把 triggered 落库的那条记录置为 cleared，而不是再插一条新告警
            self.store.clear_alert(alarm_id, clear_time=ts)
            return
        if lifecycle == "escalated" and alarm_id:
            # 升级: 原位更新 severity，不产生新记录
            self.store.update_alert_severity(alarm_id, payload.get("severity", "warning"))
            return
        self.store.insert_alert(
            timestamp=ts,
            vehicle_id=payload.get("vehicle_id", self.vehicle_id),
            alert_type=payload.get("alert_type", "unknown"),
            severity=payload.get("severity", "warning"),
            details=payload.get("details", {}),
            alarm_id=alarm_id,
            status="active" if lifecycle == "triggered" and alarm_id else "instant",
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
            anomaly_stats: dict[str, Any] = dict(self._anomaly_stats)
            if self._alarm_manager is not None:
                anomaly_stats["alarm_lifecycle"] = self._alarm_manager.stats
                anomaly_stats["active_alarms"] = len(self._alarm_manager.active_alarms)
            if self._thermal_enabled:
                anomaly_stats["thermal_protection"] = True
            result["anomaly_detection"] = anomaly_stats
        if self._soh_estimator is not None:
            result["soh"] = self._soh_estimator.stats
        return result

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.stop()
        return False
