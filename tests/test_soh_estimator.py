"""v1.1-③ SOH 健康度评估测试

覆盖:
- capacity_retention_from_cycles 容量衰减模型（纯函数，线性衰减到 EOL 后钳位）
- ResistanceTracker 内阻拟合（最小二乘 V=b+m·I → R=-m，含准入门槛与窗口驱逐）
- SohEstimator 子项打分 / 权重重归一化 / EMA / 节流 / to_alert 映射
- PipelineOrchestrator 端到端接线（InProcessBroker 异步派发，轮询等待）
"""

from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from anomaly_detection.soh_estimator import (  # noqa: E402
    SOH_GRADES,
    ResistanceTracker,
    SohBaseline,
    SohEstimator,
    SohScore,
    capacity_retention_from_cycles,
)
from data_pipeline.mqtt_bridge import InProcessBroker, MqttSubscriber  # noqa: E402
from data_pipeline.pipeline_orchestrator import PipelineOrchestrator  # noqa: E402
from data_pipeline.time_series_store import TimeSeriesStore  # noqa: E402


def wait_until(pred, timeout: float = 3.0, interval: float = 0.02) -> bool:
    """InProcessBroker 异步派发，断言前轮询等待条件成立"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if pred():
            return True
        time.sleep(interval)
    return bool(pred())


class TestCapacityModel(unittest.TestCase):
    """容量衰减模型: retention = 1 - (1-eol) * min(1, cycles/rated)"""

    def test_zero_cycles_full_retention(self):
        self.assertEqual(capacity_retention_from_cycles(0), 1.0)

    def test_half_life_linear(self):
        self.assertAlmostEqual(capacity_retention_from_cycles(1000), 0.9)

    def test_eol_at_rated_cycles(self):
        self.assertAlmostEqual(capacity_retention_from_cycles(2000), 0.8)

    def test_clamps_beyond_rated(self):
        self.assertAlmostEqual(capacity_retention_from_cycles(5000), 0.8)

    def test_custom_params(self):
        got = capacity_retention_from_cycles(500, rated_cycles=1000, eol_retention=0.7)
        self.assertAlmostEqual(got, 0.85)

    def test_validation_errors(self):
        with self.assertRaises(ValueError):
            capacity_retention_from_cycles(-1)
        with self.assertRaises(ValueError):
            capacity_retention_from_cycles(10, rated_cycles=0)
        with self.assertRaises(ValueError):
            capacity_retention_from_cycles(10, eol_retention=0.0)
        with self.assertRaises(ValueError):
            capacity_retention_from_cycles(10, eol_retention=1.5)


class TestResistanceTracker(unittest.TestCase):
    """内阻 = 最小二乘 V=b+m·I 的 -slope×1000 (mΩ)"""

    def _feed_synthetic(self, tr: ResistanceTracker, resistance_ohm=0.15, currents=None):
        currents = currents if currents is not None else list(range(-100, 101, 20))
        for i in currents:
            tr.observe(400.0 - resistance_ohm * i, float(i), timestamp=0.0)

    def test_least_squares_fit_exact(self):
        tr = ResistanceTracker()
        self._feed_synthetic(tr)  # 11 点，span 200
        self.assertAlmostEqual(tr.estimate(), 150.0, places=1)

    def test_charging_current_also_fits(self):
        tr = ResistanceTracker()
        self._feed_synthetic(tr, currents=[-100, -80, -60, -40, -20, -10, -5, -3])
        self.assertAlmostEqual(tr.estimate(), 150.0, places=1)

    def test_small_current_gated(self):
        tr = ResistanceTracker(min_abs_current=2.0)
        for k in range(20):
            self.assertFalse(tr.observe(400.0, 1.5, timestamp=float(k)))
        self.assertEqual(tr.sample_count, 0)
        self.assertIsNone(tr.estimate())

    def test_insufficient_samples(self):
        tr = ResistanceTracker(min_samples=8)
        self._feed_synthetic(tr, currents=[-100, -60, -20, 20, 60, 100, 140])  # 7 点
        self.assertIsNone(tr.estimate())

    def test_insufficient_current_span(self):
        tr = ResistanceTracker(min_current_span=10.0)
        for i in [-4.5, -2.0, 0.0, 2.0, 4.5, -3.0, 3.0, -1.0, 1.0]:  # span 9 < 10
            tr.observe(400.0 - 0.15 * i, i)
        self.assertLess(tr.current_span, 10.0)
        self.assertIsNone(tr.estimate())

    def test_constant_current_unfittable(self):
        tr = ResistanceTracker()
        for _ in range(10):
            tr.observe(385.0, 50.0)  # span=0，先被跨度门槛拦住（sxx=0 是第二道闸）
        self.assertIsNone(tr.estimate())

    def test_window_eviction(self):
        tr = ResistanceTracker(min_samples=4, window_size=5)
        self._feed_synthetic(tr, currents=list(range(-100, 101, 25)))  # 9 点
        self.assertEqual(tr.sample_count, 5)

    def test_reset(self):
        tr = ResistanceTracker()
        self._feed_synthetic(tr)
        self.assertIsNotNone(tr.estimate())
        tr.reset()
        self.assertEqual(tr.sample_count, 0)
        self.assertIsNone(tr.estimate())

    def test_validation_errors(self):
        with self.assertRaises(ValueError):
            ResistanceTracker(min_samples=1)
        with self.assertRaises(ValueError):
            ResistanceTracker(min_current_span=0.0)
        with self.assertRaises(ValueError):
            ResistanceTracker(window_size=1)  # < min_samples=8
        with self.assertRaises(ValueError):
            ResistanceTracker(min_abs_current=-1.0)


class TestSohEstimatorValidation(unittest.TestCase):
    def test_unknown_weight_key(self):
        with self.assertRaises(ValueError):
            SohEstimator(weights={"bogus": 1.0})

    def test_negative_weight(self):
        with self.assertRaises(ValueError):
            SohEstimator(weights={"cycles": -1.0})

    def test_zero_total_weight(self):
        with self.assertRaises(ValueError):
            SohEstimator(weights={"cycles": 0.0})

    def test_bad_ema_alpha(self):
        with self.assertRaises(ValueError):
            SohEstimator(ema_alpha=0.0)
        with self.assertRaises(ValueError):
            SohEstimator(ema_alpha=1.5)

    def test_bad_interval(self):
        with self.assertRaises(ValueError):
            SohEstimator(min_interval_sec=-1.0)

    def test_baseline_validation(self):
        with self.assertRaises(ValueError):
            SohBaseline(resistance_max_ratio=1.0)  # 必须 > 1
        with self.assertRaises(ValueError):
            SohBaseline(cell_spread_healthy=0.2, cell_spread_failed=0.1)
        with self.assertRaises(ValueError):
            SohBaseline(insulation_healthy_kohm=100.0, insulation_failed_kohm=500.0)


class TestSohEstimatorScoring(unittest.TestCase):
    """子项打分、权重重归一化、EMA、节流、告警映射"""

    def _observe_full(self, est: SohEstimator, ts: float, **kw):
        vals = {
            "PackVoltage": 400.0,
            "PackCurrent": 50.0,
            "MaxCellVoltage": 3.85,
            "MinCellVoltage": 3.84,
            "MaxBatteryTemp": 27.0,
            "MinBatteryTemp": 26.0,
            "InsulationResistance": 20000.0,
            "BatteryCycleCount": 50.0,
        }
        vals.update(kw)
        for name, v in vals.items():
            est.observe(name, v, ts)

    def _feed_aged(self, est: SohEstimator, n: int = 8):
        """270mΩ 内阻 + 1600 循环 + 压差 0.07V + 温差 5°C + 绝缘 1200kΩ"""
        for k in range(n):
            i = 10.0 + k * 10.0
            ts = 100.0 + k
            est.observe("PackVoltage", 380.0 - 0.27 * i, ts)
            est.observe("PackCurrent", i, ts)
            est.observe("MaxCellVoltage", 3.85, ts)
            est.observe("MinCellVoltage", 3.78, ts)
            est.observe("MaxBatteryTemp", 30.0, ts)
            est.observe("MinBatteryTemp", 25.0, ts)
            est.observe("InsulationResistance", 1200.0, ts)
            est.observe("BatteryCycleCount", 1600.0, ts)

    def test_grade_table_order(self):
        names = [grade for _, grade in SOH_GRADES]
        self.assertEqual(names, ["healthy", "attention", "degraded", "replace"])
        thresholds = [th for th, _ in SOH_GRADES]
        self.assertEqual(thresholds, sorted(thresholds, reverse=True))

    def test_all_missing_returns_none(self):
        est = SohEstimator(min_interval_sec=0.0)
        self.assertIsNone(est.evaluate(100.0))
        self.assertIsNone(est.maybe_evaluate(100.0))

    def test_unknown_signal_ignored(self):
        est = SohEstimator(min_interval_sec=0.0)
        est.observe("SomeRandomSignal", 1.0, 100.0)
        self.assertEqual(est.stats["signals_seen"], [])
        self.assertIsNone(est.evaluate(100.0))

    def test_healthy_single_frame(self):
        est = SohEstimator(min_interval_sec=0.0)
        self._observe_full(est, 100.0)
        score = est.evaluate(100.0)
        self.assertIsInstance(score, SohScore)
        self.assertGreater(score.soh, 0.95)
        self.assertEqual(score.grade, "healthy")
        # 单帧配不出内阻拟合（样本不足），resistance 子项缺席
        self.assertNotIn("resistance", score.components)

    def test_aged_case_replace(self):
        est = SohEstimator(min_interval_sec=0.0)
        self._feed_aged(est)
        score = est.evaluate(110.0)
        self.assertEqual(score.grade, "replace")
        self.assertLess(score.soh, 0.7)
        # 270mΩ / 基线 150mΩ = ratio 1.8，(2.0-1.8)/(2.0-1.0) = 0.2
        self.assertAlmostEqual(score.components["resistance"], 0.2, places=2)
        self.assertAlmostEqual(score.components["cycles"], 0.84, places=2)
        self.assertEqual(
            set(score.components),
            {"resistance", "cycles", "cell_consistency", "temp_consistency", "insulation"},
        )

    def test_insulation_zero_scores_zero(self):
        est = SohEstimator(min_interval_sec=0.0)
        est.observe("InsulationResistance", 0.0, 100.0)
        score = est.evaluate(100.0)
        self.assertEqual(score.components["insulation"], 0.0)

    def test_partial_features_renormalize(self):
        est = SohEstimator(min_interval_sec=0.0)
        est.observe("BatteryCycleCount", 1000.0, 100.0)
        est.observe("InsulationResistance", 5000.0, 100.0)
        score = est.evaluate(100.0)
        self.assertEqual(set(score.weights_used), {"cycles", "insulation"})
        self.assertAlmostEqual(sum(score.weights_used.values()), 1.0, places=6)

    def test_custom_baseline(self):
        bl = SohBaseline(internal_resistance_mohm=300.0, resistance_max_ratio=1.5)
        est = SohEstimator(baseline=bl, min_interval_sec=0.0)
        for k in range(8):  # 300mΩ = 0.30Ω
            i = 10.0 + k * 10.0
            ts = 100.0 + k
            est.observe("PackVoltage", 380.0 - 0.30 * i, ts)
            est.observe("PackCurrent", i, ts)
        score = est.evaluate(110.0)
        self.assertAlmostEqual(score.components["resistance"], 1.0, places=2)

    def test_ema_smoothing(self):
        est = SohEstimator(min_interval_sec=0.0, ema_alpha=0.3)
        est.observe("BatteryCycleCount", 0.0, 100.0)
        first = est.evaluate(100.0)
        self.assertAlmostEqual(first.soh, first.raw_soh)  # 首次直赋
        est.observe("BatteryCycleCount", 2000.0, 101.0)
        second = est.evaluate(101.0)
        self.assertAlmostEqual(second.soh, 0.3 * second.raw_soh + 0.7 * first.soh, places=6)

    def test_min_interval_throttle(self):
        est = SohEstimator(min_interval_sec=60.0)
        est.observe("BatteryCycleCount", 100.0, 1000.0)
        self.assertIsNotNone(est.maybe_evaluate(1000.0))  # 首次即评
        self.assertIsNone(est.maybe_evaluate(1020.0))  # 距上次 20s < 60s
        self.assertIsNotNone(est.maybe_evaluate(1060.0))  # 距上次 60s 放行

    def test_to_alert_mapping(self):
        est = SohEstimator(min_interval_sec=0.0)
        self._feed_aged(est)
        score = est.evaluate(110.0)
        alert = est.to_alert(score)
        self.assertIsNotNone(alert)
        severity, details = alert
        self.assertEqual(severity, "critical")  # replace → critical
        self.assertEqual(details["grade"], "replace")
        self.assertEqual(set(details), {"soh", "grade", "components", "reasons"})

    def test_to_alert_degraded_warning(self):
        est = SohEstimator()
        fake = SohScore(
            soh=0.75, grade="degraded", timestamp=0.0,
            components={}, weights_used={}, reasons=["x"], raw_soh=0.75,
        )
        severity, _ = est.to_alert(fake)
        self.assertEqual(severity, "warning")

    def test_to_alert_healthy_none(self):
        est = SohEstimator(min_interval_sec=0.0)
        self._observe_full(est, 100.0)
        score = est.evaluate(100.0)
        self.assertIsNone(est.to_alert(score))

    def test_same_frame_pairing_only(self):
        """跨帧的 V/I（时间戳不同）不得进 tracker，防止错配污染拟合"""
        est = SohEstimator(min_interval_sec=0.0)
        for k in range(10):
            est.observe("PackVoltage", 380.0 - 0.15 * (10 + k * 10), 100.0 + k)
            est.observe("PackCurrent", float(10 + k * 10), 999.0 + k)  # 时间戳错开
        self.assertEqual(est.stats["resistance_samples"], 0)
        est.observe("BatteryCycleCount", 100.0, 110.0)  # 补一个子项，否则 components 全空
        score = est.evaluate(110.0)
        self.assertIsNotNone(score)
        self.assertNotIn("resistance", score.components)

    def test_stats_and_reset(self):
        est = SohEstimator(min_interval_sec=0.0)
        self._observe_full(est, 100.0)
        est.evaluate(100.0)
        stats = est.stats
        self.assertEqual(stats["evaluations"], 1)
        self.assertEqual(len(stats["signals_seen"]), 8)
        self.assertEqual(stats["grade"], "healthy")
        est.reset()
        self.assertEqual(est.stats["evaluations"], 0)
        self.assertIsNone(est.soh)
        self.assertIsNone(est.grade)
        self.assertIsNone(est.last_score)


class TestOrchestratorSohIntegration(unittest.TestCase):
    """端到端: on_decoded_frame → SOH 评估 → {prefix}/soh 快照 + 退化告警落库"""

    def setUp(self):
        self.broker = InProcessBroker()
        self.store = TimeSeriesStore(":memory:")
        self.pipeline = PipelineOrchestrator(
            broker=self.broker, store=self.store, vehicle_id="veh_soh"
        )
        self.pipeline.start()
        self.addCleanup(self.pipeline.stop)
        self.snapshots: list = []
        sub = MqttSubscriber(
            self.broker, "vehicle/veh_soh/soh", lambda m: self.snapshots.append(m.payload)
        )
        sub.start()  # MqttSubscriber 只有 start()，随 broker 一起丢弃即可

    def _feed_frames(self, healthy: bool, n: int = 8):
        for k in range(n):
            i = 10.0 + k * 10.0
            ts = 2000.0 + k
            if healthy:
                pack_v, max_cell, min_cell = 400.0 - 0.15 * i, 3.85, 3.84
                max_t, min_t, ins, cyc = 27.0, 26.0, 20000.0, 50.0
            else:
                pack_v, max_cell, min_cell = 380.0 - 0.27 * i, 3.85, 3.78
                max_t, min_t, ins, cyc = 30.0, 25.0, 1200.0, 1600.0
            self.pipeline.on_decoded_frame("BMS_VOLTAGE_01", {
                "PackVoltage": {"value": pack_v, "unit": "V", "raw": 0},
                "PackCurrent": {"value": i, "unit": "A", "raw": 0},
            }, timestamp=ts)
            self.pipeline.on_decoded_frame("BMS_STATUS_01", {
                "MaxCellVoltage": {"value": max_cell, "unit": "V", "raw": 0},
                "MinCellVoltage": {"value": min_cell, "unit": "V", "raw": 0},
                "InsulationResistance": {"value": ins, "unit": "kohm", "raw": 0},
                "BatteryCycleCount": {"value": cyc, "unit": "", "raw": 0},
            }, timestamp=ts)
            self.pipeline.on_decoded_frame("BMS_TEMP_01", {
                "MaxBatteryTemp": {"value": max_t, "unit": "C", "raw": 0},
                "MinBatteryTemp": {"value": min_t, "unit": "C", "raw": 0},
            }, timestamp=ts)

    def _soh_alerts(self):
        return [
            h for h in self.store.get_alert_history() if h["alert_type"] == "soh_degradation"
        ]

    def test_disabled_by_default(self):
        self._feed_frames(healthy=False)
        self.assertFalse(wait_until(lambda: len(self.snapshots) > 0, timeout=0.5))
        self.assertEqual(self.snapshots, [])
        self.assertNotIn("soh", self.pipeline.stats)
        self.assertEqual(self._soh_alerts(), [])

    def test_aged_snapshot_published(self):
        self.pipeline.enable_soh_estimation(min_interval_sec=0.0)
        self._feed_frames(healthy=False)
        self.assertTrue(wait_until(lambda: len(self.snapshots) >= 1))
        payload = self.snapshots[-1]
        self.assertEqual(
            set(payload), {"timestamp", "vehicle_id", "soh", "grade", "components", "reasons"}
        )
        self.assertEqual(payload["vehicle_id"], "veh_soh")
        self.assertEqual(payload["grade"], "replace")
        self.assertLess(payload["soh"], 0.7)

    def test_aged_alert_persisted(self):
        self.pipeline.enable_soh_estimation(min_interval_sec=0.0)
        self._feed_frames(healthy=False)
        self.assertTrue(wait_until(lambda: len(self._soh_alerts()) >= 1))
        alerts = self._soh_alerts()
        self.assertEqual({a["severity"] for a in alerts}, {"critical"})
        details = alerts[-1]["details"]
        self.assertIn("soh", details)
        self.assertEqual(details["grade"], "replace")

    def test_healthy_no_alert(self):
        self.pipeline.enable_soh_estimation(min_interval_sec=0.0)
        self._feed_frames(healthy=True)
        self.assertTrue(wait_until(lambda: len(self.snapshots) >= 1))
        self.assertEqual(self.snapshots[-1]["grade"], "healthy")
        self.assertFalse(wait_until(lambda: len(self._soh_alerts()) > 0, timeout=0.5))
        self.assertEqual(self._soh_alerts(), [])

    def test_stats_soh_section(self):
        self.pipeline.enable_soh_estimation(min_interval_sec=0.0)
        self._feed_frames(healthy=False)
        self.assertTrue(wait_until(lambda: "soh" in self.pipeline.stats))
        self.assertTrue(wait_until(lambda: self.pipeline.stats["soh"]["evaluations"] >= 1))
        soh_stats = self.pipeline.stats["soh"]
        self.assertEqual(soh_stats["grade"], "replace")
        self.assertGreaterEqual(soh_stats["resistance_samples"], 8)
        self.assertEqual(len(soh_stats["signals_seen"]), 8)

    def test_min_interval_respected(self):
        # 默认 60s 节流: 24 次帧评估只放行 1 次（帧时间戳间隔 1s）
        self.pipeline.enable_soh_estimation()
        self._feed_frames(healthy=False)
        self.assertTrue(wait_until(lambda: len(self.snapshots) >= 1))
        time.sleep(0.3)
        self.assertLessEqual(len(self.snapshots), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
