"""v1.1-④ SOC 荷电状态估计测试

覆盖:
- OcvLookup 双向插值查表（边界 clamp / 超范围拒绝 / 单调性校验）
- temperature_capacity_factor 温度-容量因子
- SocEstimator 构造校验
- 安时积分预测步（放电/充电/符号翻转/clamp/断档/乱序/dt=0）
- OCV 观测 EKF 更新（冷启动 / IR 修正 / 超范围拒绝 / 方差收敛 / 大电流膨胀）
- SOH×温度 有效容量联动
- SOC_Display 独立性（不融合）+ 偏差监控 + disagreement 告警
- EKF 漂移抑制（对比纯库仑积分，注入电流传感器偏差）
- PipelineOrchestrator 端到端接线（InProcessBroker 异步派发，轮询等待）
"""

from __future__ import annotations

import math
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from anomaly_detection.soc_estimator import (  # noqa: E402
    OCV_SOC_CURVE,
    OcvLookup,
    SocEstimator,
    temperature_capacity_factor,
)
from data_pipeline.mqtt_bridge import InProcessBroker, MqttSubscriber  # noqa: E402
from data_pipeline.pipeline_orchestrator import PipelineOrchestrator  # noqa: E402
from data_pipeline.time_series_store import TimeSeriesStore  # noqa: E402


