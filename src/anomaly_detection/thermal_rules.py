"""热失控前兆预警规则组 (v1.1-②)

GB 38031-2020 要求电池系统具备热失控报警能力。热失控不是突变，
而有可观测的前兆链：内短路 → 单体电压骤降/压差拉大 → 温升加速 →
绝缘劣化 → 热失控。本模块把这条前兆链做成四条可组合的规则：

1. TrendRule("BatteryTemp")             温升持续上升趋势（滑窗最小二乘斜率。
                                        GB/T 38661 温度按 1°C 量化，100ms 周期
                                        下单帧表观速率只有 0 或 10°C/s 两种
                                        取值，与真实温升快慢无关，故温升判据
                                        不能用单帧变化率规则）
2. PlungeRule("MinCellVoltage")         电压骤降（内短路特征，带方向）
3. TrendRule("InsulationResistance")    绝缘电阻持续下降趋势（滑窗最小二乘斜率）
4. CompositeRule(...)                   复合判定：「温升快 + 压差大」同时满足
                                        才报热失控前兆（保证 critical 级）

设计约束：
- 纯 stdlib，零第三方依赖（与 rule_engine.py 一致）
- 全部继承 DetectionRule，可直接 add_rule 进 RuleEngine
- 有状态规则都实现 reset()，被 RuleEngine.reset() 鸭子类型识别
- CompositeRule 对子规则做 deepcopy，杜绝与引擎顶层同类实例共享状态

分数与告警级别的约定（AnomalyScorer: score>=0.6 → critical）：
- PlungeRule/TrendRule 刚触发 ≈0.4（warning），超限越多分越高
- CompositeRule 触发即 >=0.6（critical）——热失控前兆没有"温和"档
"""

from __future__ import annotations

import copy
from collections import deque
from dataclasses import dataclass

from .rule_engine import (
    AnomalyResult,
    ConsistencyRule,
    DetectionRule,
)

__all__ = [
    "PlungeRule",
    "TrendRule",
    "CompositeRule",
    "default_thermal_rules",
]


class PlungeRule(DetectionRule):
    """电压骤降规则: 信号在短时间窗口内向下跳水（带方向的变化率规则）

    RateOfChangeRule 用 abs() 不辨方向，涨跌都报；内短路的特征是**只跌**——
    单体电压在短时间内骤降而总电流并没有变大。本规则在滑动时间窗口内
    比较窗口首值与当前值，跌幅超过 max_drop 才触发。

    典型应用:
    - 内短路前兆: MinCellVoltage 2秒内跌 0.3V
    - 连接件断裂: PackVoltage 瞬间跳水
    """

    def __init__(
        self,
        signal_name: str,
        max_drop: float,
        window_sec: float = 2.0,
        min_points: int = 2,
        unit: str = "V",
    ):
        if max_drop <= 0:
            raise ValueError(f"max_drop 必须为正数，收到 {max_drop}")
        if window_sec <= 0:
            raise ValueError(f"window_sec 必须为正数，收到 {window_sec}")
        if min_points < 2:
            raise ValueError(f"min_points 至少为 2（首末两点才能算跌幅），收到 {min_points}")
        self.signal_name = signal_name
        self.max_drop = max_drop
        self.window_sec = window_sec
        self.min_points = min_points
        self.unit = unit
        self._window: deque[tuple[float, float]] = deque()

    @property
    def name(self) -> str:
        return f"plunge_{self.signal_name}_drop{self.max_drop}{self.unit}_in{self.window_sec}s"

    def check(
        self, signal_name: str, value: float, timestamp: float, **kwargs
    ) -> AnomalyResult | None:
        if signal_name != self.signal_name:
            return None

        self._window.append((timestamp, value))
        # 驱逐过期点（保留窗口内所有点，含当前）
        while self._window and timestamp - self._window[0][0] > self.window_sec:
            self._window.popleft()

        if len(self._window) < self.min_points:
            return None

        head_ts, head_value = self._window[0]
        drop = head_value - value
        if drop < self.max_drop:
            return None

        span = timestamp - head_ts
        rate = drop / span if span > 0 else 0.0
        overshoot = drop / self.max_drop  # 触发时 >= 1.0
        score = min(1.0, (overshoot - 1.0) * 0.5 + 0.4)

        return AnomalyResult(
            is_anomalous=True,
            score=score,
            rule_name=self.name,
            signal_name=signal_name,
            reason=(
                f"电压骤降: {span:.1f}s 内 {head_value:.3f}→{value:.3f}{self.unit}"
                f"（跌幅 {drop:.3f}{self.unit}，速率 {rate:.2f}{self.unit}/s）"
            ),
            details={
                "drop": drop,
                "max_drop": self.max_drop,
                "rate": rate,
                "span_sec": span,
                "window_points": len(self._window),
            },
        )

    def reset(self) -> None:
        self._window.clear()


