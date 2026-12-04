"""基于Isolation Forest的异常检测模型

为什么选 Isolation Forest?
1. 无监督: 不需要标注数据（车辆异常样本极少，无法做有监督训练）
2. 多维: 同时考虑多个特征的联合分布，捕获规则难以描述的复杂异常
3. 可解释: anomaly_score 反映"孤立难度"，分数越高越异常
4. 轻量: sklearn原生支持，无需GPU，适合嵌入式/边缘部署场景
5. 面试加分: 比简单阈值高级，又不过度复杂（避免被质疑调包）

工作流程:
  训练阶段: 用正常工况数据 fit → 学习"正常"的特征空间分布
  推理阶段: 新数据的特征向量 → predict/score → 异常分数

注意: sklearn的IsolationForest.score_samples返回负值(越小越异常)，
本模块将其转换为 [0, 1] 范围的异常分数(越大越异常)。
"""

from __future__ import annotations

import numpy as np

try:
    from sklearn.ensemble import IsolationForest
    HAS_SKLEARN = True
except ImportError:
    HAS_SKLEARN = False


class IsolationForestDetector:
    """Isolation Forest 异常检测器

    Args:
        contamination: 预期异常比例 (0.01~0.1)
        n_estimators: 树的数量
        max_samples: 每棵树采样的样本数 ("auto" = min(256, n_samples))
        random_state: 随机种子（保证结果可复现）
    """

    FEATURE_NAMES = [
        "mean", "std", "min", "max", "range", "trend", "skewness_proxy", "zscore_latest"
    ]

    def __init__(
        self,
        contamination: float = 0.05,
        n_estimators: int = 100,
        max_samples: str | int = "auto",
        random_state: int = 42,
    ):
        if not HAS_SKLEARN:
            raise ImportError("需要安装 scikit-learn: pip install scikit-learn")

        self.contamination = contamination
        self.model = IsolationForest(
            contamination=contamination,
            n_estimators=n_estimators,
            max_samples=max_samples,
            random_state=random_state,
        )
        self._is_fitted = False
        self._train_sample_count = 0
        self._score_offset: float = 0.0  # For normalizing scores to [0, 1]

    def fit(self, feature_matrix: list[list[float]] | np.ndarray) -> None:
        """用正常数据训练模型

        Args:
            feature_matrix: shape (n_samples, n_features), 每行是一个窗口的特征向量
        """
        X = np.array(feature_matrix, dtype=np.float64)
        if X.ndim != 2:
            raise ValueError(f"Expected 2D array, got {X.ndim}D")

        self.model.fit(X)
        self._is_fitted = True
        self._train_sample_count = X.shape[0]

        # Compute score offset for normalization
        # score_samples returns negative values; more negative = more anomalous
        train_scores = self.model.score_samples(X)
        self._score_offset = float(np.percentile(train_scores, 95))

    def predict(self, feature_vector: list[float] | np.ndarray) -> dict:
        """预测单个样本

        Returns:
            {"is_anomaly": bool, "anomaly_score": float (0~1), "raw_score": float}
        """
        if not self._is_fitted:
            raise RuntimeError("Model not fitted. Call fit() first.")

        X = np.array(feature_vector, dtype=np.float64).reshape(1, -1)
        prediction = self.model.predict(X)[0]  # 1 = normal, -1 = anomaly
        raw_score = self.model.score_samples(X)[0]

        # Normalize to [0, 1]: higher = more anomalous
        # Map raw_score so that _score_offset → 0.0 and very negative → 1.0
        denom = max(abs(self._score_offset), 1e-9)
        normalized = max(0.0, min(1.0, (self._score_offset - raw_score) / denom))

        return {
            "is_anomaly": prediction == -1,
            "anomaly_score": round(normalized, 4),
            "raw_score": round(float(raw_score), 4),
        }

    def predict_batch(self, feature_matrix: list[list[float]] | np.ndarray) -> list[dict]:
        """批量预测"""
        if not self._is_fitted:
            raise RuntimeError("Model not fitted. Call fit() first.")

        X = np.array(feature_matrix, dtype=np.float64)
        predictions = self.model.predict(X)
        raw_scores = self.model.score_samples(X)

        results = []
        for pred, raw in zip(predictions, raw_scores):
            denom = max(abs(self._score_offset), 1e-9)
            normalized = max(0.0, min(1.0, (self._score_offset - raw) / denom))
            results.append({
                "is_anomaly": pred == -1,
                "anomaly_score": round(normalized, 4),
                "raw_score": round(float(raw), 4),
            })
        return results

    @property
    def is_fitted(self) -> bool:
        return self._is_fitted

    @property
    def train_sample_count(self) -> int:
        return self._train_sample_count
