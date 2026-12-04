"""异常评分融合 + 告警分级

将规则引擎和ML模型的检测结果融合为统一的异常评分。

融合策略 (加权投票):
  final_score = w_rule * max(rule_scores) + w_ml * ml_score
  - 规则权重更高 (0.6): 可解释、符合标准、误报率低
  - ML权重较低 (0.4): 补充捕获非线性异常

告警分级:
  NORMAL   (score < 0.3): 正常，不产生告警
  WARNING  (0.3 ≤ score < 0.6): 注意，记录日志
  CRITICAL (score ≥ 0.6): 严重异常，立即告警

这个分级对应车辆功能安全中的ASIL等级概念:
  NORMAL → QM (无安全要求)
  WARNING → ASIL-A/B (低/中风险)
  CRITICAL → ASIL-C/D (高/极高风险)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from .rule_engine import AnomalyResult


class AlertLevel(Enum):
    """告警级别"""
    NORMAL = "normal"
    WARNING = "warning"
    CRITICAL = "critical"

    @classmethod
    def from_score(
        cls, score: float, warning_threshold: float = 0.3, critical_threshold: float = 0.6
    ) -> AlertLevel:
        if score >= critical_threshold:
            return cls.CRITICAL
        elif score >= warning_threshold:
            return cls.WARNING
        return cls.NORMAL


@dataclass
class FusedAnomalyResult:
    """融合后的异常检测结果"""
    signal_name: str
    timestamp: float
    final_score: float
    alert_level: AlertLevel
    rule_results: list[AnomalyResult] = field(default_factory=list)
    ml_score: float | None = None
    reasons: list[str] = field(default_factory=list)

    @property
    def is_anomalous(self) -> bool:
        return self.alert_level != AlertLevel.NORMAL

    def summary(self) -> str:
        level_icon = {"normal": "✅", "warning": "⚠️", "critical": "🔴"}
        icon = level_icon.get(self.alert_level.value, "?")
        reasons_str = "; ".join(self.reasons) if self.reasons else "正常"
        return (
            f"{icon} [{self.alert_level.value.upper()}] {self.signal_name} "
            f"score={self.final_score:.3f}: {reasons_str}"
        )


class AnomalyScorer:
    """异常评分融合器

    Args:
        rule_weight: 规则引擎权重 (默认0.6)
        ml_weight: ML模型权重 (默认0.4)
        warning_threshold: WARNING阈值 (默认0.3)
        critical_threshold: CRITICAL阈值 (默认0.6)
    """

    def __init__(
        self,
        rule_weight: float = 0.6,
        ml_weight: float = 0.4,
        warning_threshold: float = 0.3,
        critical_threshold: float = 0.6,
    ):
        self.rule_weight = rule_weight
        self.ml_weight = ml_weight
        self.warning_threshold = warning_threshold
        self.critical_threshold = critical_threshold

    def fuse(
        self,
        signal_name: str,
        timestamp: float,
        rule_results: list[AnomalyResult],
        ml_score: float | None = None,
    ) -> FusedAnomalyResult:
        """融合规则和ML结果

        Args:
            signal_name: 信号名
            timestamp: 时间戳
            rule_results: 规则引擎的检测结果列表（可能为空）
            ml_score: ML模型的异常分数 [0,1]（可能为None，表示ML未参与）
        """
        # Rule component: take the max score from all triggered rules
        max_rule_score = 0.0
        reasons = []
        for r in rule_results:
            if r.score > max_rule_score:
                max_rule_score = r.score
            reasons.append(f"[{r.rule_name}] {r.reason}")

        # Compute final score
        if ml_score is not None:
            # Both sources available: weighted combination
            final_score = self.rule_weight * max_rule_score + self.ml_weight * ml_score
            if ml_score > self.warning_threshold:
                reasons.append(f"[ML] anomaly_score={ml_score:.3f}")
        else:
            # Only rules available
            final_score = max_rule_score

        final_score = max(0.0, min(1.0, final_score))
        alert_level = AlertLevel.from_score(
            final_score, self.warning_threshold, self.critical_threshold
        )

        return FusedAnomalyResult(
            signal_name=signal_name,
            timestamp=timestamp,
            final_score=round(final_score, 4),
            alert_level=alert_level,
            rule_results=rule_results,
            ml_score=ml_score,
            reasons=reasons if reasons else ["所有检测通过"],
        )
