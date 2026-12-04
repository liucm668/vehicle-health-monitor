"""滑动窗口特征工程

将原始时序信号转换为ML模型可用的特征向量。

特征集 (每个窗口生成):
- mean: 窗口均值
- std: 窗口标准差
- min/max: 极值
- range: 极差
- trend: 线性回归斜率 (趋势)
- skewness_proxy: 偏度近似 (mean-median)/std
- zscore_latest: 最新值的z-score

为什么用这些特征?
- mean/std/range: 捕获分布偏移和离散度变化
- trend: 捕获渐变型异常 (如电池缓慢劣化)
- zscore: 标准化后的离群程度，跨信号可比
- 全部是O(1)增量计算，适合实时场景
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field


@dataclass
class FeatureVector:
    """单个窗口的特征向量"""
    signal_name: str
    timestamp: float  # 窗口最后一个数据点的时间戳
    window_size: int
    features: dict[str, float] = field(default_factory=dict)

    def to_list(self, feature_names: list[str]) -> list[float]:
        """按指定顺序转为数值列表（供ML模型输入）"""
        return [self.features.get(name, 0.0) for name in feature_names]

    @staticmethod
    def default_feature_names() -> list[str]:
        return ["mean", "std", "min", "max", "range", "trend", "skewness_proxy", "zscore_latest"]


class SlidingWindowFeatureEngine:
    """滑动窗口特征提取器

    Args:
        window_size: 窗口包含的数据点数
        step_size: 每step_size个新数据点产出一个特征向量
                   (step_size < window_size → 重叠窗口; = window_size → 无重叠)
    """

    FEATURE_NAMES = FeatureVector.default_feature_names()

    def __init__(self, window_size: int = 50, step_size: int = 10):
        self.window_size = window_size
        self.step_size = step_size

        # Per-signal buffers
        self._buffers: dict[str, deque] = {}
        self._timestamps: dict[str, deque] = {}
        self._counts: dict[str, int] = {}

    def update(self, signal_name: str, value: float, timestamp: float) -> FeatureVector | None:
        """喂入一个新数据点，如果窗口满且到达step则返回特征向量"""
        if signal_name not in self._buffers:
            self._buffers[signal_name] = deque(maxlen=self.window_size)
            self._timestamps[signal_name] = deque(maxlen=self.window_size)
            self._counts[signal_name] = 0

        buf = self._buffers[signal_name]
        ts_buf = self._timestamps[signal_name]

        buf.append(value)
        ts_buf.append(timestamp)
        self._counts[signal_name] += 1

        # Only produce features when window is full and at step boundary
        if len(buf) < self.window_size:
            return None
        if self._counts[signal_name] % self.step_size != 0:
            return None

        return self._compute_features(signal_name, list(buf), list(ts_buf))

    def _compute_features(
        self, signal_name: str, values: list[float], timestamps: list[float]
    ) -> FeatureVector:
        """从窗口数据计算特征"""
        n = len(values)
        mean = sum(values) / n
        variance = sum((v - mean) ** 2 for v in values) / max(n - 1, 1)
        std = math.sqrt(variance) if variance > 0 else 0.0
        vmin = min(values)
        vmax = max(values)
        vrange = vmax - vmin

        # Trend: simple linear regression slope
        trend = self._linear_slope(values)

        # Skewness proxy: (mean - median) / std
        sorted_vals = sorted(values)
        if n % 2 == 1:
            median = sorted_vals[n // 2]
        else:
            median = (sorted_vals[n // 2 - 1] + sorted_vals[n // 2]) / 2
        skewness_proxy = (mean - median) / std if std > 1e-9 else 0.0

        # Z-score of latest value
        latest = values[-1]
        zscore_latest = (latest - mean) / std if std > 1e-9 else 0.0

        features = {
            "mean": round(mean, 6),
            "std": round(std, 6),
            "min": round(vmin, 6),
            "max": round(vmax, 6),
            "range": round(vrange, 6),
            "trend": round(trend, 6),
            "skewness_proxy": round(skewness_proxy, 6),
            "zscore_latest": round(zscore_latest, 6),
        }

        return FeatureVector(
            signal_name=signal_name,
            timestamp=timestamps[-1],
            window_size=n,
            features=features,
        )

    @staticmethod
    def _linear_slope(values: list[float]) -> float:
        """最小二乘法计算线性斜率"""
        n = len(values)
        if n < 2:
            return 0.0

        x_mean = (n - 1) / 2.0
        y_mean = sum(values) / n

        numerator = sum((i - x_mean) * (values[i] - y_mean) for i in range(n))
        denominator = sum((i - x_mean) ** 2 for i in range(n))

        if denominator == 0:
            return 0.0
        return numerator / denominator

    def reset(self, signal_name: str | None = None) -> None:
        """重置缓冲区"""
        if signal_name:
            self._buffers.pop(signal_name, None)
            self._timestamps.pop(signal_name, None)
            self._counts.pop(signal_name, None)
        else:
            self._buffers.clear()
            self._timestamps.clear()
            self._counts.clear()

    @property
    def active_signals(self) -> list[str]:
        return list(self._buffers.keys())
