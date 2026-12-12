"""v1.1-② 热失控前兆规则组测试

覆盖七层：
- PlungeRule: 缓降不报 / 骤降报 / 窗口过期不报 / score 缩放 / reset / 参数校验 / 忽略他信号
- TrendRule: 窗口未满不报 / 线性下降报 / 上升不报 falling / R² 震荡门槛 / 斜率不足不报 /
  rising 方向 / 参数校验 / reset
- CompositeRule: all 缺一不报 / 关联窗过期 / score>=0.6 保证 / deepcopy 状态隔离 /
  ConsistencyRule 参考值转发 / require=any / 仅新命中才触发（防轰炸） / 参数校验 / reset
- default_thermal_rules: 4 条规则名字+类型 / 每次调用全新实例
- RuleEngine 集成: reset() 鸭子类型对新规则生效 / 无 reset 的旧规则不受影响
- AnomalyScorer 级别: plunge 刚触发=warning / composite 触发=critical
- PipelineOrchestrator 端到端: enable_thermal_protection 自动启用检测 + stats 标记 +
  热失控时间线出 critical / 与生命周期叠加去抖闭环 / 对照组不启用时行为不变
"""

import sys
import time
import unittest
from pathlib import Path

# 测试也要先把 src 加进 sys.path（E402 已在 pyproject per-file-ignores 豁免）
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from anomaly_detection.anomaly_scorer import AlertLevel, AnomalyScorer  # noqa: E402
from anomaly_detection.rule_engine import (  # noqa: E402
    ConsistencyRule,
    RateOfChangeRule,
    RuleEngine,
    ThresholdRule,
)
from anomaly_detection.thermal_rules import (  # noqa: E402
    CompositeRule,
    PlungeRule,
    TrendRule,
    default_thermal_rules,
)
from data_pipeline.mqtt_bridge import InProcessBroker  # noqa: E402
from data_pipeline.pipeline_orchestrator import PipelineOrchestrator  # noqa: E402
from data_pipeline.time_series_store import TimeSeriesStore  # noqa: E402

THERMAL_NAMES = [
    "trend_BatteryTemp_rising_slope1.0°C/s_w20",
    "plunge_MinCellVoltage_drop0.3V_in2.0s",
    "trend_InsulationResistance_falling_slope1.0kΩ/s_w20",
    "thermal_runaway_precursor",
]