class TrendRule(DetectionRule):
    """趋势规则: 信号在滑动窗口内呈持续单向变化（最小二乘斜率）

    阈值规则看"点"，变化率规则看"两帧之差"，趋势规则看"一段历史的走向"。
    绝缘电阻缓慢下降时，任何单点都在范围内、任何相邻两帧差都很小，
    只有把窗口拉出来做线性拟合才能看见"它在持续变坏"。

    判定（direction="falling"）: 窗口满 window_size 个点后，
    最小二乘斜率 <= -min_slope 且拟合优度 R² >= min_r2 才触发。
    min_r2 用来区分"持续劣化"与"来回震荡"：震荡的斜率可能瞬时为负，
    但线性拟合优度低，不算趋势。
    """

    def __init__(
        self,
        signal_name: str,
        direction: str = "falling",
        window_size: int = 20,
        min_slope: float = 1.0,
        min_r2: float = 0.0,
        unit: str = "",
    ):
        if direction not in ("falling", "rising"):
            raise ValueError(f"direction 必须是 'falling' 或 'rising'，收到 {direction!r}")
        if window_size < 3:
            raise ValueError(f"window_size 至少为 3（少于3点无趋势可言），收到 {window_size}")
        if min_slope <= 0:
            raise ValueError(f"min_slope 必须为正数（方向由 direction 决定），收到 {min_slope}")
        self.signal_name = signal_name
        self.direction = direction
        self.window_size = window_size
        self.min_slope = min_slope
        self.min_r2 = min_r2
        self.unit = unit
        self._window: deque[tuple[float, float]] = deque(maxlen=window_size)

    @property
    def name(self) -> str:
        return (
            f"trend_{self.signal_name}_{self.direction}"
            f"_slope{self.min_slope}{self.unit}/s_w{self.window_size}"
        )

    def _fit(self) -> tuple[float, float] | None:
        """最小二乘拟合，返回 (slope, r2)；退化情形返回 None"""
        n = len(self._window)
        if n < 3:
            return None
        xs = [p[0] for p in self._window]
        ys = [p[1] for p in self._window]
        mean_x = sum(xs) / n
        mean_y = sum(ys) / n
        sxx = sum((x - mean_x) ** 2 for x in xs)
        if sxx <= 0:
            return None  # 时间戳全部相同，无法拟合
        sxy = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys))
        slope = sxy / sxx
        intercept = mean_y - slope * mean_x
        ss_res = sum((y - (slope * x + intercept)) ** 2 for x, y in zip(xs, ys))
        ss_tot = sum((y - mean_y) ** 2 for y in ys)
        r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else 1.0  # 常数序列视为完美拟合
        return slope, r2

    def check(
        self, signal_name: str, value: float, timestamp: float, **kwargs
    ) -> AnomalyResult | None:
        if signal_name != self.signal_name:
            return None

        self._window.append((timestamp, value))
        if len(self._window) < self.window_size:
            return None  # 窗口未满不谈趋势

        fitted = self._fit()
        if fitted is None:
            return None
        slope, r2 = fitted

        if self.direction == "falling":
            violated = slope <= -self.min_slope
        else:
            violated = slope >= self.min_slope
        if not violated or r2 < self.min_r2:
            return None

        overshoot = abs(slope) / self.min_slope  # 触发时 >= 1.0
        score = min(1.0, (overshoot - 1.0) * 0.6 + 0.4)
        span = self._window[-1][0] - self._window[0][0]

        return AnomalyResult(
            is_anomalous=True,
            score=score,
            rule_name=self.name,
            signal_name=signal_name,
            reason=(
                f"持续{'下降' if self.direction == 'falling' else '上升'}趋势: "
                f"斜率 {slope:.3f}{self.unit}/s（阈值 ±{self.min_slope}），"
                f"R²={r2:.3f}，窗口跨度 {span:.1f}s"
            ),
            details={
                "slope": slope,
                "r2": r2,
                "min_slope": self.min_slope,
                "min_r2": self.min_r2,
                "direction": self.direction,
                "window_span_sec": span,
            },
        )

    def reset(self) -> None:
        self._window.clear()


