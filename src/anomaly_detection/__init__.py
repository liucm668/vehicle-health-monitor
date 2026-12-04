"""异常检测模块 (P3)

双轨架构:
  ┌─────────────┐    ┌──────────────┐
  │  规则引擎     │    │  ML模型       │
  │ (阈值/速率/   │    │ (Isolation   │
  │  一致性)      │    │  Forest)     │
  └──────┬───────┘    └──────┬───────┘
         │                    │
         └────────┬───────────┘
                  ▼
         ┌────────────────┐
         │  评分融合+告警   │
         │  (加权投票)     │
         └────────────────┘

为什么双轨?
- 规则引擎: 可解释、实时、符合SAE J1939/UDS标准 → 面试时讲"功能安全"
- ML模型: 捕获非线性异常、自适应 → 面试时讲"数据驱动"
- 融合: 两者互补，降低误报率 → 面试时讲"工程落地思维"
"""

from .anomaly_scorer import AlertLevel, AnomalyScorer
from .feature_engine import SlidingWindowFeatureEngine
from .ml_detector import IsolationForestDetector
from .rule_engine import ConsistencyRule, RateOfChangeRule, RuleEngine, ThresholdRule

__all__ = [
    "RuleEngine",
    "ThresholdRule",
    "RateOfChangeRule",
    "ConsistencyRule",
    "IsolationForestDetector",
    "SlidingWindowFeatureEngine",
    "AnomalyScorer",
    "AlertLevel",
]