def wait_until(pred, timeout: float = 3.0, interval: float = 0.02) -> bool:
    """InProcessBroker 是异步派发线程，轮询等待条件成立"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if pred():
            return True
        time.sleep(interval)
    return pred()


def feed_frame(pipeline: PipelineOrchestrator, ts: float, temp: float,
               min_cell: float, max_cell: float, insulation: float) -> None:
    """喂一帧四信号。dict 顺序 = 评估顺序：BatteryTemp → MinCellVoltage →
    MaxCellVoltage → InsulationResistance。MinCell 先于 MaxCell 保证复合规则里
    ConsistencyRule 的参考值在同一帧内先被转发更新。"""
    signals = {
        "BatteryTemp": {"value": temp, "unit": "°C", "raw": 0},
        "MinCellVoltage": {"value": min_cell, "unit": "V", "raw": 0},
        "MaxCellVoltage": {"value": max_cell, "unit": "V", "raw": 0},
        "InsulationResistance": {"value": insulation, "unit": "kΩ", "raw": 0},
    }
    pipeline.on_decoded_frame("BMS_MIX_01", signals, timestamp=ts)


class TestPlungeRule(unittest.TestCase):
    def make(self, **kw) -> PlungeRule:
        params = dict(signal_name="MinCellVoltage", max_drop=0.3,
                      window_sec=2.0, min_points=2, unit="V")
        params.update(kw)
        return PlungeRule(**params)

    def test_name(self):
        self.assertEqual(self.make().name, "plunge_MinCellVoltage_drop0.3V_in2.0s")

    def test_gentle_decline_no_fire(self):
        rule = self.make()
        for ts, v in ((0.0, 3.90), (1.0, 3.89), (2.0, 3.88)):
            self.assertIsNone(rule.check("MinCellVoltage", v, ts))

    def test_plunge_fires_with_details(self):
        rule = self.make()
        self.assertIsNone(rule.check("MinCellVoltage", 3.90, 0.0))
        r = rule.check("MinCellVoltage", 3.50, 1.0)
        self.assertIsNotNone(r)
        self.assertTrue(r.is_anomalous)
        self.assertEqual(r.signal_name, "MinCellVoltage")
        # score = (0.4/0.3 - 1)*0.5 + 0.4 ≈ 0.5667
        self.assertAlmostEqual(r.score, 0.566667, places=4)
        self.assertAlmostEqual(r.details["drop"], 0.4, places=6)
        self.assertEqual(r.details["max_drop"], 0.3)
        self.assertAlmostEqual(r.details["span_sec"], 1.0, places=6)
        self.assertEqual(r.details["window_points"], 2)
        self.assertIn("电压骤降", r.reason)

    def test_drop_exactly_at_threshold_fires(self):
        rule = self.make(max_drop=0.5)  # 4.0-3.5 在 IEEE754 下精确等于 0.5
        rule.check("MinCellVoltage", 4.0, 0.0)
        r = rule.check("MinCellVoltage", 3.5, 1.0)  # drop == max_drop → 触发
        self.assertIsNotNone(r)
        self.assertAlmostEqual(r.score, 0.4, places=6)  # 刚触发 = warning 档

    def test_window_expiry_no_fire(self):
        rule = self.make()
        rule.check("MinCellVoltage", 3.90, 0.0)
        # 5s 后再跌：窗口首点被驱逐，只剩 1 点 < min_points → 不报
        self.assertIsNone(rule.check("MinCellVoltage", 3.50, 5.0))

    def test_score_caps_at_one(self):
        rule = self.make()
        rule.check("MinCellVoltage", 3.90, 0.0)
        r = rule.check("MinCellVoltage", 3.00, 1.0)  # drop 0.9 = 3×max_drop
        self.assertIsNotNone(r)
        self.assertEqual(r.score, 1.0)

    def test_reset_clears_window(self):
        rule = self.make()
        rule.check("MinCellVoltage", 3.90, 0.0)
        rule.reset()
        self.assertIsNone(rule.check("MinCellVoltage", 3.50, 1.0))  # 只剩 1 点

    def test_ignores_other_signals(self):
        rule = self.make()
        self.assertIsNone(rule.check("MaxCellVoltage", 0.0, 0.0))
        self.assertIsNone(rule.check("MaxCellVoltage", 0.0, 1.0))
        # 他信号不进窗口：本信号首点仍要再凑 min_points
        self.assertIsNone(rule.check("MinCellVoltage", 3.90, 2.0))
        self.assertIsNone(rule.check("MinCellVoltage", 3.89, 3.0))

    def test_param_validation(self):
        with self.assertRaises(ValueError):
            self.make(max_drop=0.0)
        with self.assertRaises(ValueError):
            self.make(max_drop=-0.1)
        with self.assertRaises(ValueError):
            self.make(window_sec=0.0)
        with self.assertRaises(ValueError):
            self.make(min_points=1)


class TestTrendRule(unittest.TestCase):
    def make(self, **kw) -> TrendRule:
        params = dict(signal_name="InsulationResistance", direction="falling",
                      window_size=5, min_slope=1.0, min_r2=0.9, unit="kΩ")
        params.update(kw)
        return TrendRule(**params)

    def feed_linear(self, rule, slope, n=None, t0=0.0, y0=100.0):
        """喂等间隔线性序列，返回最后一次 check 的结果"""
        n = n or rule.window_size
        result = None
        for i in range(n):
            result = rule.check(rule.signal_name, y0 + slope * i, t0 + i)
        return result

    def test_name(self):
        rule = TrendRule("InsulationResistance", direction="falling", window_size=20,
                         min_slope=1.0, unit="kΩ")
        self.assertEqual(
            rule.name, "trend_InsulationResistance_falling_slope1.0kΩ/s_w20"
        )

    def test_window_not_full_no_fire(self):
        rule = self.make()  # window_size=5
        for i in range(4):
            self.assertIsNone(rule.check("InsulationResistance", 100.0 - 5 * i, float(i)))

    def test_linear_falling_fires(self):
        rule = self.make()
        r = self.feed_linear(rule, slope=-2.0)
        self.assertIsNotNone(r)
        self.assertTrue(r.is_anomalous)
        self.assertAlmostEqual(r.details["slope"], -2.0, places=6)
        self.assertAlmostEqual(r.details["r2"], 1.0, places=6)
        self.assertEqual(r.details["direction"], "falling")
        # score = (2/1 - 1)*0.6 + 0.4 = 1.0
        self.assertEqual(r.score, 1.0)
        self.assertIn("持续下降趋势", r.reason)

    def test_rising_does_not_fire_falling_rule(self):
        rule = self.make()
        self.assertIsNone(self.feed_linear(rule, slope=2.0))

    def test_insufficient_slope_no_fire(self):
        rule = self.make()
        self.assertIsNone(self.feed_linear(rule, slope=-0.5))

    def test_r2_gate_blocks_oscillation(self):
        # 锯齿式下降：整体斜率为负但拟合优度低（r2≈0.59）
        zigzag = [100.0, 95.0, 98.0, 93.0, 96.0, 91.0]
        strict = self.make(window_size=6, min_r2=0.95)
        loose = self.make(window_size=6, min_r2=0.5)
        r_strict = r_loose = None
        for i, y in enumerate(zigzag):
            r_strict = strict.check("InsulationResistance", y, float(i))
            r_loose = loose.check("InsulationResistance", y, float(i))
        self.assertIsNone(r_strict)   # 震荡被 R² 门槛拦下
        self.assertIsNotNone(r_loose)  # 同样的数据，放宽 R² 就能看见趋势

    def test_rising_direction(self):
        rule = self.make(direction="rising")
        r = self.feed_linear(rule, slope=2.0)
        self.assertIsNotNone(r)
        self.assertIn("持续上升趋势", r.reason)
        self.assertIsNone(self.feed_linear(self.make(direction="rising"), slope=-2.0))

    def test_reset_clears_window(self):
        rule = self.make()
        for i in range(4):
            rule.check("InsulationResistance", 100.0 - 5 * i, float(i))
        rule.reset()
        # reset 后窗口空，再喂 1 点远不满 window_size → 不报
        self.assertIsNone(rule.check("InsulationResistance", 50.0, 4.0))

    def test_param_validation(self):
        with self.assertRaises(ValueError):
            self.make(direction="sideways")
        with self.assertRaises(ValueError):
            self.make(window_size=2)
        with self.assertRaises(ValueError):
            self.make(min_slope=0.0)


class TestCompositeRule(unittest.TestCase):
    def make_pair(self, **kw) -> CompositeRule:
        """「温升快 + 电压骤降」双子规则复合"""
        params = dict(
            rule_name="test_comp",
            conditions=[
                RateOfChangeRule("BatteryTemp", max_rate=1.0, unit="°C/s"),
                PlungeRule("MinCellVoltage", max_drop=0.3, window_sec=2.0, unit="V"),
            ],
            require="all",
            correlation_sec=10.0,
        )
        params.update(kw)
        return CompositeRule(**params)

    def test_all_requires_every_sub(self):
        comp = self.make_pair()
        self.assertIsNone(comp.check("BatteryTemp", 25.0, 0.0))
        # 只有温升子规则命中 → 不触发
        self.assertIsNone(comp.check("BatteryTemp", 28.0, 1.0))
        self.assertIsNone(comp.check("MinCellVoltage", 3.90, 2.0))
        # 骤降子规则也命中 → 关联窗内双双满足 → 触发
        r = comp.check("MinCellVoltage", 3.50, 3.0)
        self.assertIsNotNone(r)
        self.assertEqual(r.signal_name, "MinCellVoltage")
        self.assertEqual(r.rule_name, "test_comp")
        self.assertIn("复合条件同时满足", r.reason)
        self.assertEqual(len(r.details["condition_names"]), 2)
        self.assertEqual(len(r.details["sub_scores"]), 2)
        # score = 0.6 + 0.4*avg(1.0, 0.5667) ≈ 0.9133
        self.assertAlmostEqual(r.score, 0.913333, places=4)

    def test_correlation_expiry(self):
        comp = self.make_pair(correlation_sec=10.0)
        comp.check("BatteryTemp", 25.0, 0.0)
        comp.check("BatteryTemp", 28.0, 1.0)   # 子规则1命中 @t1
        comp.check("MinCellVoltage", 3.90, 19.0)
        # t20 骤降：t20-t1=19 > 10，子规则1命中已被驱逐 → 不触发
        self.assertIsNone(comp.check("MinCellVoltage", 3.50, 20.0))

    def test_only_fires_on_new_sub_hit(self):
        """命中保鲜期内，无关信号的评估不得反复带发复合规则（防轰炸）"""
        comp = self.make_pair()
        comp.check("BatteryTemp", 25.0, 0.0)
        comp.check("BatteryTemp", 28.0, 1.0)   # 子1命中
        comp.check("MinCellVoltage", 3.90, 2.0)
        r = comp.check("MinCellVoltage", 3.50, 3.0)  # 子2命中 → 触发
        self.assertIsNotNone(r)
        # 之后喂无关信号：两条命中都还在关联窗内，但本次无新命中 → 不再触发
        self.assertIsNone(comp.check("InsulationResistance", 4900.0, 4.0))
        self.assertIsNone(comp.check("BatteryTemp", 28.0, 5.0))  # rate=0 无新命中

    def test_deepcopy_isolates_state(self):
        rate = RateOfChangeRule("BatteryTemp", max_rate=1.0, unit="°C/s")
        comp = CompositeRule("c", [rate], require="all", correlation_sec=10.0)
        self.assertIsNot(comp.conditions[0], rate)  # 深拷贝，不共享实例
        engine = RuleEngine()
        engine.add_rule(rate)
        engine.add_rule(comp)
        self.assertEqual(engine.evaluate("BatteryTemp", 25.0, 0.0), [])
        comp.reset()  # 只清复合内部子规则的 prev，顶层 rate 不受影响
        results = engine.evaluate("BatteryTemp", 28.0, 1.0)
        # 顶层 rate 触发（prev=25 还在）；复合内子规则 prev 已清 → 首点不触发
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].rule_name, rate.name)

    def test_consistency_reference_forwarding(self):
        """引擎不会喂复合规则内部的 ConsistencyRule 参考值——check 必须自己转发"""
        comp = CompositeRule(
            "c",
            [ConsistencyRule("MaxCellVoltage", "MinCellVoltage",
                             expected_diff=0.0, tolerance=0.1)],
        )
        self.assertIsNone(comp.check("MinCellVoltage", 3.75, 0.0))  # 转发存参考
        r = comp.check("MaxCellVoltage", 3.90, 1.0)  # diff 0.15 > 0.1 → 触发
        self.assertIsNotNone(r)
        self.assertEqual(r.signal_name, "MaxCellVoltage")
        # 子分数 = deviation/(tolerance*5) = 0.15/0.5 = 0.3 → 0.6+0.4*0.3 = 0.72
        self.assertAlmostEqual(r.score, 0.72, places=6)

    def test_require_any(self):
        comp = self.make_pair(require="any")
        comp.check("BatteryTemp", 25.0, 0.0)
        r = comp.check("BatteryTemp", 28.0, 1.0)  # 单子命中即触发
        self.assertIsNotNone(r)
        self.assertEqual(r.signal_name, "BatteryTemp")
        self.assertEqual(r.details["sub_scores"], [1.0])
        self.assertEqual(r.score, 1.0)  # 0.6 + 0.4*1.0 封顶

    def test_reset_clears_hits_and_subs(self):
        comp = self.make_pair()
        comp.check("BatteryTemp", 25.0, 0.0)
        comp.check("BatteryTemp", 28.0, 1.0)  # 子1命中入队
        comp.reset()
        comp.check("MinCellVoltage", 3.90, 2.0)
        # 子1命中已清 → 只有子2命中不满足 all
        self.assertIsNone(comp.check("MinCellVoltage", 3.50, 3.0))
        # 重新让子1命中 → 关联窗内(5-3=2<=10)子2命中仍新鲜 → 触发
        comp.check("BatteryTemp", 25.0, 4.0)
        r = comp.check("BatteryTemp", 28.0, 5.0)
        self.assertIsNotNone(r)

    def test_param_validation(self):
        with self.assertRaises(ValueError):
            CompositeRule("c", [])
        with self.assertRaises(ValueError):
            self.make_pair(require="maybe")
        with self.assertRaises(ValueError):
            self.make_pair(correlation_sec=0.0)


class TestDefaultThermalRules(unittest.TestCase):
    def test_four_fresh_instances(self):
        a = default_thermal_rules()
        b = default_thermal_rules()
        self.assertEqual(len(a), 4)
        self.assertEqual([r.name for r in a], THERMAL_NAMES)
        for x, y in zip(a, b):
            self.assertIsNot(x, y)  # 每次全新实例，跨引擎不共享状态

    def test_types(self):
        rules = default_thermal_rules()
        self.assertIsInstance(rules[0], TrendRule)  # RC8-temp: 量化信号用窗口回归
        self.assertIsInstance(rules[1], PlungeRule)
        self.assertIsInstance(rules[2], TrendRule)
        self.assertIsInstance(rules[3], CompositeRule)


class TestRuleEngineIntegration(unittest.TestCase):
    def test_engine_reset_duck_typing(self):
        engine = RuleEngine()
        plunge = PlungeRule("MinCellVoltage", max_drop=0.3, window_sec=2.0)
        engine.add_rule(plunge)
        # 不 reset：两点凑齐骤降 → 触发
        self.assertEqual(engine.evaluate("MinCellVoltage", 3.90, 0.0), [])
        self.assertEqual(len(engine.evaluate("MinCellVoltage", 3.50, 1.0)), 1)
        # reset 后窗口清空：同样的骤降序列要重新凑点
        engine.reset()
        self.assertEqual(engine.evaluate("MinCellVoltage", 3.90, 2.0), [])
        engine.reset()
        self.assertEqual(engine.evaluate("MinCellVoltage", 3.50, 3.0), [])  # 只剩1点

    def test_engine_reset_tolerates_rules_without_reset(self):
        engine = RuleEngine()
        engine.add_rule(ThresholdRule("MaxCellVoltage", upper=4.2))
        engine.add_rule(RateOfChangeRule("BatteryTemp", max_rate=1.0))
        engine.add_rule(PlungeRule("MinCellVoltage", max_drop=0.3))
        engine.add_rule(TrendRule("InsulationResistance", window_size=5))
        engine.add_rule(CompositeRule("c", [ThresholdRule("X", upper=1.0)]))
        engine.reset()  # ThresholdRule 无 reset()，鸭子类型不得炸
        results = engine.evaluate("MaxCellVoltage", 4.5, 0.0)
        self.assertEqual(len(results), 1)  # 阈值规则功能如常


class TestScorerSeverity(unittest.TestCase):
    def test_plunge_threshold_is_warning(self):
        rule = PlungeRule("MinCellVoltage", max_drop=0.5, window_sec=2.0)
        rule.check("MinCellVoltage", 4.0, 0.0)
        r = rule.check("MinCellVoltage", 3.5, 1.0)  # 精确 0.5 跌幅 → score 恰 0.4
        self.assertEqual(AlertLevel.from_score(r.score), AlertLevel.WARNING)

    def test_composite_is_critical(self):
        comp = CompositeRule(
            "c",
            [ConsistencyRule("MaxCellVoltage", "MinCellVoltage",
                             expected_diff=0.0, tolerance=0.1)],
        )
        comp.check("MinCellVoltage", 3.75, 0.0)
        r = comp.check("MaxCellVoltage", 3.90, 1.0)
        self.assertEqual(AlertLevel.from_score(r.score), AlertLevel.CRITICAL)
        fused = AnomalyScorer().fuse("MaxCellVoltage", 1.0, [r])
        self.assertTrue(fused.is_anomalous)
        self.assertEqual(fused.alert_level, AlertLevel.CRITICAL)


class TestOrchestratorThermalProtection(unittest.TestCase):
    """端到端（即时告警模式）：热失控时间线 → critical 落库"""

    def setUp(self):
        self.broker = InProcessBroker()
        self.store = TimeSeriesStore(":memory:")
        self.pipeline = PipelineOrchestrator(
            broker=self.broker, store=self.store, vehicle_id="veh_thermal"
        )
        self.pipeline.enable_thermal_protection()  # 未先 enable_anomaly_detection
        self.pipeline.start()
        self.addCleanup(self.pipeline.stop)

    def test_enable_wiring(self):
        engine = self.pipeline._rule_engine
        self.assertIsNotNone(engine)  # 自动启用了异常检测
        self.assertEqual(engine.rule_count, 11)  # 7 默认 BMS 规则 + 4 热失控规则
        for expected in THERMAL_NAMES:
            self.assertIn(expected, engine.rule_names)
        stats = self.pipeline.stats
        self.assertIs(stats["anomaly_detection"]["thermal_protection"], True)

    def test_thermal_runaway_timeline(self):
        t = 3000.0
        # t0-t19 正常基线：25°C / 3.88-3.90V / 绝缘 5000kΩ。
        # TrendRule 是 w20 全窗口拟合（thermal_rules.py:201 窗口不满直接 None），
        # 必须先喂满 20 帧基线。绝缘保持恒定——旧用例逐帧 -5kΩ 的缓降
        # 在满窗后会凑出 5kΩ/s 的 IR 下降趋势，干扰计数。
        for i in range(20):
            feed_frame(self.pipeline, t + i, 25.0, 3.88, 3.90, 5000.0)
        self.assertTrue(wait_until(lambda: self.store.total_signals >= 80))
        self.assertEqual(self.store.total_alerts, 0)
        # t20-t25 热失控前兆：温升 3°C/s + 单体压差拉大到 0.15V。
        # 爬坡期窗口内大半还是基线平段，slope<1.0°C/s，规则保持静默。
        for i, temp in enumerate((28.0, 31.0, 34.0, 37.0, 40.0, 43.0)):
            feed_frame(self.pipeline, t + 20 + i, temp, 3.75, 3.90, 5000.0)
        # t26-t36 温度平台（热积聚期，温升停止但窗口内趋势未消失）：
        # 实测 t27 起窗口 slope≥1.0 且 R²≥0.5，温升趋势 + 压差一致性
        # 关联满足 → thermal_runaway_precursor 在双信号上每帧触发，
        # 触发区间 t27-t36 共 10 帧（t37 起爬坡段完全滑出窗口）。
        for i in range(11):
            feed_frame(self.pipeline, t + 26 + i, 43.0, 3.75, 3.90, 5000.0)
        self.assertTrue(wait_until(lambda: self.store.total_alerts == 20))
        time.sleep(0.15)
        self.assertEqual(self.store.total_alerts, 20)  # 无关信号不带发 → 数量精确
        rows = self.store.get_alert_history()
        temp_rows = [r for r in rows if r["alert_type"] == "anomaly_BatteryTemp"]
        max_rows = [r for r in rows if r["alert_type"] == "anomaly_MaxCellVoltage"]
        self.assertEqual(len(temp_rows), 10)  # trend+复合 t27-t36 每帧各一条
        self.assertEqual(len(max_rows), 10)   # 压差持续 → 复合每帧在 MaxCellVoltage 触发
        for r in rows:
            self.assertEqual(r["severity"], "critical")  # 热失控前兆没有温和档
            self.assertEqual(r["status"], "instant")


class TestThermalWithLifecycle(unittest.TestCase):
    """端到端（生命周期模式）：v1.1-① 去抖闭环与 v1.1-② 复合规则叠加"""

    def setUp(self):
        self.broker = InProcessBroker()
        self.store = TimeSeriesStore(":memory:")
        self.pipeline = PipelineOrchestrator(
            broker=self.broker, store=self.store, vehicle_id="veh_thermal_lc"
        )
        self.pipeline.enable_thermal_protection()
        self.pipeline.enable_alarm_lifecycle(
            confirm_frames=1, clear_frames=2, cooldown_sec=0.0
        )
        self.pipeline.start()
        self.addCleanup(self.pipeline.stop)

    def test_dedup_and_clear(self):
        t = 4000.0
        # 基线 20 帧填满 TrendRule w20 窗口（详见 timeline 用例注释）
        for i in range(20):
            feed_frame(self.pipeline, t + i, 25.0, 3.88, 3.90, 5000.0)
        self.assertTrue(wait_until(lambda: self.store.total_signals >= 80))
        self.assertEqual(self.store.total_alerts, 0)
        # t20-t25 温升 3°C/s 爬坡 + 压差 0.15V（窗口未满趋势，静默）
        for i, temp in enumerate((28.0, 31.0, 34.0, 37.0, 40.0, 43.0)):
            feed_frame(self.pipeline, t + 20 + i, temp, 3.75, 3.90, 5000.0)
        # t26-t37 温度平台：t27 前兆爆发 → 两条 critical active；
        # t37 起爬坡段完全滑出窗口 → 温度趋势静默
        for i in range(12):
            feed_frame(self.pipeline, t + 26 + i, 43.0, 3.75, 3.90, 5000.0)
        self.assertTrue(wait_until(lambda: len(self.store.get_active_alerts()) == 2))
        active = self.store.get_active_alerts()
        self.assertEqual(
            sorted(r["alert_type"] for r in active),
            ["anomaly_BatteryTemp", "anomaly_MaxCellVoltage"],
        )
        for r in active:
            self.assertEqual(r["severity"], "critical")
        # t38-t40：BatteryTemp 满 clear_frames=2 连续静默帧（t37/t38）闭环；
        # 压差持续 + 复合规则关联窗（10s，末次温升命中 t36）未过期
        # → MaxCellVoltage 保持 active 且防轰炸
        for i in range(3):
            feed_frame(self.pipeline, t + 38 + i, 43.0, 3.75, 3.90, 5000.0)
        self.assertTrue(wait_until(lambda: len(self.store.get_active_alerts()) == 1))
        active = self.store.get_active_alerts()
        self.assertEqual(active[0]["alert_type"], "anomaly_MaxCellVoltage")
        self.assertEqual(self.store.total_alerts, 2)  # 逐帧事件被去抖成 2 条记录
        ad = self.pipeline.stats["anomaly_detection"]
        self.assertEqual(ad["alarm_lifecycle"]["triggered"], 2)
        self.assertEqual(ad["alarm_lifecycle"]["cleared"], 1)
        self.assertEqual(ad["alarm_lifecycle"]["escalated"], 0)
        # active 期间重复越限不计 suppressed（v1.1-① 语义：suppressed 只记冷却期违规），
        # 防轰炸的证据是上面的 total_alerts == 2
        self.assertEqual(ad["alarm_lifecycle"]["suppressed"], 0)
        self.assertIs(ad["thermal_protection"], True)


class TestThermalLegacyUnchanged(unittest.TestCase):
    """对照组：不启用热失控规则组时，引擎与 stats 保持 v1.1-① 原样"""

    def test_no_thermal_rules_by_default(self):
        broker = InProcessBroker()
        store = TimeSeriesStore(":memory:")
        pipeline = PipelineOrchestrator(
            broker=broker, store=store, vehicle_id="veh_legacy_th"
        )
        pipeline.enable_anomaly_detection()
        pipeline.start()
        self.addCleanup(pipeline.stop)
        self.assertEqual(pipeline._rule_engine.rule_count, 7)
        for name in THERMAL_NAMES:
            self.assertNotIn(name, pipeline._rule_engine.rule_names)
        self.assertNotIn("thermal_protection", pipeline.stats["anomaly_detection"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
