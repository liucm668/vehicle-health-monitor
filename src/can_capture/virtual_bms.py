"""虚拟 BMS 数据源：按 sample_bms_gbt38661.dbc 生成 6 报文 CAN 帧流 (v1.1-⑤)。

与 ``VirtualECU`` 的分工：
- ``VirtualECU`` 绑定 sample_powertrain.dbc 的 3 报文（正电流=放电，
  手工位打包）——保留给旧演示与既有测试；
- ``VirtualBms`` 绑定 sample_bms_gbt38661.dbc 的 6 报文（**负电流=
  放电**，GB/T 27930 约定），编码走 :class:`DBCEncoder`，帧字节与
  解码器夹具同源，保证 encode/decode 对称。

两种时钟模式：
- ``realtime=True``（默认）：按 cycle_sec 睡墙钟，时间戳取 time.time()，
  适合 live_monitor 实盘演示；
- ``realtime=False``：虚拟时钟，时间戳从 0 起每周期精确 +cycle_sec，
  不睡眠——测试与冒烟可瞬间跑完 60 秒工况。配合 ``seed`` 完全确定
  （同 seed 同参数 → 帧字节逐一相同）。

故障注入（对齐 v1.1-② 热失控规则组 / v1.1-③ SOH / v1.1-④ SOC）：
- ``thermal_runaway``  温升 1.5°C/s + 压差 0.05V/s 增宽 + MinCellVoltage
  2s 内骤降 0.4V + 绝缘 10s 崩到 300kΩ → 应触发 thermal_runaway_precursor
- ``cell_overvolt``    MaxCellVoltage 5s 爬升到 4.35V（越过 4.2V 阈值）
- ``degradation``      绝缘 10s 降到 800kΩ、循环数 1800、内阻×4、
  压差 0.15V → SOH 缓慢劣化画像
- ``sensor_fault``     SOC_Display 恒偏高 15% → 应触发 soc_disagreement
  （EKF 独立估计 vs BMS 自报对不上）

用法::

    with VirtualBms(scenario="drive", realtime=False, seed=42,
                    duration=60.0, fault_after=30.0,
                    fault_type="sensor_fault") as source:
        for frame in source.stream():
            ...
"""

from __future__ import annotations

import random
import time
from collections.abc import Iterator
from pathlib import Path

from can_parser.dbc_encoder import DBCEncoder
from can_parser.dbc_parser import DBCParser

from .base import CANDataSource, CANFrame

__all__ = ["VirtualBms"]

# 单体 OCV-SOC 曲线（电压 V, SOC %）——anomaly_detection.soc_estimator.
# OCV_SOC_CURVE 的内联副本。刻意复制而非 import：can_capture 是采集层，
# 不应反向依赖 anomaly_detection（依赖方向只能是 pipeline→两者）。
# tests/test_virtual_bms.py 有同步性测试锁死两份曲线逐点一致。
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

# 每周期发送的快报文（状态/电压/温度），与每 SLOW_DIVIDER 周期发送的慢报文
FAST_MESSAGES = ("BMS_STATUS_01", "BMS_VOLTAGE_01", "BMS_TEMP_01")
SLOW_MESSAGES = ("BMS_CHARGE_PARAM_01", "BMS_STOP_CHARGE_01", "CHARGER_STATUS_01")


def _interp(x: float, curve: list[tuple[float, float]]) -> float:
    """在单调递增 (x, y) 折线上线性插值，两端 clamp。"""
    if x <= curve[0][0]:
        return curve[0][1]
    if x >= curve[-1][0]:
        return curve[-1][1]
    for (x0, y0), (x1, y1) in zip(curve, curve[1:]):
        if x0 <= x <= x1:
            t = (x - x0) / (x1 - x0)
            return y0 + t * (y1 - y0)
    return curve[-1][1]  # pragma: no cover - 单调性保证不可达