@dataclass
class _SubHit:
    """CompositeRule 记录的一次子规则命中"""

    timestamp: float
    result: AnomalyResult


class CompositeRule(DetectionRule):
    """复合规则: 多个子条件在关联时间窗内**同时满足**才触发

    热失控前兆从来不是单一信号的事：温升快可能是快充，压差大可能是
    一致性老化——单看都是 warning 级；但「温升快 + 压差大」在几秒内
    同时出现，就是内短路发展期的典型画像，必须报 critical。
    这是现有规则引擎（各规则独立评估单信号）没有的组合能力。

    实现要点:
    - 子规则在构造时 deepcopy：有状态子规则（RateOfChangeRule 等）
      不会与引擎顶层的同类实例共享 _prev_value 而互相污染
    - check() 把每个 (signal, value, ts) 转发给所有子规则，
      并对 ConsistencyRule 子规则转发 update_reference（引擎只喂
      自己直属的 ConsistencyRule，不会管复合规则内部的）
    - require="all": 每个子规则在 correlation_sec 内都有命中才触发；
      require="any": 任一子规则命中即触发（退化为并集，慎用）
    - 只在「本次调用有子规则新命中」的评估上触发：命中进入关联窗后，
      不再被无关信号反复带发；条件持续时子规则每帧再命中，复合随之再触发
    - 触发分数 = 0.6 + 0.4*avg(子分数)，保证 >=0.6 → AnomalyScorer
      判 critical；子分数越高、复合分越高，封顶 1.0
    """

    def __init__(
        self,
        rule_name: str,
        conditions: list[DetectionRule],
        require: str = "all",
        correlation_sec: float = 10.0,
    ):
        if not conditions:
            raise ValueError("conditions 不能为空")
        if require not in ("all", "any"):
            raise ValueError(f"require 必须是 'all' 或 'any'，收到 {require!r}")
        if correlation_sec <= 0:
            raise ValueError(f"correlation_sec 必须为正数，收到 {correlation_sec}")
        self._name = rule_name
        self._conditions: list[DetectionRule] = [copy.deepcopy(c) for c in conditions]
        self.require = require
        self.correlation_sec = correlation_sec
        # 每个子规则一条命中记录队列（只保留关联窗内最新命中）
        self._hits: list[deque[_SubHit]] = [deque(maxlen=4) for _ in self._conditions]

    @property
    def name(self) -> str:
        return self._name

    @property
    def conditions(self) -> list[DetectionRule]:
        """子规则的深拷贝副本（只读用途，改它不影响评估）"""
        return list(self._conditions)

    def check(
        self, signal_name: str, value: float, timestamp: float, **kwargs
    ) -> AnomalyResult | None:
        # 1) 转发给子规则（ConsistencyRule 需要先喂参考信号）
        for rule in self._conditions:
            if isinstance(rule, ConsistencyRule):
                rule.update_reference(signal_name, value)
        fired_now = False
        for i, rule in enumerate(self._conditions):
            result = rule.check(signal_name, value, timestamp, **kwargs)
            if result is not None:
                fired_now = True
                self._hits[i].append(_SubHit(timestamp=timestamp, result=result))

        # 2) 驱逐过期命中
        for dq in self._hits:
            while dq and timestamp - dq[0].timestamp > self.correlation_sec:
                dq.popleft()

        # 3) 组合判定：仅当本次调用有子规则**新命中**才评估。
        #    否则命中进入关联窗后，任何无关信号的每次评估都会重复触发（告警轰炸）。
        #    条件真正持续时（如压差一直超限），对应子规则每帧都会再命中，
        #    复合规则随之每帧再触发——语义等价且更干净。
        if not fired_now:
            return None
        if self.require == "all":
            satisfied = all(dq for dq in self._hits)
        else:
            satisfied = any(dq for dq in self._hits)
        if not satisfied:
            return None

        sub_results = [dq[-1].result for dq in self._hits if dq]
        sub_scores = [r.score for r in sub_results]
        avg_score = sum(sub_scores) / len(sub_scores)
        score = min(1.0, 0.6 + 0.4 * avg_score)

        names = " + ".join(r.rule_name for r in sub_results)
        reasons = "; ".join(f"[{r.rule_name}] {r.reason}" for r in sub_results)
        return AnomalyResult(
            is_anomalous=True,
            score=score,
            rule_name=self.name,
            signal_name=signal_name,
            reason=f"复合条件同时满足（{names}）: {reasons}",
            details={
                "require": self.require,
                "correlation_sec": self.correlation_sec,
                "condition_names": [r.rule_name for r in sub_results],
                "sub_scores": sub_scores,
            },
        )

    def reset(self) -> None:
        for dq in self._hits:
            dq.clear()
        for rule in self._conditions:
            if hasattr(rule, "reset"):
                rule.reset()


