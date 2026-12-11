"""SOC 荷电状态估计：安时积分 + OCV-SOC 查表 + 标量 EKF 融合 (v1.1-④)。

SOC（State of Charge，还剩多少电）和 SOH（还能用几年）是两回事：
SOC 是分钟级快变量，SOH 是天/月级慢变量。本模块解决 SOC 估计的
经典三难问题——

1. 安时积分（库仑计数）：SOC(t) = SOC(0) + ∫I·dt / Q_eff。
   优点是不依赖电池状态、动态响应快；缺点是电流传感器偏差会
   随时间积分成漂移（+2A 偏差在 100Ah 包上每小时漂 2%），
   且初始值错了就永远错下去。
2. OCV-SOC 查表：静置时端电压≈开路电压，OCV 与 SOC 有确定的
   单调映射。优点是绝对基准、不漂移；缺点是负载下极化电压+IR
   压降会污染端电压（大电流时读数不可信），且磷酸铁锂平台区
   OCV 几乎不变（本表按三元锂 NMC 建模）。
3. BMS 自报 SOC_Display：现成但那是 BMS 自己的估计——本模块刻意不把它
   融进估计值（否则就丧失了独立性，再也查不出"BMS 的 SOC 在说谎"），
   只用作冷启动初始化的兜底 + 独立偏差监控（soc_disagreement 告警）。

安时积分与 OCV 两路用标量 EKF（扩展卡尔曼滤波）融合：
- 预测步：安时积分推进状态，过程噪声 P 随时间增长（表达漂移不确定性）
- 更新步：OCV 映射 SOC 作为观测，卡尔曼增益 K=P/(P+r)
  自动按不确定度分配信任——P 大（刚起步/刚跳变）时信观测，
  P 小（积分稳定）时信预测
- 大电流时观测方差膨胀（load_variance_inflation），极化污染自动降权

与 v1.1-③ SOH 的联动：有效容量 Q_eff = 额定容量 × SOH × 温度因子。
电池老化容量缩水后，同样的安时数对应更大的 SOC 变化——SOH 0.8 的
旧电池放电 80Ah 就空了，不知道 SOH 的估计器会虚报 20% 电量。
soh_provider 惰性回调设计：SOH 还没估出来（ResistanceTracker 样本
不够）时自动回退 1.0，不阻塞 SOC 冷启动。

工程决策记录：
- 纯 stdlib（math/dataclasses），与 soh_estimator/thermal_rules 一致，
  标量 EKF 三行公式不需要 numpy
- 电流符号约定跟随项目 DBC 夹具：负值=放电（PackCurrent -100A 为放电
  工况），discharge_negative=False 可翻转
- 时间乱序（dt<0）忽略、超长断档（dt>max_step_sec）不做积分只膨胀 P：
  断电几小时后库仑积分毫无意义，宁可让下一次 OCV 观测重新收敛
- clamp [0,100] 只夹值不夹 P：越界通常是初始值错误或深度老化，
  保留大方差让观测更新能把它拉回来（防积分饱和 windup）

对应文档：knowledge_guide.md 第十四章。
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

__all__ = [
    "OCV_SOC_CURVE",
    "TEMP_CAPACITY_CURVE",
    "OcvLookup",
    "SocEstimate",
    "SocEstimator",
    "temperature_capacity_factor",
]

# 三元锂 NMC 单体 OCV-SOC 曲线（电压 V, SOC %），严格单调递增。
# 两端陡、中间缓的形状来自电化学本身；磷酸铁锂 LFP 平台区（3.2~3.3V
# 横贯 20%~80% SOC）用本表会严重失真，换化学体系须换曲线。
OCV_SOC_CURVE: list[tuple[float, float]] = [
    (3.00, 0.0),
    (3.30, 2.0),
    (3.50, 5.0),
    (3.60, 10.0),
    (3.65, 20.0),
    (3.70, 30.0),
    (3.75, 40.0),
    (3.80, 50.0),
    (3.85, 60.0),
    (3.92, 70.0),
    (4.00, 80.0),
    (4.10, 90.0),
    (4.20, 100.0),
]

# 温度-可用容量因子曲线（温度 °C, 容量比例）。低温下电解液电导率与
# 锂离子扩散速率下降，可用容量缩水；25°C 以上按 1.0 计（高温容量
# 略增但加速老化，那笔账记在 SOH 的温度一致性子项里，不在这里重复）。
TEMP_CAPACITY_CURVE: list[tuple[float, float]] = [
    (-20.0, 0.75),
    (0.0, 0.90),
    (25.0, 1.00),
]


def _interp(x: float, curve: list[tuple[float, float]]) -> float:
    """在单调递增的 (x, y) 折线上做线性插值，两端 clamp。"""
    if x <= curve[0][0]:
        return curve[0][1]
    if x >= curve[-1][0]:
        return curve[-1][1]
    for (x0, y0), (x1, y1) in zip(curve, curve[1:]):
        if x0 <= x <= x1:
            t = (x - x0) / (x1 - x0)
            return y0 + t * (y1 - y0)
    return curve[-1][1]  # pragma: no cover - 单调性已校验，不可达


def temperature_capacity_factor(temp_c: float) -> float:
    """温度 → 可用容量比例因子（0.75 ~ 1.0）。"""
    return _interp(temp_c, TEMP_CAPACITY_CURVE)


class OcvLookup:
    """OCV-SOC 双向线性插值查表。"""

    def __init__(self, curve: list[tuple[float, float]] | None = None) -> None:
        points = curve if curve is not None else OCV_SOC_CURVE
        if len(points) < 2:
            raise ValueError("OCV 曲线至少需要 2 个点")
        for i in range(1, len(points)):
            if points[i][0] <= points[i - 1][0] or points[i][1] <= points[i - 1][1]:
                raise ValueError(
                    f"OCV 曲线必须严格单调递增，第 {i} 段违反: "
                    f"{points[i - 1]} -> {points[i]}"
                )
        self._curve = list(points)

    @property
    def curve(self) -> list[tuple[float, float]]:
        return list(self._curve)

    @property
    def voltage_range(self) -> tuple[float, float]:
        return self._curve[0][0], self._curve[-1][0]

    def soc_from_ocv(self, ocv: float) -> float | None:
        """OCV(V) → SOC(%)。超出曲线电压范围返回 None（不敢外推）。

        低于 3.0V 可能是过放故障而非低电量，高于 4.2V 可能是充电
        过压或测量故障——两种情况外推出 0%/100% 都会误导上层，
        宁可返回 None 让本次观测作废。
        """
        v_lo, v_hi = self.voltage_range
        if ocv < v_lo or ocv > v_hi:
            return None
        return _interp(ocv, self._curve)

    def ocv_from_soc(self, soc: float) -> float:
        """SOC(%) → OCV(V)，反向插值（曲线对 SOC 同样单调）。"""
        clamped = max(0.0, min(100.0, soc))
        reversed_curve = [(s, v) for v, s in self._curve]
        return _interp(clamped, reversed_curve)


@dataclass
class SocEstimate:
    """一次 SOC 估计快照。"""

    soc: float                      # EKF 融合结果 %
    timestamp: float
    variance: float                 # 当前状态方差 P（σ=√P，单位 %）
    kalman_gain: float              # 最近一次观测更新的增益 K
    soc_ocv: float | None = None    # 最近一次 OCV 观测映射的 SOC %
    soc_display: float | None = None  # 最近一次 BMS 自报值 %
    soh_used: float = 1.0           # 有效容量所用的 SOH
    temp_factor: float = 1.0        # 有效容量所用的温度因子
    corrections: int = 0            # 累计 IR 压降修正次数
    initialized_by: str = ""        # "ocv" / "display" / "initial"


@dataclass
class _UpdateStats:
    coulomb_steps: int = 0
    ocv_updates: int = 0
    display_observations: int = 0
    gaps: int = 0            # 超长断档次数（跳过积分、膨胀 P）
    out_of_order: int = 0    # 时间乱序忽略次数
    ocv_rejected: int = 0    # OCV 超出曲线范围拒绝次数
    ir_corrections: int = 0
    clamped_steps: int = 0
    disagreement_events: int = 0


class SocEstimator:
    """标量 EKF 的 SOC 估计器：安时积分预测 + OCV/Display 观测更新。

    用法::

        est = SocEstimator(rated_capacity_ah=100.0,
                           soh_provider=lambda: soh_est.soh)
        est.observe_current(-85.0, t)            # 预测步（放电 85A）
        est.observe_cell_voltage(3.79, t, current_a=-85.0)   # OCV 观测
        est.observe_display_soc(52.0, t)         # 仅偏差监控，不进融合（保持独立）
        est.soc                                  # → 融合 SOC %
    """

    def __init__(
        self,
        rated_capacity_ah: float,
        initial_soc: float | None = None,
        initial_variance: float = 25.0,
        process_noise_per_sec: float = 1e-4,
        ocv_measurement_variance: float = 4.0,
        load_variance_inflation: float = 4.0,
        quiet_current_a: float = 5.0,
        cell_resistance_mohm: float = 1.0,
        max_step_sec: float = 300.0,
        gap_variance: float = 25.0,
        soh_provider: Callable[[], float | None] | None = None,
        ocv_curve: list[tuple[float, float]] | None = None,
        discharge_negative: bool = True,
        disagreement_threshold_pct: float = 10.0,
        disagreement_frames: int = 5,
    ) -> None:
        """
        Args:
            rated_capacity_ah: 额定容量（Ah），必须 > 0
            initial_soc: 初始 SOC %；None 表示冷启动，等第一次 OCV/Display
                观测来初始化（推荐——冷启动时 OCV 是唯一诚实的基准）
            initial_variance: 初始/初始化方差 P0（%²），25 即 σ=5%
            process_noise_per_sec: 过程噪声速率（%²/s），表达安时积分漂移。
                1e-4 → 每小时方差 +0.36（σ 缓慢增长），观测更新会把它压回去
            ocv_measurement_variance: OCV 观测方差 r（%²），4 即 σ=2%
            load_variance_inflation: |I| > quiet_current_a 时观测方差膨胀倍数
                （极化电压污染 OCV 映射，自动降权）
            quiet_current_a: 小电流判定阈值（A）
            cell_resistance_mohm: 单体直流内阻（mΩ），用于端电压→OCV 修正。
                串联包单体电流=包电流，V_ocv = V_cell - I×R
            max_step_sec: 单步最大积分时长（s）。超过视为数据断档：
                不积分、P 重置为 gap_variance、计入 stats.gaps
            gap_variance: 断档后的方差（不确定性回到冷启动水平）
            soh_provider: 惰性回调返回当前 SOH（0~1）或 None。
                与 SohEstimator 联动：Q_eff = rated × SOH × temp_factor
            ocv_curve: 自定义 OCV-SOC 曲线，默认三元锂 OCV_SOC_CURVE
            discharge_negative: True=负电流为放电（项目 DBC 夹具约定）；
                False=正电流为放电（部分 J1939 厂商约定）
            disagreement_threshold_pct: 估计值与 SOC_Display 偏差告警阈值（%）
            disagreement_frames: 连续超阈值帧数，达到才出告警（去抖）
        """
        if rated_capacity_ah <= 0:
            raise ValueError(f"rated_capacity_ah 必须为正数，得到 {rated_capacity_ah}")
        if initial_soc is not None and not 0.0 <= initial_soc <= 100.0:
            raise ValueError(f"initial_soc 必须在 [0, 100]，得到 {initial_soc}")
        for name, value in [
            ("initial_variance", initial_variance),
            ("process_noise_per_sec", process_noise_per_sec),
            ("ocv_measurement_variance", ocv_measurement_variance),
            ("load_variance_inflation", load_variance_inflation),
            ("max_step_sec", max_step_sec),
            ("gap_variance", gap_variance),
        ]:
            if value <= 0:
                raise ValueError(f"{name} 必须为正数，得到 {value}")
        if load_variance_inflation < 1.0:
            raise ValueError(f"load_variance_inflation 必须 >= 1，得到 {load_variance_inflation}")
        if quiet_current_a < 0:
            raise ValueError(f"quiet_current_a 不能为负，得到 {quiet_current_a}")
        if cell_resistance_mohm < 0:
            raise ValueError(f"cell_resistance_mohm 不能为负，得到 {cell_resistance_mohm}")
        if not 0.0 < disagreement_threshold_pct <= 100.0:
            raise ValueError(
                f"disagreement_threshold_pct 必须在 (0, 100]，得到 {disagreement_threshold_pct}"
            )
        if disagreement_frames < 1:
            raise ValueError(f"disagreement_frames 必须 >= 1，得到 {disagreement_frames}")

        self.rated_capacity_ah = float(rated_capacity_ah)
        self.initial_variance = float(initial_variance)
        self.process_noise_per_sec = float(process_noise_per_sec)
        self.ocv_measurement_variance = float(ocv_measurement_variance)
        self.load_variance_inflation = float(load_variance_inflation)
        self.quiet_current_a = float(quiet_current_a)
        self.cell_resistance_mohm = float(cell_resistance_mohm)
        self.max_step_sec = float(max_step_sec)
        self.gap_variance = float(gap_variance)
        self.discharge_negative = bool(discharge_negative)
        self.disagreement_threshold_pct = float(disagreement_threshold_pct)
        self.disagreement_frames = int(disagreement_frames)

        self._ocv = OcvLookup(ocv_curve)
        self._soh_provider = soh_provider

        self._soc: float | None = initial_soc
        self._var: float = float(initial_variance)
        self._initialized_by = "initial" if initial_soc is not None else ""
        self._last_ts: float | None = None
        self._gain: float = 0.0
        self._last_soc_ocv: float | None = None
        self._last_soc_display: float | None = None
        self._last_soh_used: float = 1.0
        self._last_temp_factor: float = 1.0
        self._disagree_run: int = 0
        self._disagree_pending: dict | None = None
        self._stats = _UpdateStats()

    # ------------------------------------------------------------------ 预测

    def _effective_capacity_ah(self, temp_c: float | None) -> tuple[float, float, float]:
        """(有效容量 Ah, 所用 SOH, 温度因子)。SOH 未知时回退 1.0。"""
        soh = 1.0
        if self._soh_provider is not None:
            provided = self._soh_provider()
            if provided is not None and 0.0 < provided <= 1.0:
                soh = float(provided)
        temp_factor = 1.0 if temp_c is None else temperature_capacity_factor(temp_c)
        return self.rated_capacity_ah * soh * temp_factor, soh, temp_factor

    def observe_current(
        self, current_a: float, timestamp: float, temp_c: float | None = None
    ) -> bool:
        """安时积分预测步。电流符号按 discharge_negative 约定解释。

        Returns:
            是否执行了积分（未初始化/乱序/断档都返回 False，
            但断档会膨胀方差——返回 False 不代表什么都没发生）。
        """
        if self._soc is None:
            self._last_ts = timestamp
            return False
        if self._last_ts is None:
            self._last_ts = timestamp
            return False

        dt = timestamp - self._last_ts
        if dt < 0:
            # 乱序帧：不积分也不回拨时钟，防止后到的旧帧污染状态
            self._stats.out_of_order += 1
            return False
        self._last_ts = timestamp
        if dt == 0:
            return False
        if dt > self.max_step_sec:
            # 断档：几小时没数据，积分是编故事；不确定性回到冷启动水平，
            # 等下一次 OCV 观测重新收敛
            self._stats.gaps += 1
            self._var = max(self._var, self.gap_variance)
            return False

        q_eff, soh, temp_factor = self._effective_capacity_ah(temp_c)
        self._last_soh_used = soh
        self._last_temp_factor = temp_factor

        # 放电使 SOC 下降：discharge_negative=True 时 I<0 为放电，
        # delta 直接跟随 I 的符号（I<0 → delta<0 → SOC 降）；
        # False 时正电流为放电，需翻转符号
        sign = 1.0 if self.discharge_negative else -1.0
        delta = sign * current_a * dt / (q_eff * 3600.0) * 100.0
        new_soc = self._soc + delta
        clamped = max(0.0, min(100.0, new_soc))
        if clamped != new_soc:
            self._stats.clamped_steps += 1
        self._soc = clamped
        # 过程噪声：不确定性随积分时长线性增长
        self._var += self.process_noise_per_sec * dt
        self._stats.coulomb_steps += 1
        return True

    # ------------------------------------------------------------------ 更新

    def _kalman_update(self, z: float, r: float) -> None:
        """标量卡尔曼更新：K=P/(P+r)，x+=K(z-x)，P=(1-K)P。"""
        assert self._soc is not None
        p = self._var
        k = p / (p + r)
        self._soc = max(0.0, min(100.0, self._soc + k * (z - self._soc)))
        self._var = (1.0 - k) * p
        self._gain = k

    def observe_cell_voltage(
        self,
        voltage_v: float,
        timestamp: float,
        current_a: float = 0.0,
        temp_c: float | None = None,
    ) -> bool:
        """单体端电压观测：IR 修正 → OCV 查表 → EKF 更新。

        未初始化时直接用 OCV 映射值冷启动（方差 = initial_variance）。
        大电流（|I| > quiet_current_a）时观测方差按
        load_variance_inflation 膨胀——极化电压让 OCV 映射失真，自动降权。

        Args:
            voltage_v: 单体端电压（如 MaxCellVoltage/MinCellVoltage 均值）
            current_a: 同帧包电流，用于 IR 修正（V_ocv = V - I×R，
                放电 I<0 时修正量为正，把负载下被拉低的端电压抬回 OCV）
            temp_c: 同帧电池温度（可选，仅记录用）

        Returns:
            是否完成了一次观测更新（OCV 超范围拒绝时 False）。
        """
        # IR 修正：端电压 = OCV + I×R（I 按放电为负约定），故 OCV = V - I×R
        ocv_est = voltage_v - current_a * self.cell_resistance_mohm * 1e-3
        corrected = abs(current_a) * self.cell_resistance_mohm * 1e-3 > 1e-9
        if corrected:
            self._stats.ir_corrections += 1

        z = self._ocv.soc_from_ocv(ocv_est)
        if z is None:
            # 过放/过压/测量故障区间，不敢外推，本次观测作废
            self._stats.ocv_rejected += 1
            return False

        self._last_soc_ocv = z
        if self._soc is None:
            self._soc = max(0.0, min(100.0, z))
            self._var = self.initial_variance
            self._initialized_by = "ocv"
            self._last_ts = timestamp
            return True

        r = self.ocv_measurement_variance
        if abs(current_a) > self.quiet_current_a:
            r *= self.load_variance_inflation
        self._kalman_update(z, r)
        self._stats.ocv_updates += 1
        if self._last_ts is None or timestamp > self._last_ts:
            self._last_ts = timestamp
        return True

    def observe_display_soc(self, soc_display: float, timestamp: float) -> bool:
        """BMS 自报 SOC_Display：冷启动兜底 + 独立偏差监控（不参与 EKF 融合）。

        设计决策：刻意不把 SOC_Display 当观测融进估计值。本估计器的价值
        在于它是 BMS 之外的独立交叉验证——如果把 BMS 自己的 SOC 也吸进来，
        估计值会向它收敛，独立性丧失，就再也查不出"BMS 的 SOC 卡死/说谎"
        这类故障了。独立估计只由安时积分 + OCV 两路锚定。

        偏差监控：每帧记录 |独立估计 - 自报值|，连续 disagreement_frames 帧
        超过 disagreement_threshold_pct 时挂起一条告警，由
        take_disagreement_alert() 消费（语义：二者持续对不上，至少有一个
        在说谎——BMS SOC 故障或本估计器失准，都值得查）。

        Returns:
            是否用本帧完成了冷启动初始化（已初始化时恒为 False，
            因为 display 不更新状态，只做监控）。
        """
        if self._soc is None:
            # 冷启动兜底：连 OCV 都还没有时，先信 BMS 读数，
            # 后续 OCV 观测会把它纠偏（初始化方差较大，留给观测收敛空间）
            self._soc = max(0.0, min(100.0, soc_display))
            self._var = self.initial_variance
            self._initialized_by = "display"
            self._last_ts = timestamp
            self._last_soc_display = soc_display
            self._stats.display_observations += 1
            return True

        deviation = abs(self._soc - soc_display)
        self._last_soc_display = soc_display
        self._stats.display_observations += 1
        if deviation > self.disagreement_threshold_pct:
            self._disagree_run += 1
            if (
                self._disagree_run >= self.disagreement_frames
                and self._disagree_pending is None
            ):
                self._stats.disagreement_events += 1
                self._disagree_pending = {
                    "estimated_soc": round(self._soc, 2),
                    "reported_soc": round(soc_display, 2),
                    "deviation_pct": round(deviation, 2),
                    "frames": self._disagree_run,
                    "threshold_pct": self.disagreement_threshold_pct,
                    "message": (
                        f"BMS 自报 SOC {soc_display:.1f}% 与独立估计 {self._soc:.1f}% "
                        f"连续 {self._disagree_run} 帧偏差超 {self.disagreement_threshold_pct:.0f}%"
                    ),
                }
        else:
            self._disagree_run = 0

        if self._last_ts is None or timestamp > self._last_ts:
            self._last_ts = timestamp
        return False

    def take_disagreement_alert(self) -> dict | None:
        """取出挂起的 SOC 偏差告警（消费式：取过即清，重新计数）。"""
        alert = self._disagree_pending
        if alert is not None:
            self._disagree_pending = None
            self._disagree_run = 0
        return alert

    # ------------------------------------------------------------------ 输出

    @property
    def soc(self) -> float | None:
        """当前融合 SOC %；尚未初始化时 None。"""
        return self._soc

    @property
    def variance(self) -> float:
        """当前状态方差 P（%²）。σ=√P。"""
        return self._var

    @property
    def sigma(self) -> float:
        """当前估计标准差 σ=√P（%），直观的不确定度。"""
        return math.sqrt(self._var)

    @property
    def initialized(self) -> bool:
        return self._soc is not None

    def estimate(self, timestamp: float = 0.0) -> SocEstimate | None:
        """当前状态快照；未初始化返回 None。"""
        if self._soc is None:
            return None
        return SocEstimate(
            soc=round(self._soc, 3),
            timestamp=timestamp,
            variance=round(self._var, 6),
            kalman_gain=round(self._gain, 6),
            soc_ocv=self._last_soc_ocv,
            soc_display=self._last_soc_display,
            soh_used=self._last_soh_used,
            temp_factor=self._last_temp_factor,
            corrections=self._stats.ir_corrections,
            initialized_by=self._initialized_by,
        )

    @property
    def stats(self) -> dict:
        """诊断汇总（管道 stats 透出用）。"""
        return {
            "soc": None if self._soc is None else round(self._soc, 3),
            "sigma": round(self.sigma, 3),
            "initialized_by": self._initialized_by or None,
            "coulomb_steps": self._stats.coulomb_steps,
            "ocv_updates": self._stats.ocv_updates,
            "display_observations": self._stats.display_observations,
            "gaps": self._stats.gaps,
            "out_of_order": self._stats.out_of_order,
            "ocv_rejected": self._stats.ocv_rejected,
            "ir_corrections": self._stats.ir_corrections,
            "clamped_steps": self._stats.clamped_steps,
            "disagreement_events": self._stats.disagreement_events,
            "disagreement_run": self._disagree_run,
        }

    def reset(self, initial_soc: float | None = None) -> None:
        """回到冷启动状态（换电池/换车/长时间离线后调用）。"""
        self._soc = initial_soc
        self._var = self.initial_variance
        self._initialized_by = "initial" if initial_soc is not None else ""
        self._last_ts = None
        self._gain = 0.0
        self._last_soc_ocv = None
        self._last_soc_display = None
        self._disagree_run = 0
        self._disagree_pending = None
        self._stats = _UpdateStats()
