"""P3 异常检测模块测试

覆盖:
- ThresholdRule: 上下限、边界、无触发
- RateOfChangeRule: 正常变化、突变、重置
- ConsistencyRule: 比值/差值一致性
- RuleEngine: 多规则联合评估
- SlidingWindowFeatureEngine: 窗口满产出、特征正确性
- IsolationForestDetector: fit/predict/score范围
- AnomalyScorer: 融合评分、告警分级
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from anomaly_detection.anomaly_scorer import AlertLevel, AnomalyScorer
from anomaly_detection.feature_engine import SlidingWindowFeatureEngine
from anomaly_detection.ml_detector import IsolationForestDetector
from anomaly_detection.rule_engine import (
    ConsistencyRule,
    RateOfChangeRule,
    RuleEngine,
    ThresholdRule,
)


class TestThresholdRule(unittest.TestCase):
    """阈值规则测试"""

    def test_upper_violation(self):
        rule = ThresholdRule("MaxCellVoltage", upper=4.2)
        result = rule.check("MaxCellVoltage", 4.35, timestamp=1.0)
        self.assertIsNotNone(result)
        self.assertTrue(result.is_anomalous)
        self.assertGreater(result.score, 0)

    def test_lower_violation(self):
        rule = ThresholdRule("SOC_Display", lower=0.0)
        result = rule.check("SOC_Display", -5.0, timestamp=1.0)
        self.assertIsNotNone(result)
        self.assertTrue(result.is_anomalous)

    def test_within_range(self):
        rule = ThresholdRule("MaxCellVoltage", lower=2.5, upper=4.2)
        result = rule.check("MaxCellVoltage", 3.8, timestamp=1.0)
        self.assertIsNone(result)

    def test_wrong_signal_ignored(self):
        rule = ThresholdRule("MaxCellVoltage", upper=4.2)
        result = rule.check("MinCellVoltage", 4.5, timestamp=1.0)
        self.assertIsNone(result)

    def test_both_bounds_violated(self):
        # Value below lower bound
        rule = ThresholdRule("Temp", lower=10.0, upper=60.0)
        result = rule.check("Temp", 5.0, timestamp=1.0)
        self.assertIsNotNone(result)
        self.assertIn("低于下限", result.reason)


class TestRateOfChangeRule(unittest.TestCase):
    """变化率规则测试"""

    def test_normal_rate(self):
        rule = RateOfChangeRule("SOC_Display", max_rate=5.0)
        r1 = rule.check("SOC_Display", 80.0, timestamp=1.0)
        self.assertIsNone(r1)  # First point, no rate yet
        r2 = rule.check("SOC_Display", 80.5, timestamp=2.0)
        self.assertIsNone(r2)  # Rate = 0.5/s < 5.0

    def test_excessive_rate(self):
        rule = RateOfChangeRule("SOC_Display", max_rate=5.0)
        rule.check("SOC_Display", 80.0, timestamp=1.0)
        result = rule.check("SOC_Display", 90.0, timestamp=2.0)  # Rate = 10/s
        self.assertIsNotNone(result)
        self.assertTrue(result.is_anomalous)
        self.assertIn("变化率", result.reason)

    def test_reset(self):
        rule = RateOfChangeRule("SOC_Display", max_rate=5.0)
        rule.check("SOC_Display", 80.0, timestamp=1.0)
        rule.reset()
        result = rule.check("SOC_Display", 90.0, timestamp=2.0)
        self.assertIsNone(result)  # After reset, first point again


class TestConsistencyRule(unittest.TestCase):
    """一致性规则测试"""

    def test_ratio_consistent(self):
        rule = ConsistencyRule("PackVoltage", "CellAvgVoltage", expected_ratio=96.0, tolerance=0.05)
        rule.update_reference("CellAvgVoltage", 4.0)
        result = rule.check("PackVoltage", 384.0, timestamp=1.0)  # ratio = 96.0
        self.assertIsNone(result)

    def test_ratio_inconsistent(self):
        rule = ConsistencyRule("PackVoltage", "CellAvgVoltage", expected_ratio=96.0, tolerance=0.05)
        rule.update_reference("CellAvgVoltage", 4.0)
        result = rule.check("PackVoltage", 350.0, timestamp=1.0)  # ratio = 87.5, deviation > 5%
        self.assertIsNotNone(result)
        self.assertTrue(result.is_anomalous)

    def test_no_reference_yet(self):
        rule = ConsistencyRule("A", "B", expected_ratio=1.0)
        result = rule.check("A", 10.0, timestamp=1.0)
        self.assertIsNone(result)  # No reference value set


class TestRuleEngine(unittest.TestCase):
    """规则引擎测试"""

    def test_multiple_rules(self):
        engine = RuleEngine()
        engine.add_rule(ThresholdRule("MaxCellVoltage", upper=4.2))
        engine.add_rule(RateOfChangeRule("MaxCellVoltage", max_rate=0.3))

        # First evaluation: threshold violation only (rate has no history)
        results = engine.evaluate("MaxCellVoltage", 4.5, timestamp=1.0)
        self.assertEqual(len(results), 1)

        # Second evaluation: threshold + rate (delta=0.5 in 1s > 0.3/s)
        results = engine.evaluate("MaxCellVoltage", 5.0, timestamp=2.0)
        self.assertEqual(len(results), 2)

    def test_no_rules_triggered(self):
        engine = RuleEngine()
        engine.add_rule(ThresholdRule("MaxCellVoltage", upper=4.2))
        results = engine.evaluate("MaxCellVoltage", 3.8, timestamp=1.0)
        self.assertEqual(len(results), 0)


class TestSlidingWindowFeatureEngine(unittest.TestCase):
    """滑动窗口特征工程测试"""

    def test_window_not_full_returns_none(self):
        fe = SlidingWindowFeatureEngine(window_size=10, step_size=10)
        for i in range(9):
            result = fe.update("Speed", float(i), timestamp=float(i))
            self.assertIsNone(result)

    def test_window_full_produces_features(self):
        fe = SlidingWindowFeatureEngine(window_size=10, step_size=10)
        result = None
        for i in range(10):
            result = fe.update("Speed", float(i * 10), timestamp=float(i))
        self.assertIsNotNone(result)
        self.assertEqual(result.signal_name, "Speed")
        self.assertEqual(result.window_size, 10)
        self.assertIn("mean", result.features)
        self.assertIn("std", result.features)
        self.assertIn("trend", result.features)

    def test_feature_values_correct(self):
        fe = SlidingWindowFeatureEngine(window_size=5, step_size=5)
        values = [10.0, 20.0, 30.0, 40.0, 50.0]
        for i, v in enumerate(values):
            result = fe.update("Test", v, timestamp=float(i))
        self.assertIsNotNone(result)
        self.assertAlmostEqual(result.features["mean"], 30.0, places=4)
        self.assertAlmostEqual(result.features["min"], 10.0, places=4)
        self.assertAlmostEqual(result.features["max"], 50.0, places=4)
        self.assertGreater(result.features["trend"], 0)  # Increasing trend

    def test_step_size_controls_output_frequency(self):
        fe = SlidingWindowFeatureEngine(window_size=10, step_size=5)
        outputs = []
        for i in range(20):
            result = fe.update("Sig", float(i), timestamp=float(i))
            if result is not None:
                outputs.append(result)
        # count=10 (i=9), count=15 (i=14), count=20 (i=19) → 3 outputs
        self.assertEqual(len(outputs), 3)


@unittest.skipUnless(
    __import__("importlib").util.find_spec("sklearn") is not None,
    "scikit-learn not installed",
)
class TestIsolationForestDetector(unittest.TestCase):
    """Isolation Forest ML检测器测试"""

    def _generate_normal_data(self, n=200):
        """生成正常数据（均值0，标准差1）"""
        import random
        random.seed(42)
        return [[random.gauss(0, 1) for _ in range(3)] for _ in range(n)]

    def test_fit_and_predict(self):
        detector = IsolationForestDetector(contamination=0.05)
        normal_data = self._generate_normal_data()
        detector.fit(normal_data)
        self.assertTrue(detector.is_fitted)

        # Normal sample should have low anomaly score
        result = detector.predict([0.0, 0.0, 0.0])
        self.assertFalse(result["is_anomaly"])
        self.assertLess(result["anomaly_score"], 0.5)

    def test_anomalous_sample_detected(self):
        detector = IsolationForestDetector(contamination=0.05)
        normal_data = self._generate_normal_data()
        detector.fit(normal_data)

        # Very anomalous sample
        result = detector.predict([10.0, 10.0, 10.0])
        self.assertGreater(result["anomaly_score"], 0.3)

    def test_score_range(self):
        detector = IsolationForestDetector(contamination=0.05)
        normal_data = self._generate_normal_data()
        detector.fit(normal_data)

        result = detector.predict([0.0, 0.0, 0.0])
        self.assertGreaterEqual(result["anomaly_score"], 0.0)
        self.assertLessEqual(result["anomaly_score"], 1.0)

    def test_batch_predict(self):
        detector = IsolationForestDetector(contamination=0.05)
        normal_data = self._generate_normal_data()
        detector.fit(normal_data)

        batch = [[0.0, 0.0, 0.0], [10.0, 10.0, 10.0]]
        results = detector.predict_batch(batch)
        self.assertEqual(len(results), 2)
        self.assertLess(results[0]["anomaly_score"], results[1]["anomaly_score"])

    def test_predict_before_fit_raises(self):
        detector = IsolationForestDetector()
        with self.assertRaises(RuntimeError):
            detector.predict([0.0, 0.0])


class TestAnomalyScorer(unittest.TestCase):
    """异常评分融合测试"""

    def test_normal_result(self):
        scorer = AnomalyScorer()
        result = scorer.fuse("Speed", 1.0, rule_results=[], ml_score=0.1)
        self.assertEqual(result.alert_level, AlertLevel.NORMAL)
        self.assertFalse(result.is_anomalous)

    def test_warning_level(self):
        scorer = AnomalyScorer()
        from anomaly_detection.rule_engine import AnomalyResult
        rule_r = AnomalyResult(
            is_anomalous=True, score=0.5, rule_name="test", signal_name="Speed", reason="test"
        )
        result = scorer.fuse("Speed", 1.0, rule_results=[rule_r], ml_score=0.2)
        self.assertEqual(result.alert_level, AlertLevel.WARNING)

    def test_critical_level(self):
        scorer = AnomalyScorer()
        from anomaly_detection.rule_engine import AnomalyResult
        rule_r = AnomalyResult(
            is_anomalous=True, score=0.9, rule_name="test", signal_name="V", reason="过压"
        )
        result = scorer.fuse("V", 1.0, rule_results=[rule_r], ml_score=0.8)
        self.assertEqual(result.alert_level, AlertLevel.CRITICAL)

    def test_rules_only_no_ml(self):
        scorer = AnomalyScorer()
        from anomaly_detection.rule_engine import AnomalyResult
        rule_r = AnomalyResult(
            is_anomalous=True, score=0.7, rule_name="test", signal_name="V", reason="过压"
        )
        result = scorer.fuse("V", 1.0, rule_results=[rule_r], ml_score=None)
        self.assertEqual(result.final_score, 0.7)
        self.assertEqual(result.alert_level, AlertLevel.CRITICAL)

    def test_summary_format(self):
        scorer = AnomalyScorer()
        result = scorer.fuse("Speed", 1.0, rule_results=[], ml_score=0.0)
        summary = result.summary()
        self.assertIn("NORMAL", summary)
        self.assertIn("Speed", summary)


if __name__ == "__main__":
    unittest.main()
