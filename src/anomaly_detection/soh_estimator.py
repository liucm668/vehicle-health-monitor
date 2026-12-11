"""电池健康度评估 SOH (v1.1-③)

SOH (State of Health) = 电池当前状态相对出厂新品的健康程度。
行业惯例: 动力电池 SOH 低于 80% 即达到退役/梯次利用线（GB/T 34015）。

直接测容量需要完整充放电循环，实车工况很少具备，因此工程上采用
**多特征加权在线估计**。本模块使用五个可从 BMS 报文直接获得（或间接
拟合）的特征，对应 sample_bms_gbt38661.dbc 的信号命名：

  子项              权重   数据来源
  ───────────────  ─────  ─────────────────────────────────────
  resistance        0.35  PackVoltage/PackCurrent 最小二乘拟合内阻
  cycles            0.30  BatteryCycleCount 经验保持率曲线
  cell_consistency  0.20  MaxCellVoltage-MinCellVoltage 压差
  temp_consistency  0.05  MaxBatteryTemp-MinBatteryTemp 温差
  insulation        0.10  InsulationResistance 对数映射

为什么内阻权重最高：内阻上升是电芯老化**最硬的物理指标**（SEI 膜增厚、
活性材料损失都直接反映为欧姆内阻与极化内阻上升），且可以在线拟合——
不同电流下的端电压差 ΔV = ΔI · R，对 (I, V) 样本做最小二乘即得。

设计约束（与 alarm_manager / thermal_rules 同一原则）:
- 纯 stdlib，零第三方依赖
- 每个子项独立打分 0~1，**特征缺失时权重自动重归一化**——刚接入总线、
  内阻还没拟合出来时也能给出部分特征的初步评估
- EMA 平滑防止单帧毛刺把 SOH 打跳（SOH 是慢变量，不该跟着瞬时工况抖）
- 评估有最小间隔（maybe_evaluate），高频帧流下不浪费算力
- 等级四档: >=90% healthy / >=80% attention / >=70% degraded / <70% replace
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field

__all__ = [
    "SOH_GRADES",
    "SohBaseline",
    "SohScore",
    "ResistanceTracker",
    "SohEstimator",
    "capacity_retention_from_cycles",
]

# 等级分档阈值（SOH >= 阈值 → 该等级），从高到低判定
SOH_GRADES: list[tuple[float, str]] = [
    (0.9, "healthy"),
    (0.8, "attention"),
    (0.7, "degraded"),
    (0.0, "replace"),
]


def _clamp01(x: float) -> float:
    return max(0.0, min(1.0, x))


def capacity_retention_from_cycles(
    cycles: float, rated_cycles: float = 2000, eol_retention: float = 0.8
) -> float:
    """循环次数 → 容量保持率（经验线性劣化模型）

    从 1.0 线性衰减，rated_cycles 次时到达 eol_retention，之后保持
    （超出额定循环按 EOL 保持率计——继续线性衰减会把重度使用的车
    直接打成负分，而实际电芯退化后期是趋缓的长尾）。

    Args:
        cycles: 充放电循环次数（>=0）
        rated_cycles: 额定循环寿命（>0），默认 2000 次
        eol_retention: 寿命终点保持率（0<x<=1），默认 0.8（退役线）

    Raises:
        ValueError: 参数越界
    """
    if cycles < 0:
        raise ValueError(f"cycles 不能为负数，收到 {cycles}")
    if rated_cycles <= 0:
        raise ValueError(f"rated_cycles 必须为正数，收到 {rated_cycles}")
    if not 0 < eol_retention <= 1:
        raise ValueError(f"eol_retention 必须在 (0, 1] 内，收到 {eol_retention}")
    progress = min(1.0, cycles / rated_cycles)
    return 1.0 - (1.0 - eol_retention) * progress


@dataclass
class SohBaseline:
    """SOH 评估基线：出厂健康值 + 判废阈值

    每个特征一对 (healthy, failed) 锚点，子项得分在两者之间线性（或
    对数）插值。默认值对应 sample_bms_gbt38661.dbc 描述的 400V 级
    乘用车电池包的典型量级。
    """

    internal_resistance_mohm: float = 150.0  # 出厂整包内阻（毫欧）
    resistance_max_ratio: float = 2.0  # 内阻涨到出厂值的该倍数 → 0 分
    cell_spread_healthy: float = 0.02  # 单体压差健康值 (V)
    cell_spread_failed: float = 0.10  # 单体压差判废值 (V)
    temp_spread_healthy: float = 2.0  # 温差健康值 (°C)
    temp_spread_failed: float = 8.0  # 温差判废值 (°C)
    insulation_healthy_kohm: float = 5000.0  # 绝缘电阻健康值 (kΩ)
    insulation_failed_kohm: float = 500.0  # 绝缘电阻判废值 (kΩ)
    rated_cycles: float = 2000  # 额定循环寿命
    eol_retention: float = 0.8  # 寿命终点容量保持率

    def __post_init__(self) -> None:
        if self.internal_resistance_mohm <= 0:
            raise ValueError(
                f"internal_resistance_mohm 必须为正数，收到 {self.internal_resistance_mohm}"
            )
        if self.resistance_max_ratio <= 1.0:
            raise ValueError(
                f"resistance_max_ratio 必须大于 1（涨到该倍数才判 0 分），"
                f"收到 {self.resistance_max_ratio}"
            )
        if not 0 < self.cell_spread_healthy < self.cell_spread_failed:
            raise ValueError(
                f"压差阈值需满足 0 < healthy < failed，收到 "
                f"{self.cell_spread_healthy} / {self.cell_spread_failed}"
            )
        if not 0 < self.temp_spread_healthy < self.temp_spread_failed:
            raise ValueError(
                f"温差阈值需满足 0 < healthy < failed，收到 "
                f"{self.temp_spread_healthy} / {self.temp_spread_failed}"
            )
        if not 0 < self.insulation_failed_kohm < self.insulation_healthy_kohm:
            raise ValueError(
                f"绝缘阈值需满足 0 < failed < healthy（越高越健康），收到 "
                f"{self.insulation_failed_kohm} / {self.insulation_healthy_kohm}"
            )
        if self.rated_cycles <= 0:
            raise ValueError(f"rated_cycles 必须为正数，收到 {self.rated_cycles}")
        if not 0 < self.eol_retention <= 1:
            raise ValueError(f"eol_retention 必须在 (0, 1] 内，收到 {self.eol_retention}")


@dataclass
class SohScore:
    """一次 SOH 评估的完整结果"""

    soh: float  # 平滑后的总体健康度 0~1
    grade: str  # "healthy" / "attention" / "degraded" / "replace"
    timestamp: float
    components: dict[str, float] = field(default_factory=dict)  # 子项得分 0~1
    weights_used: dict[str, float] = field(default_factory=dict)  # 重归一化后权重
    reasons: list[str] = field(default_factory=list)  # 扣分解释（人话）
    raw_soh: float = 0.0  # EMA 平滑前的本次原始加权值（调试/演示用）


class ResistanceTracker:
    """内阻在线拟合器: 对 (电流, 端电压) 样本做最小二乘

    物理模型: V = OCV - I · R（放电 I>0 端电压下垂，充电 I<0 端电压抬升，
    同一个式子都成立）。对窗口内样本拟合 V 对 I 的斜率 slope，
    内阻 R = -slope（单位 Ω，输出换算为 mΩ）。

    病态防护（拟合可信的两个前提）:
    - 样本数 >= min_samples: 点太少拟合方差大
    - 电流跨度 >= min_current_span: 全部样本挤在同一电流附近时，
      斜率几乎由噪声决定（sxx 趋近 0），此时宁可返回 None 也不给假值
    - |I| < min_abs_current 的样本不收集: 零电流附近 OCV 平台区
      的微小极化会严重扭曲斜率
    """

    def __init__(
        self,
        min_samples: int = 8,
        min_current_span: float = 10.0,
        window_size: int = 200,
        min_abs_current: float = 2.0,
    ):
        if min_samples < 2:
            raise ValueError(f"min_samples 至少为 2，收到 {min_samples}")
        if min_current_span <= 0:
            raise ValueError(f"min_current_span 必须为正数，收到 {min_current_span}")
        if window_size < min_samples:
            raise ValueError(
                f"window_size({window_size}) 不能小于 min_samples({min_samples})"
            )
        if min_abs_current < 0:
            raise ValueError(f"min_abs_current 不能为负数，收到 {min_abs_current}")
        self.min_samples = min_samples
        self.min_current_span = min_current_span
        self.min_abs_current = min_abs_current
        self._window: deque[tuple[float, float]] = deque(maxlen=window_size)

    def observe(self, voltage: float, current: float, timestamp: float = 0.0) -> bool:
        """喂入一个 (端电压, 电流) 样本；被收集返回 True，被过滤返回 False"""
        if abs(current) < self.min_abs_current:
            return False
        self._window.append((current, voltage))
        return True

    @property
    def sample_count(self) -> int:
        return len(self._window)

    @property
    def current_span(self) -> float:
        if not self._window:
            return 0.0
        currents = [p[0] for p in self._window]
        return max(currents) - min(currents)

    def estimate(self) -> float | None:
        """最小二乘拟合内阻，返回毫欧值；样本不足/病态时返回 None"""
        n = len(self._window)
        if n < self.min_samples:
            return None
        xs = [p[0] for p in self._window]  # 电流 I
        ys = [p[1] for p in self._window]  # 端电压 V
        if max(xs) - min(xs) < self.min_current_span:
            return None
        mean_x = sum(xs) / n
        mean_y = sum(ys) / n
        sxx = sum((x - mean_x) ** 2 for x in xs)
        if sxx <= 0:
            return None
        sxy = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys))
        slope = sxy / sxx  # dV/dI，应为负值（内阻压降）
        resistance_ohm = -slope
        if resistance_ohm <= 0:
            return None  # 拟合出负内阻说明数据被工况污染，宁缺毋假
        return resistance_ohm * 1000.0  # Ω → mΩ

    def reset(self) -> None:
        self._window.clear()


DEFAULT_WEIGHTS: dict[str, float] = {
    "resistance": 0.35,
    "cycles": 0.30,
    "cell_consistency": 0.20,
    "temp_consistency": 0.05,
    "insulation": 0.10,
}


class SohEstimator:
    """多特征加权 SOH 估计器（带 EMA 平滑与评估节流）

    用法::

        soh = SohEstimator()
        # 每帧信号喂进来（只收集认识的信号名，其余忽略）
        soh.observe("PackVoltage", 398.5, ts)
        soh.observe("PackCurrent", 32.0, ts)
        ...
        # 周期性评估（自带最小间隔节流，高频调用无副作用）
        score = soh.maybe_evaluate(ts)
        if score is not None:
            print(score.soh, score.grade)

    特征缺失处理: 某子项的输入信号还没出现过（如内阻拟合样本不足、
    还没收到 BatteryCycleCount）时，该子项不参与加权，其余子项权重
    重归一化——保证「有多少数据说多少话」，而不是把缺失误当成满分。
    """

    def __init__(
        self,
        baseline: SohBaseline | None = None,
        weights: dict[str, float] | None = None,
        ema_alpha: float = 0.3,
        min_interval_sec: float = 60.0,
        resistance_tracker: ResistanceTracker | None = None,
    ):
        w = dict(weights) if weights is not None else dict(DEFAULT_WEIGHTS)
        unknown = set(w) - set(DEFAULT_WEIGHTS)
        if unknown:
            raise ValueError(f"未知的 SOH 子项权重: {sorted(unknown)}")
        if any(v < 0 for v in w.values()):
            raise ValueError(f"权重不能为负数: {w}")
        total = sum(w.values())
        if total <= 0:
            raise ValueError(f"权重总和必须为正数，收到 {total}")
        if not 0 < ema_alpha <= 1:
            raise ValueError(f"ema_alpha 必须在 (0, 1] 内，收到 {ema_alpha}")
        if min_interval_sec < 0:
            raise ValueError(f"min_interval_sec 不能为负数，收到 {min_interval_sec}")

        self.baseline = baseline or SohBaseline()
        self.weights = w
        self.ema_alpha = ema_alpha
        self.min_interval_sec = min_interval_sec
        self.resistance_tracker = resistance_tracker or ResistanceTracker()
        # 最近一次看到的信号值: signal_name -> (value, timestamp)
        self._latest: dict[str, tuple[float, float]] = {}
        self._soh: float | None = None  # EMA 平滑后的当前 SOH
        self._last_score: SohScore | None = None
        self._last_eval_ts: float | None = None
        self._evaluations = 0

    # ── 信号采集 ──────────────────────────────────────────────

    def observe(self, signal_name: str, value: float, timestamp: float = 0.0) -> None:
        """喂入一帧信号值。只收集 SOH 关心的信号，其余静默忽略。"""
        if signal_name in ("PackVoltage", "PackCurrent"):
            self._latest[signal_name] = (value, timestamp)
            # 内阻拟合需要同一帧的 (V, I) 对：两个信号时间戳都等于当前帧
            # 才入样。跨帧拿旧 V 配新 I 会污染拟合（电压对不上电流）。
            v_pair = self._latest.get("PackVoltage")
            i_pair = self._latest.get("PackCurrent")
            if (
                v_pair is not None
                and i_pair is not None
                and v_pair[1] == timestamp
                and i_pair[1] == timestamp
            ):
                self.resistance_tracker.observe(v_pair[0], i_pair[0], timestamp)
            return
        if signal_name in (
            "MaxCellVoltage",
            "MinCellVoltage",
            "MaxBatteryTemp",
            "MinBatteryTemp",
            "InsulationResistance",
            "BatteryCycleCount",
        ):
            self._latest[signal_name] = (value, timestamp)

    # ── 子项打分 ──────────────────────────────────────────────

    def _score_resistance(self, reasons: list[str]) -> float | None:
        r = self.resistance_tracker.estimate()
        if r is None:
            return None
        ratio = r / self.baseline.internal_resistance_mohm
        span = self.baseline.resistance_max_ratio - 1.0
        score = _clamp01(1.0 - (ratio - 1.0) / span)
        if ratio > 1.05:  # 涨 5% 以内视为测量噪声，不记入扣分原因
            reasons.append(
                f"内阻 {r:.0f}mΩ 已涨至出厂值({self.baseline.internal_resistance_mohm:.0f}mΩ)"
                f"的 {ratio:.2f} 倍"
            )
        return score

    def _score_cycles(self, reasons: list[str]) -> float | None:
        pair = self._latest.get("BatteryCycleCount")
        if pair is None:
            return None
        cycles = max(0.0, pair[0])
        retention = capacity_retention_from_cycles(
            cycles, self.baseline.rated_cycles, self.baseline.eol_retention
        )
        if retention < 0.999:
            reasons.append(
                f"循环 {cycles:.0f} 次，经验容量保持率 {retention:.1%}"
                f"（额定 {self.baseline.rated_cycles:.0f} 次 → "
                f"{self.baseline.eol_retention:.0%}）"
            )
        return retention

    def _score_spread(
        self,
        max_name: str,
        min_name: str,
        healthy: float,
        failed: float,
        label: str,
        unit: str,
        reasons: list[str],
    ) -> float | None:
        hi = self._latest.get(max_name)
        lo = self._latest.get(min_name)
        if hi is None or lo is None:
            return None
        spread = abs(hi[0] - lo[0])
        score = _clamp01((failed - spread) / (failed - healthy))
        # 相对容差：spread 恰好等于健康值时，浮点减法余数（如 3.85-3.83 =
        # 0.020000000000000018）不应被视为「超过健康值」而记入 reasons
        if spread > healthy * (1.0 + 1e-9):
            reasons.append(
                f"{label} {spread:.2f}{unit} 超过健康值 {healthy:.2f}{unit}"
                f"（判废阈值 {failed:.2f}{unit}）"
            )
        return score

    def _score_insulation(self, reasons: list[str]) -> float | None:
        pair = self._latest.get("InsulationResistance")
        if pair is None:
            return None
        v = pair[0]
        b = self.baseline
        if v <= 0:
            reasons.append("绝缘电阻读数非法(<=0)，按判废处理")
            return 0.0
        if v <= b.insulation_failed_kohm:
            score = 0.0
        elif v >= b.insulation_healthy_kohm:
            score = 1.0
        else:
            # 对数插值: 绝缘电阻的退化是数量级式的（受潮/老化按指数掉）
            score = _clamp01(
                (math.log(v) - math.log(b.insulation_failed_kohm))
                / (math.log(b.insulation_healthy_kohm) - math.log(b.insulation_failed_kohm))
            )
        if score < 1.0:
            reasons.append(
                f"绝缘电阻 {v:.0f}kΩ 低于健康值 {b.insulation_healthy_kohm:.0f}kΩ"
            )
        return score

    # ── 总评 ─────────────────────────────────────────────────

    def evaluate(self, timestamp: float) -> SohScore | None:
        """立即做一次评估。所有特征都缺失时返回 None（无话可说）。"""
        reasons: list[str] = []
        components: dict[str, float] = {}
        scorers = {
            "resistance": lambda: self._score_resistance(reasons),
            "cycles": lambda: self._score_cycles(reasons),
            "cell_consistency": lambda: self._score_spread(
                "MaxCellVoltage",
                "MinCellVoltage",
                self.baseline.cell_spread_healthy,
                self.baseline.cell_spread_failed,
                "单体压差",
                "V",
                reasons,
            ),
            "temp_consistency": lambda: self._score_spread(
                "MaxBatteryTemp",
                "MinBatteryTemp",
                self.baseline.temp_spread_healthy,
                self.baseline.temp_spread_failed,
                "温差",
                "°C",
                reasons,
            ),
            "insulation": lambda: self._score_insulation(reasons),
        }
        for name, fn in scorers.items():
            score = fn()
            if score is not None:
                components[name] = score

        if not components:
            return None  # 一个特征都没有：不评估，也不更新 EMA/间隔

        # 缺失特征 → 剩余权重重归一化
        w_sum = sum(self.weights[k] for k in components)
        weights_used = {k: self.weights[k] / w_sum for k in components}
        raw = sum(components[k] * weights_used[k] for k in components)

        if self._soh is None:
            self._soh = raw  # 首次评估没有历史可平滑
        else:
            self._soh = self.ema_alpha * raw + (1.0 - self.ema_alpha) * self._soh

        grade = SOH_GRADES[-1][1]
        for threshold, name in SOH_GRADES:
            if self._soh >= threshold:
                grade = name
                break

        self._evaluations += 1
        self._last_eval_ts = timestamp
        result = SohScore(
            soh=self._soh,
            grade=grade,
            timestamp=timestamp,
            components=components,
            weights_used=weights_used,
            reasons=reasons,
            raw_soh=raw,
        )
        self._last_score = result
        return result

    def maybe_evaluate(self, timestamp: float) -> SohScore | None:
        """带最小间隔节流的评估: 距上次评估不足 min_interval_sec 返回 None"""
        if self._last_eval_ts is not None:
            if timestamp - self._last_eval_ts < self.min_interval_sec:
                return None
        return self.evaluate(timestamp)

    def to_alert(self, score: SohScore) -> tuple[str, dict] | None:
        """SOH 等级 → 告警映射: degraded→warning, replace→critical, 其余 None"""
        if score.grade not in ("degraded", "replace"):
            return None
        severity = "critical" if score.grade == "replace" else "warning"
        details = {
            "soh": round(score.soh, 4),
            "grade": score.grade,
            "components": {k: round(v, 4) for k, v in score.components.items()},
            "reasons": score.reasons,
        }
        return severity, details

    # ── 状态与重置 ────────────────────────────────────────────

    @property
    def soh(self) -> float | None:
        """当前平滑后的 SOH（尚未评估过则为 None）"""
        return self._soh

    @property
    def grade(self) -> str | None:
        return self._last_score.grade if self._last_score is not None else None

    @property
    def last_score(self) -> SohScore | None:
        return self._last_score

    @property
    def stats(self) -> dict:
        return {
            "evaluations": self._evaluations,
            "soh": round(self._soh, 4) if self._soh is not None else None,
            "grade": self.grade,
            "resistance_samples": self.resistance_tracker.sample_count,
            "signals_seen": sorted(self._latest),
        }

    def reset(self) -> None:
        """清空全部状态（信号缓存/内阻窗口/EMA 历史）"""
        self._latest.clear()
        self.resistance_tracker.reset()
        self._soh = None
        self._last_score = None
        self._last_eval_ts = None
        self._evaluations = 0
