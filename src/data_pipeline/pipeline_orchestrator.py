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
    from anomaly_detection.soc_estimator import SocEstimator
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
        # v1.1-④: SOC 荷电状态估计器（EKF），可选；None 时管道行为与旧版一致
        self._soc_estimator: SocEstimator | None = None
        self._soc_min_interval_sec: float = 5.0
        self._soc_last_publish: float | None = None
        self._soc_last_temp: float | None = None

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
            # RC10: 单边 upper 的 ThresholdRule 按 超出量/|upper| × severity_weight 计分
            # (rule_engine.py:111)。默认 weight=1 时 4.35V 只有 0.15/4.2=0.036，
            # 要到 warning(0.3) 需 5.46V——物理不可达，规则形同虚设（历史上
            # overvolt 场景的 MaxCellVoltage 告警全靠复合规则误打误撞兜底）。
            # weight=30: 4.25V→0.357(warning) 4.3V→0.714(critical) 4.35V→1.0。
            rule_engine.add_rule(
                ThresholdRule("MaxCellVoltage", upper=4.2, severity_weight=30.0)
            )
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

    def enable_soc_estimation(
        self,
        rated_capacity_ah: float = 100.0,
        min_interval_sec: float = 5.0,
        link_soh: bool = True,
        cell_resistance_mohm: float = 1.0,
        initial_soc: float | None = None,
        discharge_negative: bool = True,
        disagreement_threshold_pct: float = 10.0,
    ) -> None:
        """启用 SOC 荷电状态估计 (v1.1-④)

        安时积分 + OCV-SOC 查表用标量 EKF 融合，有效容量按 SOH×温度修正。
        与 SOH(v1.1-③) 可叠加：link_soh=True 时 SOC 惰性读取 SOH 估计器的
        最新 soh 值修正有效容量（SOH 还没估出来时自动回退 1.0，不阻塞冷启动）。

        从 BMS_VOLTAGE_01 帧取 PackCurrent/MaxCellVoltage/MinCellVoltage（同帧），
        从 BMS_STATUS_01 取 SOC_Display（仅偏差监控，不融合），从 BMS_TEMP_01
        取 BatteryTemp（缓存做容量温度修正）。结果:
        - 每 min_interval_sec 发布一条 {prefix}/soc 快照
        - 估计值与 SOC_Display 持续偏差 → soc_disagreement 告警（warning，instant）

        Args:
            rated_capacity_ah: 额定容量 Ah（满新电池），默认 100
            min_interval_sec: SOC 快照发布最小间隔秒（默认 5s，快变量但已滤波）
            link_soh: 是否用 SOH 修正有效容量（默认 True）
            cell_resistance_mohm: 单体直流内阻 mΩ，用于端电压→OCV 的 IR 修正
            initial_soc: 初始 SOC %；None=冷启动等首次 OCV/Display 观测
            discharge_negative: True=负电流为放电（项目 DBC 夹具约定）
            disagreement_threshold_pct: 估计与自报 SOC 偏差告警阈值 %
        """
        from anomaly_detection.soc_estimator import SocEstimator

        self._soc_estimator = SocEstimator(
            rated_capacity_ah=rated_capacity_ah,
            initial_soc=initial_soc,
            cell_resistance_mohm=cell_resistance_mohm,
            soh_provider=self._current_soh if link_soh else None,
            discharge_negative=discharge_negative,
            disagreement_threshold_pct=disagreement_threshold_pct,
        )
        self._soc_min_interval_sec = min_interval_sec
        self._soc_last_publish = None
        self._soc_last_temp = None

    def _current_soh(self) -> float | None:
        """惰性回调：供 SocEstimator 读取当前 SOH（未启用/未估出时 None）。"""
        est = self._soh_estimator
        return est.soh if est is not None else None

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
        # timestamp=0.0（虚拟时钟首帧）是合法值，不能用 `or` 判真值：
        # 否则首帧被换成墙钟（远大于后续 0.1, 0.2...），SOC 估计积分永远
        # dt<0 走 out_of_order 分支被冻结，健康工况也会误报 soc_disagreement
        ts = timestamp if timestamp is not None else time.time()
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

        # v1.1-④: SOC 荷电状态估计（独立开关；观察 BMS 电压/电流/SOC 帧）
        if self._soc_estimator is not None:
            self._feed_soc_estimator(signals, ts)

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

    def _feed_soc_estimator(self, signals: dict, ts: float) -> None:
        """把一帧 BMS 信号喂给 SOC 估计器，并按节流发布快照。

        信号跨帧到达：PackCurrent/MaxCellVoltage/MinCellVoltage 同在
        BMS_VOLTAGE_01，SOC_Display 在 BMS_STATUS_01，BatteryTemp 在
        BMS_TEMP_01。温度是慢变量，跨帧缓存最近值做容量修正即可。
        """
        est = self._soc_estimator
        if est is None:
            return
        if "BatteryTemp" in signals:
            self._soc_last_temp = signals["BatteryTemp"].get("value")
        temp = self._soc_last_temp

        current = None
        if "PackCurrent" in signals:
            current = signals["PackCurrent"].get("value")
            est.observe_current(current, ts, temp_c=temp)

        vmax = signals.get("MaxCellVoltage", {}).get("value")
        vmin = signals.get("MinCellVoltage", {}).get("value")
        if vmax is not None and vmin is not None:
            est.observe_cell_voltage(
                (vmax + vmin) / 2.0, ts, current_a=(current or 0.0), temp_c=temp
            )
        elif vmax is not None:
            est.observe_cell_voltage(vmax, ts, current_a=(current or 0.0), temp_c=temp)

        if "SOC_Display" in signals:
            est.observe_display_soc(signals["SOC_Display"].get("value"), ts)

        self._maybe_publish_soc(ts)

    def _maybe_publish_soc(self, ts: float) -> None:
        """按 min_interval_sec 节流发布 SOC 快照；偏差告警即时消费。"""
        est = self._soc_estimator
        if est is None or not est.initialized:
            return
        due = (
            self._soc_last_publish is None
            or (ts - self._soc_last_publish) >= self._soc_min_interval_sec
        )
        if due:
            snap = est.estimate(ts)
            if snap is not None:
                self.publisher.publish_soc(
                    soc=snap.soc,
                    sigma=round(est.sigma, 3),
                    soc_ocv=snap.soc_ocv,
                    soc_display=snap.soc_display,
                    soh_used=snap.soh_used,
                    kalman_gain=snap.kalman_gain,
                    timestamp=ts,
                )
                self._soc_last_publish = ts
        alert = est.take_disagreement_alert()
        if alert is not None:
            self.publisher.publish_alert(
                alert_type="soc_disagreement",
                details=alert,
                severity="warning",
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
        if self._soc_estimator is not None:
            result["soc"] = self._soc_estimator.stats
        return result

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.stop()
        return False