def wait_until(pred, timeout: float = 3.0, interval: float = 0.02) -> bool:
    """InProcessBroker 异步派发，断言前轮询等待条件成立。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if pred():
            return True
        time.sleep(interval)
    return bool(pred())


class TestOcvLookup(unittest.TestCase):
    """OCV-SOC 双向线性插值查表。"""

    def setUp(self):
        self.ocv = OcvLookup()

    def test_exact_knot_points(self):
        self.assertAlmostEqual(self.ocv.soc_from_ocv(3.80), 50.0, places=6)
        self.assertAlmostEqual(self.ocv.soc_from_ocv(3.75), 40.0, places=6)
        self.assertAlmostEqual(self.ocv.soc_from_ocv(4.20), 100.0, places=6)
        self.assertAlmostEqual(self.ocv.soc_from_ocv(3.00), 0.0, places=6)

    def test_interpolation_midpoint(self):
        # 3.775 是 3.75(40%) 与 3.80(50%) 的中点
        self.assertAlmostEqual(self.ocv.soc_from_ocv(3.775), 45.0, places=6)

    def test_out_of_range_returns_none(self):
        self.assertIsNone(self.ocv.soc_from_ocv(2.90))  # 低于 3.00
        self.assertIsNone(self.ocv.soc_from_ocv(4.30))  # 高于 4.20

    def test_boundary_inclusive(self):
        self.assertAlmostEqual(self.ocv.soc_from_ocv(3.00), 0.0, places=6)
        self.assertAlmostEqual(self.ocv.soc_from_ocv(4.20), 100.0, places=6)

    def test_reverse_lookup(self):
        self.assertAlmostEqual(self.ocv.ocv_from_soc(50.0), 3.80, places=6)
        self.assertAlmostEqual(self.ocv.ocv_from_soc(0.0), 3.00, places=6)
        self.assertAlmostEqual(self.ocv.ocv_from_soc(100.0), 4.20, places=6)

    def test_reverse_clamps_out_of_range_soc(self):
        self.assertAlmostEqual(self.ocv.ocv_from_soc(-10.0), 3.00, places=6)
        self.assertAlmostEqual(self.ocv.ocv_from_soc(150.0), 4.20, places=6)

    def test_round_trip_consistency(self):
        for soc in (10.0, 35.0, 50.0, 77.0, 95.0):
            v = self.ocv.ocv_from_soc(soc)
            self.assertAlmostEqual(self.ocv.soc_from_ocv(v), soc, places=4)

    def test_voltage_range(self):
        self.assertEqual(self.ocv.voltage_range, (3.00, 4.20))

    def test_custom_curve(self):
        custom = OcvLookup([(3.0, 0.0), (4.0, 100.0)])
        self.assertAlmostEqual(custom.soc_from_ocv(3.5), 50.0, places=6)

    def test_non_monotonic_curve_rejected(self):
        with self.assertRaises(ValueError):
            OcvLookup([(3.0, 0.0), (3.5, 50.0), (3.2, 80.0)])

    def test_too_few_points_rejected(self):
        with self.assertRaises(ValueError):
            OcvLookup([(3.0, 0.0)])

    def test_default_curve_is_module_constant(self):
        self.assertEqual(self.ocv.curve, OCV_SOC_CURVE)


class TestTemperatureFactor(unittest.TestCase):
    """温度-可用容量因子。"""

    def test_known_points(self):
        self.assertAlmostEqual(temperature_capacity_factor(25.0), 1.00, places=6)
        self.assertAlmostEqual(temperature_capacity_factor(0.0), 0.90, places=6)
        self.assertAlmostEqual(temperature_capacity_factor(-20.0), 0.75, places=6)

    def test_interpolation(self):
        # 12.5°C 是 0(0.90) 与 25(1.00) 的中点
        self.assertAlmostEqual(temperature_capacity_factor(12.5), 0.95, places=6)

    def test_clamps_outside_curve(self):
        self.assertAlmostEqual(temperature_capacity_factor(-40.0), 0.75, places=6)
        self.assertAlmostEqual(temperature_capacity_factor(60.0), 1.00, places=6)


class TestSocEstimatorValidation(unittest.TestCase):
    """构造参数校验。"""

    def test_rated_capacity_must_be_positive(self):
        with self.assertRaises(ValueError):
            SocEstimator(rated_capacity_ah=0.0)
        with self.assertRaises(ValueError):
            SocEstimator(rated_capacity_ah=-5.0)

    def test_initial_soc_range(self):
        with self.assertRaises(ValueError):
            SocEstimator(rated_capacity_ah=100.0, initial_soc=101.0)
        with self.assertRaises(ValueError):
            SocEstimator(rated_capacity_ah=100.0, initial_soc=-1.0)

    def test_positive_variance_params(self):
        for kw in (
            {"initial_variance": 0.0},
            {"process_noise_per_sec": 0.0},
            {"ocv_measurement_variance": -1.0},
            {"max_step_sec": 0.0},
            {"gap_variance": 0.0},
        ):
            with self.assertRaises(ValueError):
                SocEstimator(rated_capacity_ah=100.0, **kw)

    def test_load_inflation_at_least_one(self):
        with self.assertRaises(ValueError):
            SocEstimator(rated_capacity_ah=100.0, load_variance_inflation=0.5)

    def test_non_negative_resistance_and_quiet(self):
        with self.assertRaises(ValueError):
            SocEstimator(rated_capacity_ah=100.0, cell_resistance_mohm=-1.0)
        with self.assertRaises(ValueError):
            SocEstimator(rated_capacity_ah=100.0, quiet_current_a=-1.0)

    def test_disagreement_threshold_range(self):
        with self.assertRaises(ValueError):
            SocEstimator(rated_capacity_ah=100.0, disagreement_threshold_pct=0.0)
        with self.assertRaises(ValueError):
            SocEstimator(rated_capacity_ah=100.0, disagreement_threshold_pct=101.0)

    def test_disagreement_frames_at_least_one(self):
        with self.assertRaises(ValueError):
            SocEstimator(rated_capacity_ah=100.0, disagreement_frames=0)


class TestCoulombCounting(unittest.TestCase):
    """安时积分预测步。"""

    def test_uninitialized_sets_timestamp_only(self):
        est = SocEstimator(rated_capacity_ah=100.0)  # 冷启动，无 initial_soc
        self.assertFalse(est.observe_current(-30.0, 0.0))
        self.assertIsNone(est.soc)
        self.assertFalse(est.initialized)

    def test_first_step_after_initial_returns_false(self):
        est = SocEstimator(rated_capacity_ah=100.0, initial_soc=50.0)
        # _last_ts 为 None，第一步只锚定时钟不积分
        self.assertFalse(est.observe_current(-100.0, 0.0))
        self.assertAlmostEqual(est.soc, 50.0, places=6)

    def test_discharge_lowers_soc(self):
        est = SocEstimator(
            rated_capacity_ah=100.0, initial_soc=50.0, max_step_sec=1000.0
        )
        est.observe_current(-100.0, 0.0)
        # -100A × 360s / 100Ah = -10%
        self.assertTrue(est.observe_current(-100.0, 360.0))
        self.assertAlmostEqual(est.soc, 40.0, places=4)

    def test_charge_raises_soc(self):
        est = SocEstimator(
            rated_capacity_ah=100.0, initial_soc=50.0, max_step_sec=1000.0
        )
        est.observe_current(100.0, 0.0)
        self.assertTrue(est.observe_current(100.0, 360.0))
        self.assertAlmostEqual(est.soc, 60.0, places=4)

    def test_sign_flip_convention(self):
        # discharge_negative=False: 正电流为放电，负电流为充电
        est = SocEstimator(
            rated_capacity_ah=100.0,
            initial_soc=50.0,
            discharge_negative=False,
            max_step_sec=1000.0,
        )
        est.observe_current(-100.0, 0.0)
        est.observe_current(-100.0, 360.0)
        # 负电流在此约定下是充电 → SOC 升
        self.assertAlmostEqual(est.soc, 60.0, places=4)

    def test_clamp_at_zero(self):
        est = SocEstimator(
            rated_capacity_ah=100.0, initial_soc=5.0, max_step_sec=10000.0
        )
        est.observe_current(-100.0, 0.0)
        est.observe_current(-100.0, 3600.0)  # 试图 -100%
        self.assertAlmostEqual(est.soc, 0.0, places=6)
        self.assertEqual(est.stats["clamped_steps"], 1)

    def test_clamp_at_hundred(self):
        est = SocEstimator(
            rated_capacity_ah=100.0, initial_soc=95.0, max_step_sec=10000.0
        )
        est.observe_current(100.0, 0.0)
        est.observe_current(100.0, 3600.0)
        self.assertAlmostEqual(est.soc, 100.0, places=6)
        self.assertEqual(est.stats["clamped_steps"], 1)

    def test_gap_skips_integration(self):
        est = SocEstimator(rated_capacity_ah=100.0, initial_soc=50.0)
        est.observe_current(-30.0, 0.0)
        # dt=1000 > max_step_sec=300 → 断档
        self.assertFalse(est.observe_current(-30.0, 1000.0))
        self.assertAlmostEqual(est.soc, 50.0, places=6)  # 未积分
        self.assertEqual(est.stats["gaps"], 1)
        self.assertGreaterEqual(est.variance, 25.0)  # 方差膨胀到 gap_variance

    def test_out_of_order_ignored(self):
        est = SocEstimator(rated_capacity_ah=100.0, initial_soc=50.0)
        est.observe_current(-30.0, 100.0)
        self.assertFalse(est.observe_current(-30.0, 50.0))  # dt<0
        self.assertEqual(est.stats["out_of_order"], 1)
        self.assertAlmostEqual(est.soc, 50.0, places=6)

    def test_zero_dt_no_integration(self):
        est = SocEstimator(rated_capacity_ah=100.0, initial_soc=50.0)
        est.observe_current(-30.0, 100.0)
        self.assertFalse(est.observe_current(-30.0, 100.0))  # dt==0
        self.assertEqual(est.stats["coulomb_steps"], 0)

    def test_variance_grows_with_integration(self):
        est = SocEstimator(
            rated_capacity_ah=100.0, initial_soc=50.0, process_noise_per_sec=1e-3
        )
        v0 = est.variance
        est.observe_current(-30.0, 0.0)
        est.observe_current(-30.0, 100.0)
        self.assertGreater(est.variance, v0)


class TestEkfFusion(unittest.TestCase):
    """OCV 观测 EKF 更新。"""

    def test_ocv_cold_start(self):
        est = SocEstimator(rated_capacity_ah=100.0)
        self.assertTrue(est.observe_cell_voltage(3.80, 0.0, current_a=0.0))
        self.assertAlmostEqual(est.soc, 50.0, places=4)
        self.assertEqual(est.stats["initialized_by"], "ocv")
        self.assertAlmostEqual(est.variance, 25.0, places=4)  # initial_variance

    def test_ir_correction_raises_ocv_estimate(self):
        est = SocEstimator(
            rated_capacity_ah=100.0, cell_resistance_mohm=1.0
        )
        # 放电 -30A，端电压 3.80；OCV = 3.80 - (-30)(0.001) = 3.83 → ~56%
        est.observe_cell_voltage(3.80, 0.0, current_a=-30.0)
        self.assertEqual(est.stats["ir_corrections"], 1)
        self.assertGreater(est.soc, 50.0)  # IR 修正把 OCV 抬高

    def test_ocv_out_of_range_rejected(self):
        est = SocEstimator(rated_capacity_ah=100.0, initial_soc=50.0)
        self.assertFalse(est.observe_cell_voltage(2.50, 0.0))  # 过放
        self.assertFalse(est.observe_cell_voltage(4.50, 0.0))  # 过压
        self.assertEqual(est.stats["ocv_rejected"], 2)
        self.assertAlmostEqual(est.soc, 50.0, places=6)  # 未被污染

    def test_repeated_ocv_shrinks_variance(self):
        est = SocEstimator(rated_capacity_ah=100.0)
        est.observe_cell_voltage(3.80, 0.0, current_a=0.0)  # 冷启动 var=25
        sigma0 = est.sigma
        est.observe_cell_voltage(3.80, 1.0, current_a=0.0)  # EKF 更新
        self.assertLess(est.sigma, sigma0)
        self.assertGreater(est.stats["ocv_updates"], 0)

    def test_load_inflates_measurement_variance(self):
        # 大电流下观测方差膨胀 → 增益更小 → 单次更新对方差压缩更少
        quiet = SocEstimator(rated_capacity_ah=100.0, initial_soc=50.0)
        loaded = SocEstimator(rated_capacity_ah=100.0, initial_soc=50.0)
        quiet.observe_cell_voltage(3.85, 1.0, current_a=0.0)    # |I|<quiet
        loaded.observe_cell_voltage(3.85, 1.0, current_a=-50.0)  # |I|>quiet
        # 大电流那次增益更小，方差残留更大
        self.assertGreater(loaded.variance, quiet.variance)

    def test_kalman_gain_recorded(self):
        est = SocEstimator(rated_capacity_ah=100.0, initial_soc=50.0)
        est.observe_cell_voltage(3.85, 1.0, current_a=0.0)
        snap = est.estimate(1.0)
        self.assertIsNotNone(snap)
        self.assertGreater(snap.kalman_gain, 0.0)
        self.assertLess(snap.kalman_gain, 1.0)

    def test_estimate_none_before_init(self):
        est = SocEstimator(rated_capacity_ah=100.0)
        self.assertIsNone(est.estimate(0.0))


class TestSohLinkage(unittest.TestCase):
    """SOH×温度 有效容量联动。"""

    def test_soh_scales_effective_capacity(self):
        # SOH=0.8 → 有效容量 80Ah，同样 -100A×360s 掉得更多
        est = SocEstimator(
            rated_capacity_ah=100.0,
            initial_soc=50.0,
            soh_provider=lambda: 0.8,
            max_step_sec=1000.0,
        )
        est.observe_current(-100.0, 0.0)
        est.observe_current(-100.0, 360.0)
        # delta = -100×360/(80×3600)×100 = -12.5%
        self.assertAlmostEqual(est.soc, 37.5, places=3)
        self.assertAlmostEqual(est.estimate(360.0).soh_used, 0.8, places=6)

    def test_no_soh_uses_rated(self):
        est = SocEstimator(
            rated_capacity_ah=100.0, initial_soc=50.0, max_step_sec=1000.0
        )
        est.observe_current(-100.0, 0.0)
        est.observe_current(-100.0, 360.0)
        self.assertAlmostEqual(est.soc, 40.0, places=4)  # -10%

    def test_temperature_derates_capacity(self):
        # 0°C → 因子 0.90，有效容量 90Ah
        est = SocEstimator(
            rated_capacity_ah=100.0, initial_soc=50.0, max_step_sec=1000.0
        )
        est.observe_current(-100.0, 0.0, temp_c=0.0)
        est.observe_current(-100.0, 360.0, temp_c=0.0)
        # delta = -100×360/(90×3600)×100 = -11.11%
        self.assertAlmostEqual(est.soc, 38.89, places=2)
        self.assertAlmostEqual(est.estimate(360.0).temp_factor, 0.90, places=4)

    def test_soh_none_falls_back_to_one(self):
        est = SocEstimator(
            rated_capacity_ah=100.0,
            initial_soc=50.0,
            soh_provider=lambda: None,
            max_step_sec=1000.0,
        )
        est.observe_current(-100.0, 0.0)
        est.observe_current(-100.0, 360.0)
        self.assertAlmostEqual(est.soc, 40.0, places=4)
        self.assertAlmostEqual(est.estimate(360.0).soh_used, 1.0, places=6)

    def test_soh_out_of_range_ignored(self):
        est = SocEstimator(
            rated_capacity_ah=100.0,
            initial_soc=50.0,
            soh_provider=lambda: 1.5,
            max_step_sec=1000.0,
        )
        est.observe_current(-100.0, 0.0)
        est.observe_current(-100.0, 360.0)
        self.assertAlmostEqual(est.soc, 40.0, places=4)  # 回退 1.0


class TestDisplayIndependence(unittest.TestCase):
    """SOC_Display 不融合 + 偏差监控。"""

    def test_display_does_not_move_fused_soc(self):
        est = SocEstimator(rated_capacity_ah=100.0)
        est.observe_cell_voltage(3.80, 0.0, current_a=0.0)  # 初始化到 50
        before = est.soc
        self.assertFalse(est.observe_display_soc(70.0, 1.0))
        self.assertAlmostEqual(est.soc, before, places=6)  # 未被拉向 70

    def test_display_cold_start_fallback(self):
        est = SocEstimator(rated_capacity_ah=100.0)
        self.assertTrue(est.observe_display_soc(60.0, 0.0))
        self.assertAlmostEqual(est.soc, 60.0, places=6)
        self.assertEqual(est.stats["initialized_by"], "display")

    def test_display_counted_in_stats(self):
        est = SocEstimator(rated_capacity_ah=100.0, initial_soc=50.0)
        est.observe_display_soc(50.0, 0.0)
        est.observe_display_soc(50.0, 1.0)
        self.assertEqual(est.stats["display_observations"], 2)

    def test_disagreement_alert_after_n_frames(self):
        est = SocEstimator(
            rated_capacity_ah=100.0,
            initial_soc=50.0,
            disagreement_threshold_pct=10.0,
            disagreement_frames=5,
        )
        # 偏差 20% > 10%，连续 4 帧还不出告警
        for k in range(4):
            est.observe_display_soc(70.0, float(k))
            self.assertIsNone(est.take_disagreement_alert())
        # 第 5 帧触发
        est.observe_display_soc(70.0, 4.0)
        alert = est.take_disagreement_alert()
        self.assertIsNotNone(alert)
        self.assertEqual(alert["reported_soc"], 70.0)
        self.assertEqual(alert["estimated_soc"], 50.0)
        self.assertEqual(alert["frames"], 5)
        self.assertEqual(est.stats["disagreement_events"], 1)

    def test_disagreement_alert_is_consumable(self):
        est = SocEstimator(
            rated_capacity_ah=100.0,
            initial_soc=50.0,
            disagreement_threshold_pct=10.0,
            disagreement_frames=2,
        )
        est.observe_display_soc(70.0, 0.0)
        est.observe_display_soc(70.0, 1.0)
        self.assertIsNotNone(est.take_disagreement_alert())
        self.assertIsNone(est.take_disagreement_alert())  # 取过即清

    def test_disagreement_run_resets_on_agreement(self):
        est = SocEstimator(
            rated_capacity_ah=100.0,
            initial_soc=50.0,
            disagreement_threshold_pct=10.0,
            disagreement_frames=3,
        )
        est.observe_display_soc(70.0, 0.0)  # run=1
        est.observe_display_soc(70.0, 1.0)  # run=2
        est.observe_display_soc(50.0, 2.0)  # 偏差 0 → run 清零
        self.assertEqual(est.stats["disagreement_run"], 0)
        est.observe_display_soc(70.0, 3.0)  # run=1（重新计）
        self.assertIsNone(est.take_disagreement_alert())

    def test_no_alert_within_threshold(self):
        est = SocEstimator(
            rated_capacity_ah=100.0,
            initial_soc=50.0,
            disagreement_threshold_pct=10.0,
            disagreement_frames=2,
        )
        for k in range(10):
            est.observe_display_soc(55.0, float(k))  # 偏差 5% < 10%
        self.assertIsNone(est.take_disagreement_alert())
        self.assertEqual(est.stats["disagreement_events"], 0)


class TestDriftSuppression(unittest.TestCase):
    """EKF 融合抑制电流传感器偏差导致的库仑积分漂移。"""

    def test_ekf_beats_pure_coulomb_under_sensor_bias(self):
        rated = 100.0
        true_current = -30.0       # 真实放电电流
        measured_current = -28.0   # 传感器少读 2A（系统性偏差）
        dt = 10.0
        duration = 7200.0          # 2 小时
        ocv_every = 600.0          # 每 10 分钟一次 OCV 观测
        ocv = OcvLookup()

        def true_soc(t: float) -> float:
            return 80.0 + true_current * t / (rated * 3600.0) * 100.0

        coulomb = SocEstimator(rated_capacity_ah=rated, initial_soc=80.0)
        ekf = SocEstimator(rated_capacity_ah=rated, initial_soc=80.0)
        coulomb.observe_current(measured_current, 0.0)
        ekf.observe_current(measured_current, 0.0)

        coulomb_sq_err = []
        ekf_sq_err = []
        t = 0.0
        while t < duration - 1e-9:
            t += dt
            coulomb.observe_current(measured_current, t)
            ekf.observe_current(measured_current, t)
            if abs(t % ocv_every) < 1e-6:
                # 用真实 SOC 反查 OCV 电压喂给 EKF（current_a=0 使 IR 修正中性）
                ekf.observe_cell_voltage(ocv.ocv_from_soc(true_soc(t)), t, current_a=0.0)
            coulomb_sq_err.append((coulomb.soc - true_soc(t)) ** 2)
            ekf_sq_err.append((ekf.soc - true_soc(t)) ** 2)

        coulomb_rmse = math.sqrt(sum(coulomb_sq_err) / len(coulomb_sq_err))
        ekf_rmse = math.sqrt(sum(ekf_sq_err) / len(ekf_sq_err))

        # 终点误差：纯库仑被偏差拖偏，EKF 被 OCV 拉回
        coulomb_final_err = abs(coulomb.soc - true_soc(duration))
        ekf_final_err = abs(ekf.soc - true_soc(duration))
        self.assertLess(ekf_final_err, coulomb_final_err)
        self.assertLess(ekf_rmse, coulomb_rmse)
        # EKF 终点应贴近真值（<2%），纯库仑明显偏离（>2%）
        self.assertLess(ekf_final_err, 2.0)
        self.assertGreater(coulomb_final_err, 2.0)


class TestReset(unittest.TestCase):
    """reset 回到冷启动。"""

    def test_reset_clears_state(self):
        est = SocEstimator(rated_capacity_ah=100.0, initial_soc=50.0)
        est.observe_current(-100.0, 0.0)
        est.observe_current(-100.0, 360.0)
        est.observe_display_soc(70.0, 361.0)
        est.reset()
        self.assertIsNone(est.soc)
        self.assertFalse(est.initialized)
        self.assertEqual(est.stats["coulomb_steps"], 0)
        self.assertEqual(est.stats["display_observations"], 0)

    def test_reset_with_initial_soc(self):
        est = SocEstimator(rated_capacity_ah=100.0)
        est.observe_cell_voltage(3.80, 0.0)
        est.reset(initial_soc=30.0)
        self.assertAlmostEqual(est.soc, 30.0, places=6)
        self.assertEqual(est.stats["initialized_by"], "initial")


class TestOrchestratorSocIntegration(unittest.TestCase):
    """端到端: on_decoded_frame → SOC 估计 → {prefix}/soc 快照 + 偏差告警落库。"""

    def setUp(self):
        self.broker = InProcessBroker()
        self.store = TimeSeriesStore(":memory:")
        self.pipeline = PipelineOrchestrator(
            broker=self.broker, store=self.store, vehicle_id="veh_soc"
        )
        self.pipeline.start()
        self.addCleanup(self.pipeline.stop)
        self.snapshots: list = []
        sub = MqttSubscriber(
            self.broker, "vehicle/veh_soc/soc", lambda m: self.snapshots.append(m.payload)
        )
        sub.start()

    def _feed_voltage_frame(self, ts: float, current: float, cell_v: float):
        self.pipeline.on_decoded_frame("BMS_VOLTAGE_01", {
            "PackVoltage": {"value": cell_v * 100, "unit": "V", "raw": 0},
            "PackCurrent": {"value": current, "unit": "A", "raw": 0},
            "MaxCellVoltage": {"value": cell_v, "unit": "V", "raw": 0},
            "MinCellVoltage": {"value": cell_v - 0.005, "unit": "V", "raw": 0},
        }, timestamp=ts)

    def _feed_temp_frame(self, ts: float, temp: float):
        self.pipeline.on_decoded_frame("BMS_TEMP_01", {
            "BatteryTemp": {"value": temp, "unit": "C", "raw": 0},
        }, timestamp=ts)

    def _feed_display_frame(self, ts: float, disp: float):
        self.pipeline.on_decoded_frame("BMS_STATUS_01", {
            "SOC_Display": {"value": disp, "unit": "%", "raw": 0},
        }, timestamp=ts)

    def _soc_alerts(self):
        return [
            h for h in self.store.get_alert_history()
            if h["alert_type"] == "soc_disagreement"
        ]

    def test_disabled_by_default(self):
        for k in range(5):
            self._feed_voltage_frame(1000.0 + k * 10.0, -30.0, 3.80)
        time.sleep(0.3)
        self.assertEqual(self.snapshots, [])
        self.assertNotIn("soc", self.pipeline.stats)

    def test_snapshot_published_with_full_payload(self):
        self.pipeline.enable_soc_estimation(
            rated_capacity_ah=100.0, min_interval_sec=0.0, link_soh=False
        )
        # 电流 0（不积分、IR 修正中性），cell 3.70V → OCV 映射 ~30%，
        # 独立估计冷启动即收敛到 30% 附近
        for k in range(6):
            ts = 1000.0 + k * 10.0
            self._feed_voltage_frame(ts, 0.0, 3.70)
            self._feed_temp_frame(ts, 25.0)
            self._feed_display_frame(ts, 30.0)
        self.assertTrue(wait_until(lambda: len(self.snapshots) >= 1))
        payload = self.snapshots[-1]
        self.assertEqual(
            set(payload),
            {"timestamp", "vehicle_id", "soc", "sigma",
             "soc_ocv", "soc_display", "soh_used", "kalman_gain"},
        )
        self.assertEqual(payload["vehicle_id"], "veh_soc")
        self.assertLess(payload["soc"], 45.0)  # 收敛向 OCV 30%

    def test_stats_soc_section(self):
        self.pipeline.enable_soc_estimation(
            rated_capacity_ah=100.0, min_interval_sec=0.0, link_soh=False
        )
        for k in range(6):
            ts = 1000.0 + k * 10.0
            self._feed_voltage_frame(ts, -30.0, 3.80)
            self._feed_temp_frame(ts, 25.0)
        # 等异步派发真正积分过（不能只等 "soc" in stats，enable 后该键立即存在）
        self.assertTrue(wait_until(
            lambda: self.pipeline.stats.get("soc", {}).get("coulomb_steps", 0) >= 1
        ))
        soc_stats = self.pipeline.stats["soc"]
        self.assertGreaterEqual(soc_stats["ocv_updates"], 1)

    def test_min_interval_throttles(self):
        # 默认 5s 节流；帧间隔 1s → 6 帧只放行 ~2 次
        self.pipeline.enable_soc_estimation(rated_capacity_ah=100.0, link_soh=False)
        for k in range(6):
            self._feed_voltage_frame(1000.0 + k * 1.0, -30.0, 3.80)
        self.assertTrue(wait_until(lambda: len(self.snapshots) >= 1))
        time.sleep(0.3)
        self.assertLessEqual(len(self.snapshots), 2)

    def test_disagreement_alert_persisted(self):
        self.pipeline.enable_soc_estimation(
            rated_capacity_ah=100.0,
            min_interval_sec=0.0,
            link_soh=False,
            disagreement_threshold_pct=10.0,
        )
        # 先用 OCV 把独立估计初始化到 ~50%，再持续喂偏离的 SOC_Display
        for k in range(8):
            ts = 1000.0 + k * 10.0
            self._feed_voltage_frame(ts, 0.0, 3.80)   # OCV→50%，电流 0 不积分
            self._feed_display_frame(ts, 75.0)        # 自报 75%，偏差 25% > 10%
        self.assertTrue(wait_until(lambda: len(self._soc_alerts()) >= 1))
        alerts = self._soc_alerts()
        self.assertEqual({a["severity"] for a in alerts}, {"warning"})
        details = alerts[-1]["details"]
        self.assertIn("deviation_pct", details)
        self.assertGreater(details["deviation_pct"], 10.0)

    def test_soh_linkage_optional(self):
        # link_soh=True 但未启用 SOH → soh_provider 返回 None，SOC 仍正常工作
        self.pipeline.enable_soc_estimation(
            rated_capacity_ah=100.0, min_interval_sec=0.0, link_soh=True
        )
        for k in range(4):
            self._feed_voltage_frame(1000.0 + k * 10.0, -30.0, 3.80)
        self.assertTrue(wait_until(lambda: len(self.snapshots) >= 1))
        self.assertAlmostEqual(self.snapshots[-1]["soh_used"], 1.0, places=4)


if __name__ == "__main__":
    unittest.main(verbosity=2)
