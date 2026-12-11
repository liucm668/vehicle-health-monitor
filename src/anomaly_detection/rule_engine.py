"""基于规则的异常检测引擎

车辆工程中，规则检测是功能安全(ISO 26262)的基础。
每条规则对应一个明确的物理约束或通信协议要求。

规则类型:
1. ThresholdRule: 信号值超出物理合理范围 (如电芯电压>4.2V)
2. RateOfChangeRule: 信号变化率异常 (如SOC 1秒内跳变>5%)
3. ConsistencyRule: 多信号间逻辑不一致 (如PackVoltage≠CellSum)

每条规则返回 AnomalyResult(score, reason)，score∈[0,1]，0=正常，1=确定异常。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


@dataclass
class AnomalyResult:
    """单条异常检测结果"""
    is_anomalous: bool
    score: float  # 0.0 (正常) ~ 1.0 (确定异常)
    rule_name: str
    signal_name: str
    reason: str
    details: dict = field(default_factory=dict)


class DetectionRule(ABC):
    """异常检测规则基类"""

    @property
    @abstractmethod
    def name(self) -> str: ...

    @abstractmethod
    def check(
        self, signal_name: str, value: float, timestamp: float, **kwargs
    ) -> AnomalyResult | None:
        """检查单个数据点

        Returns:
            AnomalyResult if anomaly detected, None if normal
        """
        ...


class ThresholdRule(DetectionRule):
    """阈值规则: 信号值超出 [lower, upper] 范围

    典型应用:
    - 电芯过压: MaxCellVoltage > 4.2V
    - 电池过温: BatteryTemp > 60°C
    - SOC超范围: SOC < 0% or SOC > 100%
    """

    def __init__(
        self,
        signal_name: str,
        lower: float | None = None,
        upper: float | None = None,
        severity_weight: float = 1.0,
    ):
        self.signal_name = signal_name
        self.lower = lower
        self.upper = upper
        self.severity_weight = severity_weight

    @property
    def name(self) -> str:
        bounds = []
        if self.lower is not None:
            bounds.append(f">{self.lower}")
        if self.upper is not None:
            bounds.append(f"<{self.upper}")
        return f"threshold_{self.signal_name}_{'_'.join(bounds)}"

    def check(
        self, signal_name: str, value: float, timestamp: float, **kwargs
    ) -> AnomalyResult | None:
        if signal_name != self.signal_name:
            return None

        violated = False
        reason_parts = []

        if self.lower is not None and value < self.lower:
            violated = True
            overshoot = abs(value - self.lower)
            reason_parts.append(f"低于下限 {self.lower} (偏差 {overshoot:.3f})")

        if self.upper is not None and value > self.upper:
            violated = True
            overshoot = abs(value - self.upper)
            reason_parts.append(f"超过上限 {self.upper} (偏差 {overshoot:.3f})")

        if not violated:
            return None

        # Score based on how far beyond the threshold
        max_overshoot = 0.0
        if self.lower is not None and value < self.lower:
            range_size = (self.upper - self.lower) if self.upper else abs(self.lower) or 1.0
            max_overshoot = max(max_overshoot, abs(value - self.lower) / range_size)
        if self.upper is not None and value > self.upper:
            range_size = (self.upper - self.lower) if self.lower else abs(self.upper) or 1.0
            max_overshoot = max(max_overshoot, abs(value - self.upper) / range_size)

        score = min(1.0, max_overshoot * self.severity_weight)

        return AnomalyResult(
            is_anomalous=True,
            score=score,
            rule_name=self.name,
            signal_name=signal_name,
            reason="; ".join(reason_parts),
            details={"value": value, "lower": self.lower, "upper": self.upper},
        )


class RateOfChangeRule(DetectionRule):
    """变化率规则: 信号在短时间内变化过快

    典型应用:
    - SOC突变: |ΔSOC/Δt| > 5%/s → 可能是BMS估算算法故障
    - 电压骤降: |ΔVoltage/Δt| > 50V/s → 可能是短路前兆
    - 温度飙升: |ΔTemp/Δt| > 10°C/s → 热失控预警
    """

    def __init__(
        self,
        signal_name: str,
        max_rate: float,
        unit: str = "/s",
    ):
        self.signal_name = signal_name
        self.max_rate = max_rate
        self.unit = unit
        self._prev_value: float | None = None
        self._prev_timestamp: float | None = None

    @property
    def name(self) -> str:
        return f"rate_{self.signal_name}_max{self.max_rate}{self.unit}"

    def check(
        self, signal_name: str, value: float, timestamp: float, **kwargs
    ) -> AnomalyResult | None:
        if signal_name != self.signal_name:
            return None

        if self._prev_value is None or self._prev_timestamp is None:
            self._prev_value = value
            self._prev_timestamp = timestamp
            return None

        dt = timestamp - self._prev_timestamp
        if dt <= 0:
            self._prev_value = value
            self._prev_timestamp = timestamp
            return None

        rate = abs(value - self._prev_value) / dt
        self._prev_value = value
        self._prev_timestamp = timestamp

        if rate <= self.max_rate:
            return None

        overshoot_ratio = rate / self.max_rate
        score = min(1.0, (overshoot_ratio - 1.0) * 0.5 + 0.3)

        return AnomalyResult(
            is_anomalous=True,
            score=score,
            rule_name=self.name,
            signal_name=signal_name,
            reason=f"变化率 {rate:.2f}{self.unit} 超过阈值 {self.max_rate}{self.unit}",
            details={"rate": rate, "max_rate": self.max_rate, "dt": dt},
        )

    def reset(self) -> None:
        self._prev_value = None
        self._prev_timestamp = None


class ConsistencyRule(DetectionRule):
    """一致性规则: 多个信号之间的物理关系不成立

    典型应用:
    - PackVoltage ≈ Σ(CellVoltage) ± tolerance
    - SOC与OCV的查表关系
    - 电流方向与充放电状态一致

    简化实现: 检查两个信号的比值/差值是否在合理范围内。
    """

    def __init__(
        self,
        primary_signal: str,
        reference_signal: str,
        expected_ratio: float | None = None,
        expected_diff: float | None = None,
        tolerance: float = 0.1,
    ):
        self.primary_signal = primary_signal
        self.reference_signal = reference_signal
        self.expected_ratio = expected_ratio
        self.expected_diff = expected_diff
        self.tolerance = tolerance
        self._reference_value: float | None = None

    @property
    def name(self) -> str:
        if self.expected_ratio is not None:
            return f"consistency_{self.primary_signal}_ratio_{self.reference_signal}"
        return f"consistency_{self.primary_signal}_diff_{self.reference_signal}"

    def update_reference(self, signal_name: str, value: float) -> None:
        """更新参考信号的最新值"""
        if signal_name == self.reference_signal:
            self._reference_value = value

    def check(
        self, signal_name: str, value: float, timestamp: float, **kwargs
    ) -> AnomalyResult | None:
        if signal_name != self.primary_signal:
            return None
        if self._reference_value is None:
            return None

        ref = self._reference_value

        if self.expected_ratio is not None:
            if ref == 0:
                return None
            actual_ratio = value / ref
            denom = max(abs(self.expected_ratio), 1e-9)
            deviation = abs(actual_ratio - self.expected_ratio) / denom
            if deviation <= self.tolerance:
                return None
            score = min(1.0, deviation / (self.tolerance * 5))
            return AnomalyResult(
                is_anomalous=True,
                score=score,
                rule_name=self.name,
                signal_name=signal_name,
                reason=(
                    f"比值 {actual_ratio:.3f} 偏离期望 "
                    f"{self.expected_ratio:.3f} (偏差 {deviation:.1%})"
                ),
                details={
                    "actual_ratio": actual_ratio,
                    "expected": self.expected_ratio,
                    "ref_value": ref,
                },
            )

        if self.expected_diff is not None:
            actual_diff = value - ref
            deviation = abs(actual_diff - self.expected_diff)
            if deviation <= self.tolerance:
                return None
            score = min(1.0, deviation / (self.tolerance * 5))
            return AnomalyResult(
                is_anomalous=True,
                score=score,
                rule_name=self.name,
                signal_name=signal_name,
                reason=(
                    f"差值 {actual_diff:.3f} 偏离期望 "
                    f"{self.expected_diff:.3f} (偏差 {deviation:.3f})"
                ),
                details={
                    "actual_diff": actual_diff,
                    "expected": self.expected_diff,
                    "ref_value": ref,
                },
            )

        return None


class RuleEngine:
    """规则引擎: 管理多条规则并统一执行

    Usage:
        engine = RuleEngine()
        engine.add_rule(ThresholdRule("MaxCellVoltage", upper=4.2))
        engine.add_rule(RateOfChangeRule("SOC_Display", max_rate=5.0))

        results = engine.evaluate("MaxCellVoltage", 4.35, timestamp=1700000000.0)
    """

    def __init__(self):
        self._rules: list[DetectionRule] = []

    def add_rule(self, rule: DetectionRule) -> None:
        self._rules.append(rule)

    def evaluate(self, signal_name: str, value: float, timestamp: float) -> list[AnomalyResult]:
        """对单个数据点执行所有适用规则"""
        results = []

        # Update consistency rules' references
        for rule in self._rules:
            if isinstance(rule, ConsistencyRule):
                rule.update_reference(signal_name, value)

        # Run all rules
        for rule in self._rules:
            result = rule.check(signal_name, value, timestamp)
            if result is not None:
                results.append(result)

        return results

    def reset(self) -> None:
        """重置有状态规则（如RateOfChangeRule的历史值）

        v1.1-②: 改为鸭子类型识别——任何实现 reset() 的规则都会被重置
        （PlungeRule/TrendRule/CompositeRule）。旧规则中只有
        RateOfChangeRule 有 reset()，行为与之前完全一致。
        """
        for rule in self._rules:
            if hasattr(rule, "reset"):
                rule.reset()

    @property
    def rule_count(self) -> int:
        return len(self._rules)

    @property
    def rule_names(self) -> list[str]:
        return [r.name for r in self._rules]
