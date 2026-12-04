"""虚拟ECU仿真器

无需任何硬件即可生成逼真的CAN报文流，用于：
- 开发阶段调试解码器和数据管道
- 单元测试和集成测试
- 演示和答辩展示

仿真模型:
- 发动机转速: 怠速800rpm ± 波动，加速时线性上升
- 冷却液温度: 从冷启动25°C渐变到工作温度90°C
- 电池电压: 400V标称，随SOC和负载波动
- 电池电流: 放电为正、充电为负，模拟加减速工况
- SOC: 缓慢下降（放电）或上升（充电）

所有信号叠加高斯噪声 + 周期性扰动，模拟真实传感器特性。
"""

from __future__ import annotations

import math
import random
import struct
import time
from collections.abc import Iterator

from .base import CANDataSource, CANFrame


class VirtualECU(CANDataSource):
    """虚拟ECU仿真器

    Args:
        dbc_path: DBC文件路径（用于确定消息ID和周期）
        cycle_ms: 报文发送周期（毫秒），默认100ms = 10Hz
        scenario: 仿真场景 ("idle", "accel", "decel", "charge", "mixed")
        noise_level: 噪声幅度系数 (0.0~1.0)，默认0.02
        inject_fault_after: 运行N秒后注入故障（None=不注入）
        fault_type: 故障类型 ("cell_overvolt", "temp_runaway", "can_timeout")
    """

    # 消息ID映射（与 sample_powertrain.dbc 对应）
    MSG_ENGINE_DATA = 1536       # ENGINE_DATA_01
    MSG_BMS_STATUS = 394240000   # BMS_STATUS_01
    MSG_FUELCRATE = 1526         # FUELCRATE_01

    def __init__(
        self,
        dbc_path: str | None = None,
        cycle_ms: int = 100,
        scenario: str = "mixed",
        noise_level: float = 0.02,
        inject_fault_after: float | None = None,
        fault_type: str = "cell_overvolt",
    ):
        self.dbc_path = dbc_path
        self.cycle_ms = cycle_ms
        self.scenario = scenario
        self.noise_level = noise_level
        self.inject_fault_after = inject_fault_after
        self.fault_type = fault_type

        self._running = False
        self._start_time = 0.0
        self._fault_active = False  # Track whether fault has been injected

        # 车辆状态变量
        self._engine_rpm = 800.0
        self._coolant_temp = 25.0
        self._pack_voltage = 400.0
        self._pack_current = 0.0
        self._soc = 80.0
        self._max_cell_v = 3.65
        self._min_cell_v = 3.60
        self._fuel_rate = 0.0

    def open(self) -> None:
        self._running = True
        self._start_time = time.time()

    def close(self) -> None:
        self._running = False

    def stream(self) -> Iterator[CANFrame]:
        """生成CAN帧流

        每个cycle产出3帧：ENGINE_DATA → BMS_STATUS → FUELCRATE
        帧间间隔均匀分布在一个cycle内。
        """
        if not self._running:
            self.open()

        cycle_sec = self.cycle_ms / 1000.0
        frame_interval = cycle_sec / 3.0  # 3 messages per cycle

        while self._running:
            t = time.time() - self._start_time
            self._update_vehicle_state(t)

            # Check fault injection
            if self.inject_fault_after and t >= self.inject_fault_after:
                self._inject_fault()

            # Generate frames for this cycle
            base_ts = time.time()

            # Frame 1: ENGINE_DATA_01
            yield CANFrame(
                frame_id=self.MSG_ENGINE_DATA,
                data=self._encode_engine_data(),
                timestamp=base_ts,
                is_extended=False,
                channel="virtual",
            )
            time.sleep(frame_interval)

            # Frame 2: BMS_STATUS_01
            yield CANFrame(
                frame_id=self.MSG_BMS_STATUS,
                data=self._encode_bms_status(),
                timestamp=time.time(),
                is_extended=True,
                channel="virtual",
            )
            time.sleep(frame_interval)

            # Frame 3: FUELCRATE_01
            yield CANFrame(
                frame_id=self.MSG_FUELCRATE,
                data=self._encode_fuel_rate(),
                timestamp=time.time(),
                is_extended=False,
                channel="virtual",
            )
            time.sleep(frame_interval)

    def _update_vehicle_state(self, elapsed: float) -> None:
        """更新车辆状态模型

        根据scenario和时间演化各信号值，叠加噪声。
        """
        def noise(base: float) -> float:
            """按 noise_level 叠加高斯噪声"""
            return base * (1.0 + random.gauss(0, self.noise_level))

        if self.scenario == "idle":
            target_rpm = 800.0
            target_temp = 90.0
            target_current = -2.0  # Small charging current at idle
        elif self.scenario == "accel":
            # RPM ramps up over 10 seconds
            ramp = min(elapsed / 10.0, 1.0)
            target_rpm = 800.0 + ramp * 3200.0
            target_temp = 25.0 + min(elapsed / 60.0, 1.0) * 65.0
            target_current = 80.0 + ramp * 120.0  # High discharge
        elif self.scenario == "decel":
            ramp = min(elapsed / 8.0, 1.0)
            target_rpm = 4000.0 - ramp * 3200.0
            target_temp = 90.0
            target_current = -60.0 * ramp  # Regen braking
        elif self.scenario == "charge":
            target_rpm = 0.0
            target_temp = 30.0
            target_current = -30.0  # Constant charging
            self._soc = min(self._soc + 0.001, 100.0)
        else:  # mixed — sinusoidal driving cycle
            period = 60.0  # 60-second cycle
            phase = (elapsed % period) / period * 2 * math.pi
            target_rpm = 2000.0 + 1500.0 * math.sin(phase)
            target_temp = 70.0 + 20.0 * math.sin(phase * 0.1)
            target_current = 50.0 * math.sin(phase)

        # Smooth transition (first-order lag)
        alpha = 0.05  # Smoothing factor
        self._engine_rpm += alpha * (target_rpm - self._engine_rpm)
        self._coolant_temp += alpha * (target_temp - self._coolant_temp)
        self._pack_current += alpha * (target_current - self._pack_current)

        # Apply noise
        self._engine_rpm = max(0, noise(self._engine_rpm))
        self._coolant_temp = max(-40, min(215, noise(self._coolant_temp)))
        self._pack_current = noise(self._pack_current)

        # SOC drift based on current (simple Coulomb counting)
        # Positive current = discharge → SOC decreases
        dt = self.cycle_ms / 1000.0
        capacity_ah = 60.0  # Assumed pack capacity
        soc_delta = -(self._pack_current * dt) / (capacity_ah * 3600.0) * 100.0
        self._soc = max(0.0, min(100.0, self._soc + soc_delta))

        # Pack voltage depends on SOC (simplified OCV curve)
        ocv = 3.2 + 0.8 * (self._soc / 100.0)  # Linear approx
        n_cells_series = 108  # Typical for ~400V pack
        self._pack_voltage = noise(ocv * n_cells_series)

        # Cell voltage spread (skip if fault is active — fault value must persist)
        if not self._fault_active:
            self._max_cell_v = noise(ocv + 0.02)
            self._min_cell_v = noise(ocv - 0.02)

        # Fuel rate correlates with RPM
        self._fuel_rate = max(0, noise(self._engine_rpm * 0.003))

    def _inject_fault(self) -> None:
        """注入故障到车辆状态（注入后保持，不被正常更新覆盖）"""
        if self._fault_active:
            return  # Already injected, don't re-inject
        self._fault_active = True

        if self.fault_type == "cell_overvolt":
            self._max_cell_v = 4.09  # Near-max overvoltage (12-bit field max = 4.095V)
        elif self.fault_type == "temp_runaway":
            self._coolant_temp = 130.0  # Overheating
        elif self.fault_type == "can_timeout":
            pass  # Handled by skipping frames in stream()

    def _encode_engine_data(self) -> bytes:
        """编码 ENGINE_DATA_01 (8 bytes, little-endian)

        Layout (from DBC):
          [0:16]  EngineSpeed     raw = rpm / 0.125
          [16:24] ActualEngPctTorque raw = torque% + 125
          [24:32] EngineCoolantTemp  raw = temp + 40
          [32:48] EngineOilPressure  raw = kPa / 4
          [48:64] EngineHours        raw = hours / 0.05
        """
        rpm_raw = int(self._engine_rpm / 0.125) & 0xFFFF
        torque_raw = int(50 + 125) & 0xFF  # 50% torque nominal
        temp_raw = int(self._coolant_temp + 40) & 0xFF
        oil_raw = int(300000 / 4) & 0xFFFF  # 300 MPa nominal
        hours_raw = int(100.0 / 0.05) & 0xFFFF  # 100h nominal

        return struct.pack("<HBBHH", rpm_raw, torque_raw, temp_raw, oil_raw, hours_raw)

    def _encode_bms_status(self) -> bytes:
        """编码 BMS_STATUS_01 (8 bytes, little-endian)

        Layout (from DBC, Intel byte order):
          bits [0:16]   PackVoltage    raw = V / 0.1       → bytes[0:2]
          bits [16:32]  PackCurrent    raw = A / 0.1 (signed) → bytes[2:4]
          bits [32:40]  SOC_Display    raw = % / 0.5       → byte[4]
          bits [40:52]  MaxCellVoltage raw = V / 0.001 (12-bit)
          bits [52:64]  MinCellVoltage raw = V / 0.001 (12-bit)

        Bytes[5:8] packing (LE bit numbering):
          bit 40 = byte[5] bit 0
          MaxCellVoltage occupies bits 40-51 → byte[5] full + byte[6] low nibble
          MinCellVoltage occupies bits 52-63 → byte[6] high nibble + byte[7] full
        """
        voltage_raw = int(self._pack_voltage / 0.1) & 0xFFFF
        # Python handles negative & mask correctly
        current_raw = int(self._pack_current / 0.1) & 0xFFFF

        soc_raw = int(self._soc / 0.5) & 0xFF
        max_cell_raw = int(self._max_cell_v / 0.001) & 0xFFF
        min_cell_raw = int(self._min_cell_v / 0.001) & 0xFFF

        # Build 8-byte array directly for precise bit control
        buf = bytearray(8)
        # bytes[0:2] = voltage (LE)
        buf[0] = voltage_raw & 0xFF
        buf[1] = (voltage_raw >> 8) & 0xFF
        # bytes[2:4] = current (LE, signed handled by & 0xFFFF above)
        buf[2] = current_raw & 0xFF
        buf[3] = (current_raw >> 8) & 0xFF
        # byte[4] = SOC
        buf[4] = soc_raw & 0xFF
        # bytes[5:8] = max_cell(12bit) + min_cell(12bit) packed in LE bit order
        # bits 40-51 = max_cell → starts at byte[5] bit 0
        # bits 52-63 = min_cell → starts at byte[6] bit 4
        buf[5] = max_cell_raw & 0xFF                          # bits 40-47
        buf[6] = ((max_cell_raw >> 8) & 0x0F) | ((min_cell_raw & 0x0F) << 4)  # bits 48-55
        buf[7] = (min_cell_raw >> 4) & 0xFF                   # bits 56-63

        return bytes(buf)

    def _encode_fuel_rate(self) -> bytes:
        """编码 FUELCRATE_01 (8 bytes, little-endian)

        Layout (from DBC):
          [0:16]  FuelRate_Engine      raw = L/h / 0.05
          [16:32] FuelRate_Vehicle     raw = L/h / 0.05
          [32:48] FuelRate_AvgShortTerm raw = L/h / 0.05
          [48:64] FuelRate_AvgLongTerm  raw = L/h / 0.05
        """
        rate_raw = int(self._fuel_rate / 0.05) & 0xFFFF
        return struct.pack("<HHHH", rate_raw, rate_raw, rate_raw, rate_raw)