def default_thermal_rules() -> list[DetectionRule]:
    """预设热失控前兆规则组（对应 sample_bms_gbt38661.dbc 的信号命名）

    Returns:
        四条规则的**新实例**（每次调用都新建，避免跨引擎共享状态）:
        1. BatteryTemp 上升趋势: 20 点（≈2s@100ms 周期）窗口回归斜率 >= 1°C/s
           且 R²>=0.5（GB 38031 热失控报警的温升判据量级）。用 TrendRule 而非
           单帧变化率：GB/T 38661 温度按 1°C 量化上报，跨整数边界的单帧表观
           速率恒为 10°C/s，与真实升温快慢无关——单帧阈值区分不了 0.18°C/s
           的正常行车温升与 1.5°C/s 的热失控，窗口回归把量化台阶平均掉
        2. MinCellVoltage 2秒内骤降 >= 0.3V（内短路特征）
        3. InsulationResistance 20点窗口斜率 <= -1 kΩ/s 且 R²>=0.5（绝缘持续劣化）
        4. 复合:「BatteryTemp 温升快 + 单体压差 > 0.1V」10秒内同时出现
           → 热失控前兆，critical。温升子条件同样用窗口趋势而非单帧变化率：
           实测单帧版在过充/劣化工况把正常温升的量化台阶误判为"温升快"，
           叠加压差条件后误报 thermal_runaway_precursor（overvolt ×252 /
           degradation ×190 条）；窗口回归晚 ~2s 触发，对前兆类告警可接受
    """
    return [
        # RC8-temp: 此前为 RateOfChangeRule("BatteryTemp", max_rate=1.0)，
        # 健康行驶 30s 稳定误报 critical×5（1°C 量化台阶 / 0.1s 采样间隔
        # = 10°C/s 表观尖峰），见 docstring 第 1 条
        TrendRule(
            "BatteryTemp",
            direction="rising",
            window_size=20,
            min_slope=1.0,
            min_r2=0.5,
            unit="°C",
        ),
        PlungeRule("MinCellVoltage", max_drop=0.3, window_sec=2.0, min_points=2, unit="V"),
        TrendRule(
            "InsulationResistance",
            direction="falling",
            window_size=20,
            min_slope=1.0,
            min_r2=0.5,
            unit="kΩ",
        ),
        CompositeRule(
            "thermal_runaway_precursor",
            conditions=[
                TrendRule(
                    "BatteryTemp",
                    direction="rising",
                    window_size=20,
                    min_slope=1.0,
                    min_r2=0.5,
                    unit="°C",
                ),
                ConsistencyRule(
                    "MaxCellVoltage", "MinCellVoltage", expected_diff=0.0, tolerance=0.1
                ),
            ],
            require="all",
            correlation_sec=10.0,
        ),
    ]