class VirtualBms(CANDataSource):
    """按 BMS DBC 生成确定性/实时 CAN 帧流的虚拟电池管理单元。"""

    SCENARIOS = ("drive", "charge", "idle", "mixed")
    FAULT_TYPES = ("thermal_runaway", "cell_overvolt", "degradation", "sensor_fault")

    # 电池包物理参数（与 soc_estimator 默认值同一套数量级）
    N_SERIES = 108                 # 串联单体数（108 × ~3.7V ≈ 400V 平台）
    CAPACITY_AH = 60.0             # 额定容量
    CELL_RESISTANCE_MOHM = 1.0     # 单体直流内阻（与 SocEstimator 默认一致）
    BASE_SPREAD_V = 0.02           # 健康单体压差（MaxCell-MinCell）
    BASE_INSULATION_KOHM = 5000.0  # 健康绝缘电阻
    BASE_CYCLE_COUNT = 320         # 历史循环数
    SLOW_DIVIDER = 10              # 慢报文发送分频

    def __init__(
        self,
        dbc_path: str | None = None,
        scenario: str = "drive",
        realtime: bool = True,
        cycle_sec: float = 0.1,
        duration: float | None = None,
        seed: int | None = None,
        fault_after: float | None = None,
        fault_type: str | None = None,
    ) -> None:
        """
        Args:
            dbc_path: BMS DBC 路径；None → data/dbc_files/sample_bms_gbt38661.dbc
            scenario: drive / charge / idle / mixed（20s 一段轮换 drive→idle→charge）
            realtime: True=墙钟节奏 + time.time() 时间戳；False=虚拟时钟不睡眠
            cycle_sec: 每周期秒数（物理积分步长，两种时钟模式相同）
            duration: 虚拟时长上限（秒），到点 stream() 自然结束；None=无限
            seed: 随机种子；给定后同参数实例的帧字节完全一致
            fault_after: 运行到该虚拟秒数时自动注入 fault_type（一次）
            fault_type: 故障类型，见 FAULT_TYPES

        Raises:
            ValueError: scenario / fault_type 非法
        """
        if scenario not in self.SCENARIOS:
            raise ValueError(
                f"未知场景: {scenario!r}，可选 {', '.join(self.SCENARIOS)}"
            )
        if fault_type is not None and fault_type not in self.FAULT_TYPES:
            raise ValueError(
                f"未知故障类型: {fault_type!r}，可选 {', '.join(self.FAULT_TYPES)}"
            )
        if cycle_sec <= 0:
            raise ValueError(f"cycle_sec 必须为正数，收到 {cycle_sec}")
        if dbc_path is None:
            dbc_path = str(
                Path(__file__).resolve().parents[2]
                / "data"
                / "dbc_files"
                / "sample_bms_gbt38661.dbc"
            )
        self.dbc_path = dbc_path
        self.scenario = scenario
        self.realtime = realtime
        self.cycle_sec = cycle_sec
        self.duration = duration
        self.seed = seed
        self.fault_after = fault_after
        self.fault_type = fault_type

        self._rng = random.Random(seed)
        self._encoder: DBCEncoder | None = None
        self._opened = False
        self._fault_active: bool = False
        self._fault_type_active: str | None = None
        self._reset_state()

    # ------------------------------------------------------------------
    # CANDataSource 接口
    # ------------------------------------------------------------------

    def open(self) -> None:
        """解析 DBC、重置仿真状态。重复 open() = 从头重放同一工况。"""
        parser = DBCParser(self.dbc_path)
        encoder = DBCEncoder(parser)
        missing = [
            name for name in (*FAST_MESSAGES, *SLOW_MESSAGES)
            if name not in encoder.message_names
        ]
        if missing:
            raise RuntimeError(
                f"DBC 缺少 VirtualBms 所需报文: {', '.join(missing)}"
                f"（{self.dbc_path}）"
            )
        self._encoder = encoder
        self._reset_state()
        self._opened = True

    def close(self) -> None:
        self._opened = False

    def stream(self) -> Iterator[CANFrame]:
        """生成帧流：每周期 3 帧快报文，每 SLOW_DIVIDER 周期追加 3 帧慢报文。"""
        if not self._opened:
            self.open()
        assert self._encoder is not None  # open() 已保证
        while True:
            if self.duration is not None and self._clock >= self.duration:
                return
            if (
                self.fault_after is not None
                and not self._fault_active
                and self._clock >= self.fault_after
            ):
                self.inject_fault(self.fault_type)
            cycle_start = time.time()
            self._step()
            ts_base = cycle_start if self.realtime else self._clock
            for name, values in self._cycle_payloads():
                frame = self._encoder.encode(name, values)
                self._frames_sent += 1
                yield CANFrame(
                    frame_id=frame.frame_id,
                    data=frame.data,
                    timestamp=time.time() if self.realtime else ts_base,
                    is_extended=frame.is_extended,
                    channel="vcan0",
                )
            self._clock += self.cycle_sec
            self._cycles += 1
            if self.realtime:
                remain = self.cycle_sec - (time.time() - cycle_start)
                if remain > 0:
                    time.sleep(remain)

    # ------------------------------------------------------------------
    # 故障注入
    # ------------------------------------------------------------------

    def inject_fault(self, fault_type: str | None = None) -> None:
        """注入故障（幂等：已激活时忽略）。fault_type 缺省用构造参数。"""
        fault_type = fault_type or self.fault_type or "cell_overvolt"
        if fault_type not in self.FAULT_TYPES:
            raise ValueError(
                f"未知故障类型: {fault_type!r}，可选 {', '.join(self.FAULT_TYPES)}"
            )
        if self._fault_active:
            return
        self._fault_type_active = fault_type
        self._fault_t0 = self._clock
        self._fault_active = True
        # 快照注入瞬间的状态，故障演化以它为基线
        self._fault_snap_temp = self._temp
        self._fault_snap_cell_v = self._ocv_from_soc(self._soc)
        self._fault_snap_spread = self.BASE_SPREAD_V
        self._fault_snap_ins = self._insulation

    @property
    def fault_active(self) -> bool:
        return self._fault_active

    @property
    def active_fault(self) -> str | None:
        """当前激活的故障类型（未注入为 None）。"""
        return self._fault_type_active if self._fault_active else None

    @property
    def stats(self) -> dict[str, object]:
        return {
            "frames_sent": self._frames_sent,
            "cycles": self._cycles,
            "fault_injected": self._fault_active,
            "scenario": self.scenario,
            "realtime": self.realtime,
            "clock": round(self._clock, 3),
        }

    # ------------------------------------------------------------------
    # 内部：状态演化与报文组装
    # ------------------------------------------------------------------

    def _reset_state(self) -> None:
        self._clock = 0.0            # 虚拟秒（物理时钟，两种模式同源）
        self._cycles = 0
        self._frames_sent = 0
        self._soc = 80.0             # 真实 SOC %
        self._temp = 25.0            # 电池温度 °C
        self._insulation = self.BASE_INSULATION_KOHM
        self._fault_active = False
        self._fault_type_active = None
        self._fault_t0 = 0.0
        self._fault_snap_temp = 25.0
        self._fault_snap_cell_v = 3.8
        self._fault_snap_spread = self.BASE_SPREAD_V
        self._fault_snap_ins = self.BASE_INSULATION_KOHM
        if self.seed is not None:
            self._rng = random.Random(self.seed)

    def _target_current(self) -> float:
        """场景 → 目标包电流（A，负=放电）。"""
        elapsed = self._clock
        scenario = self.scenario
        if scenario == "mixed":
            scenario = ("drive", "idle", "charge")[int(elapsed // 20) % 3]
        if scenario == "idle":
            return -2.0
        if scenario == "charge":
            if self._soc >= 100.0:
                return 0.0
            return 80.0 if self._soc < 90.0 else 20.0  # CV 段收流
        # drive：-60 ~ -120A 正弦波动（城市工况的粗略近似）
        import math

        return -(90.0 + 30.0 * math.sin(2 * math.pi * elapsed / 20.0))

    def _step(self) -> None:
        """推进一个周期的物理状态。"""
        dt = self.cycle_sec
        current = self._target_current()
        # 安时积分（负电流=放电 → SOC 下降）
        self._soc += current * dt * 100.0 / (3600.0 * self.CAPACITY_AH)
        self._soc = max(0.0, min(100.0, self._soc))
        # 温度一阶滞后：目标 = 环境 25°C + |I|×0.12（100A → ~37°C）
        target_temp = 25.0 + abs(current) * 0.12
        self._temp += (target_temp - self._temp) * min(1.0, dt / 60.0)

    def _ocv_from_soc(self, soc: float) -> float:
        """SOC % → 单体开路电压 V（曲线按 SOC 反向插值）。"""
        reversed_curve = [(s, v) for v, s in OCV_SOC_CURVE]
        return _interp(max(0.0, min(100.0, soc)), reversed_curve)

    def _fault_progress(self) -> float:
        """故障注入以来的虚拟秒数（未注入返回 0）。"""
        return max(0.0, self._clock - self._fault_t0) if self._fault_active else 0.0

    def _effective_state(self) -> dict[str, float]:
        """叠加故障演化后的本帧有效状态。"""
        ft = self._fault_progress()
        fault = self._fault_type_active
        spread = self.BASE_SPREAD_V
        insulation = self._insulation
        temp = self._temp
        cell_v = self._ocv_from_soc(self._soc)
        vmin_extra = 0.0
        vmax_override: float | None = None
        r_pack_mult = 1.0
        cycle_count = float(self.BASE_CYCLE_COUNT)
        display_offset = 0.0
        if fault == "thermal_runaway" and ft > 0:
            temp = self._fault_snap_temp + 1.5 * ft          # ≥1.5°C/s 温升
            spread = self._fault_snap_spread + 0.05 * ft      # 压差持续增宽
            vmin_extra = -0.2 * min(ft, 2.0)                  # 2s 内骤降 0.4V
            snap_ins = self._fault_snap_ins
            insulation = max(300.0, snap_ins - (snap_ins - 300.0) * min(1.0, ft / 10.0))
        elif fault == "cell_overvolt" and ft > 0:
            snap_v = self._fault_snap_cell_v
            vmax_override = snap_v + (4.35 - snap_v) * min(1.0, ft / 5.0)
        elif fault == "degradation" and ft > 0:
            r = min(1.0, ft / 10.0)
            snap_ins = self._fault_snap_ins
            insulation = snap_ins + (800.0 - snap_ins) * r
            spread = self.BASE_SPREAD_V + (0.15 - self.BASE_SPREAD_V) * r
            r_pack_mult = 1.0 + 3.0 * r                       # 内阻 ×4
            cycle_count = 1800.0
        elif fault == "sensor_fault" and ft > 0:
            display_offset = 15.0
        return {
            "cell_v": cell_v,
            "spread": spread,
            "vmin_extra": vmin_extra,
            "vmax_override": vmax_override if vmax_override is not None else float("nan"),
            "insulation": insulation,
            "temp": temp,
            "r_pack_mult": r_pack_mult,
            "cycle_count": cycle_count,
            "display_offset": display_offset,
        }

    def _cycle_payloads(self) -> list[tuple[str, dict[str, float]]]:
        """组装本周期要发送的 (报文名, 物理值字典) 列表。"""
        assert self._encoder is not None
        st = self._effective_state()
        current = self._last_current()
        noise_v = self._rng.gauss(0, 0.002)
        cell_v = st["cell_v"]
        # RC9: 单体端电压 = OCV + I×R_cell（放电 I<0 → 被负载拉低），与
        # pack_voltage 的 IR 压降同一物理（:374 r_pack = N_SERIES×R_cell）。
        # 此前 vmax/vmin 是纯 OCV，而 SocEstimator 的 IR 修正按约定假设
        # 端电压含压降（CELL_RESISTANCE_MOHM 注释即"与 SocEstimator 默认
        # 一致"），90A 放电时凭空抬回 +0.09V → OCV 查表偏高 ~10 个 SOC 点
        # → 健康工况持续误报 soc_disagreement。不乘 r_pack_mult：劣化×4
        # 建模的是包级接触电阻增长，单体直流内阻保持基准值。
        v_cell_sag = current * self.CELL_RESISTANCE_MOHM * 1e-3
        vmax = cell_v + v_cell_sag + st["spread"] / 2 + noise_v
        if st["vmax_override"] == st["vmax_override"]:  # 非 NaN → 有 override
            vmax = max(vmax, st["vmax_override"])
        vmin = cell_v + v_cell_sag - st["spread"] / 2 + st["vmin_extra"] + self._rng.gauss(0, 0.002)
        # 包电压 = 串联 OCV 之和 + 负载压降（I<0 放电 → 端电压被拉低）
        r_pack = self.N_SERIES * self.CELL_RESISTANCE_MOHM * 1e-3 * st["r_pack_mult"]
        pack_voltage = self.N_SERIES * cell_v + current * r_pack
        temp = st["temp"]

        soc_display = max(
            0.0, min(100.0, self._soc + st["display_offset"] + self._rng.gauss(0, 0.5))
        )
        if current > 0 and self._soc < 100.0:
            # 剩余充电时间 min = 剩余 Ah / 充电电流 × 60
            remain_minutes = (100.0 - self._soc) * self.CAPACITY_AH / max(current, 1.0) * 60.0 / 100.0
        else:
            remain_minutes = 0.0

        payloads: list[tuple[str, dict[str, float]]] = [
            (
                "BMS_STATUS_01",
                {
                    "SOC_Display": soc_display,
                    "ChargePermission": 0.0 if vmax > 4.2 else 1.0,
                    "FaultFlag_CellOvervolt": 2.0 if vmax > 4.2 else (1.0 if vmax > 4.15 else 0.0),
                    "FaultFlag_CellUndervolt": 2.0 if vmin < 2.8 else (1.0 if vmin < 3.0 else 0.0),
                    "FaultFlag_OverTemp": 2.0 if temp > 55 else (1.0 if temp > 45 else 0.0),
                    "InsulationResistance": max(0.0, st["insulation"] + self._rng.gauss(0, 5.0)),
                    "EstRemainingChargeTime": remain_minutes,
                    "BatteryCycleCount": st["cycle_count"],
                },
            ),
            (
                "BMS_VOLTAGE_01",
                {
                    "PackVoltage": pack_voltage,
                    "PackCurrent": current + self._rng.gauss(0, 0.5),
                    "MaxCellVoltage": vmax,
                    "MinCellVoltage": vmin,
                },
            ),
            (
                "BMS_TEMP_01",
                {
                    "BatteryTemp": temp,
                    "MinBatteryTemp": temp - 1.5,
                    "MaxTempCellNumber": 7.0,
                    "MinTempCellNumber": 12.0,
                    "TempProbeCount": 16.0,
                },
            ),
        ]
        if self._cycles % self.SLOW_DIVIDER == 0:
            charging = current > 0
            max_allow_current = max(20.0, 100.0 - max(0.0, temp - 45.0) * 4.0)
            payloads.extend(
                [
                    (
                        "BMS_CHARGE_PARAM_01",
                        {
                            "MaxAllowCellVoltage": 4.2,
                            "MaxAllowChargeCurrent": max_allow_current,
                            "MaxAllowPackVoltage": 440.0,
                            "MaxAllowTemp": 55.0,
                        },
                    ),
                    (
                        "BMS_STOP_CHARGE_01",
                        {
                            "StopReason": 2.0 if vmax > 4.2 else 0.0,
                            "StopFaultFlags": 1.0 if vmax > 4.2 else 0.0,
                        },
                    ),
                    (
                        "CHARGER_STATUS_01",
                        {
                            "ChargerOutputVoltage": pack_voltage + 5.0 if charging else 0.0,
                            "ChargerOutputCurrent": current if charging else 0.0,
                            "ChargeMode": (1.0 if self._soc < 90.0 else 2.0) if charging else 0.0,
                        },
                    ),
                ]
            )
        return payloads

    def _last_current(self) -> float:
        """本帧使用的包电流（与 _step 的积分电流一致，供报文组装复用）。"""
        return self._target_current()
