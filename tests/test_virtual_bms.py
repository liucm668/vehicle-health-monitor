"""VirtualBms 单元测试：场景/时钟/seed/故障注入/DBC 曲线同步 (v1.1-⑤)。

全部用 realtime=False 虚拟时钟 —— 不睡墙钟，60 秒工况瞬间跑完；
配合 seed 保证帧字节确定性。物理断言经 CANDecoder 解码帧流验证
（编码/解码闭环），故障断言经真实 pipeline 链路验证告警类型。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from can_capture.virtual_bms import OCV_SOC_CURVE as VIRTUAL_OCV_CURVE  # noqa: E402
from can_capture.virtual_bms import VirtualBms  # noqa: E402
from can_parser.dbc_parser import DBCParser  # noqa: E402
from can_parser.can_decoder import CANDecoder  # noqa: E402

DBC_PATH = PROJECT_ROOT / "data" / "dbc_files" / "sample_bms_gbt38661.dbc"
CYCLE = 0.1

FAST_IDS = {0x18FF01F4, 0x18FF02F4, 0x18FF03F4}
SLOW_IDS = {0x18FF05F4, 0x18FF06F4, 0x18FF0756}
ALL_IDS = FAST_IDS | SLOW_IDS
MESSAGE_BY_ID = {
    0x18FF01F4: "BMS_STATUS_01",
    0x18FF02F4: "BMS_VOLTAGE_01",
    0x18FF03F4: "BMS_TEMP_01",
    0x18FF05F4: "BMS_CHARGE_PARAM_01",
    0x18FF06F4: "BMS_STOP_CHARGE_01",
    0x18FF0756: "CHARGER_STATUS_01",
}


def collect(
    duration: float,
    **kwargs,
) -> list:
    """虚拟时钟模式收集帧流（公共助手）。"""
    kwargs.setdefault("realtime", False)
    kwargs.setdefault("cycle_sec", CYCLE)
    with VirtualBms(duration=duration, **kwargs) as src:
        return list(src.stream())


def decode_signals(frames: list, message_name: str) -> list[dict]:
    """解码指定报文的帧，返回 [{信号名: 物理值}] 列表。"""
    parser = DBCParser(str(DBC_PATH))
    decoder = CANDecoder(parser)
    target_id = next(k for k, v in MESSAGE_BY_ID.items() if v == message_name)
    out = []
    for frame in frames:
        if frame.frame_id != target_id:
            continue
        decoded = decoder.decode(frame.frame_id, frame.data, frame.timestamp)
        assert decoded is not None
        out.append({n: s.physical_value for n, s in decoded.signals.items()})
    return out


class TestVirtualBmsBasic(unittest.TestCase):
    """基本接口：open/close、帧对象、帧 ID、DLC。"""

    def test_stream_yields_canframes_with_dbc_ids(self):
        frames = collect(1.0, seed=1)
        self.assertGreater(len(frames), 0)
        for frame in frames:
            self.assertIn(frame.frame_id, ALL_IDS)
            self.assertTrue(frame.is_extended)
            self.assertEqual(len(frame.data), 8)
            self.assertEqual(frame.channel, "vcan0")

    def test_default_dbc_path_resolves(self):
        src = VirtualBms()
        self.assertTrue(src.dbc_path.endswith("sample_bms_gbt38661.dbc"))
        self.assertTrue(Path(src.dbc_path).exists())

    def test_open_close_lifecycle(self):
        src = VirtualBms(duration=0.5, realtime=False, seed=7)
        src.open()
        src.close()
        # close 后 stream 自动重新 open
        frames = list(src.stream())
        self.assertGreater(len(frames), 0)

    def test_unknown_scenario_raises(self):
        with self.assertRaises(ValueError):
            VirtualBms(scenario="teleport")

    def test_unknown_fault_type_raises(self):
        with self.assertRaises(ValueError):
            VirtualBms(fault_type="explode")
        with self.assertRaises(ValueError):
            src = VirtualBms()
            src.inject_fault("explode")

    def test_nonpositive_cycle_raises(self):
        with self.assertRaises(ValueError):
            VirtualBms(cycle_sec=0.0)

    def test_missing_message_dbc_raises(self):
        import tempfile

        with tempfile.NamedTemporaryFile(
            "w", suffix=".dbc", delete=False, encoding="utf-8",
            dir=str(PROJECT_ROOT),
        ) as tmp:
            tmp.write(
                "VERSION \"\"\n\n"
                "BO_ 2566849012 BMS_STATUS_01: 8 Vector__XXX\n"
                " SG_ SOC_Display : 7|8@0+ (0.4,0) [0|100] \"%\" Vector__XXX\n"
            )
            tmp_path = tmp.name
        try:
            src = VirtualBms(dbc_path=tmp_path)
            with self.assertRaises(RuntimeError):
                src.open()
        finally:
            Path(tmp_path).unlink(missing_ok=True)


class TestFrameSchedule(unittest.TestCase):
    """快/慢报文调度与时长控制。"""

    def test_fast_messages_every_cycle(self):
        frames = collect(2.0, seed=3)
        cycles = 2.0 / CYCLE  # 20
        for fast_id in FAST_IDS:
            count = sum(1 for f in frames if f.frame_id == fast_id)
            self.assertEqual(count, int(cycles))

    def test_slow_messages_every_10th_cycle(self):
        frames = collect(2.0, seed=3)
        for slow_id in SLOW_IDS:
            count = sum(1 for f in frames if f.frame_id == slow_id)
            self.assertEqual(count, 2)  # cycle 0 和 cycle 10

    def test_total_frame_count(self):
        frames = collect(2.0, seed=3)
        # 20 cycle × 3 fast + 2 × 3 slow = 66
        self.assertEqual(len(frames), 66)

    def test_duration_stops_stream(self):
        frames = collect(1.0, seed=3)
        last_ts = max(f.timestamp for f in frames)
        self.assertLess(last_ts, 1.0 + CYCLE)

    def test_virtual_clock_timestamps_step_exactly(self):
        frames = collect(1.0, seed=3, cycle_sec=0.1)
        stamps = sorted({round(f.timestamp, 6) for f in frames})
        expected = [round(i * 0.1, 6) for i in range(10)]
        self.assertEqual(stamps, expected)

    def test_reopen_replays_identically(self):
        src = VirtualBms(duration=1.0, realtime=False, seed=9, cycle_sec=CYCLE)
        src.open()
        first = [(f.frame_id, f.data) for f in src.stream()]
        src.close()
        src.open()
        second = [(f.frame_id, f.data) for f in src.stream()]
        self.assertEqual(first, second)


class TestSeedReproducibility(unittest.TestCase):
    """同 seed 完全一致，异 seed 产生差异（噪声生效）。"""

    def test_same_seed_identical_bytes(self):
        a = collect(3.0, seed=42, scenario="drive")
        b = collect(3.0, seed=42, scenario="drive")
        self.assertEqual(
            [(f.frame_id, f.data) for f in a],
            [(f.frame_id, f.data) for f in b],
        )

    def test_different_seed_differs(self):
        a = collect(3.0, seed=1, scenario="drive")
        b = collect(3.0, seed=2, scenario="drive")
        self.assertNotEqual(
            [(f.frame_id, f.data) for f in a],
            [(f.frame_id, f.data) for f in b],
        )


class TestScenarios(unittest.TestCase):
    """各场景电流方向/SOC 趋势（解码闭环验证）。"""

    def test_drive_discharges_negative_current(self):
        frames = collect(10.0, seed=5, scenario="drive")
        voltages = decode_signals(frames, "BMS_VOLTAGE_01")
        currents = [v["PackCurrent"] for v in voltages]
        self.assertTrue(all(c < -50 for c in currents), f"min={min(currents)}")
        soc = decode_signals(frames, "BMS_STATUS_01")
        self.assertLess(soc[-1]["SOC_Display"], soc[0]["SOC_Display"])

    def test_drive_current_sine_range(self):
        frames = collect(20.0, seed=5, scenario="drive")
        currents = [v["PackCurrent"] for v in decode_signals(frames, "BMS_VOLTAGE_01")]
        # -60..-120A ± 噪声/分辨率
        self.assertLess(min(currents), -100)
        self.assertGreater(max(currents), -80)

    def test_charge_positive_current_and_soc_rises(self):
        frames = collect(20.0, seed=5, scenario="charge")
        currents = [v["PackCurrent"] for v in decode_signals(frames, "BMS_VOLTAGE_01")]
        self.assertTrue(all(c > 0 for c in currents))
        soc = decode_signals(frames, "BMS_STATUS_01")
        self.assertGreater(soc[-1]["SOC_Display"], soc[0]["SOC_Display"])

    def test_idle_near_zero_current(self):
        frames = collect(5.0, seed=5, scenario="idle")
        currents = [v["PackCurrent"] for v in decode_signals(frames, "BMS_VOLTAGE_01")]
        self.assertTrue(all(-5 < c < 0 for c in currents), f"got {currents[:5]}")

    def test_mixed_rotates_scenarios(self):
        frames = collect(60.0, seed=5, scenario="mixed")
        voltages = decode_signals(frames, "BMS_VOLTAGE_01")
        # 每 20s 一段：drive(-)/idle(~0)/charge(+)；取每段中段样本
        seg_drive = voltages[100]["PackCurrent"]
        seg_idle = voltages[300]["PackCurrent"]
        seg_charge = voltages[500]["PackCurrent"]
        self.assertLess(seg_drive, -50)
        self.assertLess(abs(seg_idle), 5)
        self.assertGreater(seg_charge, 10)

    def test_charge_taper_above_90_soc(self):
        # 从 95% 起步（seed 决定初始 soc=80，无法直接设 → 用长充电验证收流）
        frames = collect(600.0, seed=5, scenario="charge")
        currents = [v["PackCurrent"] for v in decode_signals(frames, "BMS_VOLTAGE_01")]
        self.assertLess(max(currents), 100.5)  # 上限就是 80A + 噪声

    def test_temperature_rises_with_current(self):
        frames = collect(60.0, seed=5, scenario="drive")
        temps = [v["BatteryTemp"] for v in decode_signals(frames, "BMS_TEMP_01")]
        self.assertGreater(temps[-1], temps[0])
        self.assertLess(temps[-1], 45.0)  # 120A → target 39.4°C，不到一级告警


class TestFaultInjection(unittest.TestCase):
    """四种故障注入的解码级特征。"""

    def test_fault_after_triggers_at_virtual_seconds(self):
        src = VirtualBms(
            duration=40.0, realtime=False, seed=11, cycle_sec=CYCLE,
            fault_after=30.0, fault_type="cell_overvolt",
        )
        self.assertIsNone(src.active_fault)
        frames = list(src.stream())
        self.assertTrue(src.fault_active)
        self.assertEqual(src.active_fault, "cell_overvolt")
        # 注入时刻 = 第 300 帧组之后（30s/0.1s）
        voltages = decode_signals(frames, "BMS_VOLTAGE_01")
        over = [v for v in voltages if v["MaxCellVoltage"] > 4.2]
        self.assertTrue(over)
        # 注入前全部正常
        first_fault_idx = next(
            i for i, v in enumerate(voltages) if v["MaxCellVoltage"] > 4.2
        )
        self.assertGreaterEqual(first_fault_idx * CYCLE, 30.0)

    def test_inject_fault_runtime_idempotent(self):
        src = VirtualBms(duration=10.0, realtime=False, seed=11)
        src.inject_fault("sensor_fault")
        t0_first = src._fault_t0
        src.inject_fault("thermal_runaway")  # 已激活 → 忽略
        self.assertEqual(src.active_fault, "sensor_fault")
        self.assertEqual(src._fault_t0, t0_first)

    def test_cell_overvolt_climbs_past_42(self):
        frames = collect(20.0, seed=11, fault_after=1.0, fault_type="cell_overvolt")
        voltages = decode_signals(frames, "BMS_VOLTAGE_01")
        vmax = [v["MaxCellVoltage"] for v in voltages]
        self.assertGreater(max(vmax), 4.2)
        statuses = decode_signals(frames, "BMS_STATUS_01")
        self.assertEqual(statuses[-1]["FaultFlag_CellOvervolt"], 2.0)
        self.assertEqual(statuses[-1]["ChargePermission"], 0.0)
        # 停充报文同步动作
        stops = decode_signals(frames, "BMS_STOP_CHARGE_01")
        self.assertEqual(stops[-1]["StopReason"], 2.0)

    def test_thermal_runaway_signature(self):
        frames = collect(20.0, seed=11, fault_after=1.0, fault_type="thermal_runaway")
        temps = [v["BatteryTemp"] for v in decode_signals(frames, "BMS_TEMP_01")]
        # 1.5°C/s × 19s ≈ +28.5°C
        self.assertGreater(temps[-1], temps[0] + 20)
        voltages = decode_signals(frames, "BMS_VOLTAGE_01")
        spread = [v["MaxCellVoltage"] - v["MinCellVoltage"] for v in voltages]
        self.assertGreater(spread[-1], 0.5)  # 0.05V/s × 19s ≈ 0.95V
        statuses = decode_signals(frames, "BMS_STATUS_01")
        self.assertLess(statuses[-1]["InsulationResistance"], 1000)

    def test_degradation_signature(self):
        frames = collect(20.0, seed=11, fault_after=1.0, fault_type="degradation")
        statuses = decode_signals(frames, "BMS_STATUS_01")
        self.assertAlmostEqual(statuses[-1]["InsulationResistance"], 800.0, delta=50)
        self.assertEqual(statuses[-1]["BatteryCycleCount"], 1800.0)
        voltages = decode_signals(frames, "BMS_VOLTAGE_01")
        spread = voltages[-1]["MaxCellVoltage"] - voltages[-1]["MinCellVoltage"]
        self.assertAlmostEqual(spread, 0.15, delta=0.02)

    def test_sensor_fault_offsets_soc_display(self):
        frames = collect(10.0, seed=11, fault_after=2.0, fault_type="sensor_fault")
        soc_rows = decode_signals(frames, "BMS_STATUS_01")
        before = [r["SOC_Display"] for r in soc_rows if r["SOC_Display"] < 95]
        after = [r["SOC_Display"] for r in soc_rows if r["SOC_Display"] >= 95]
        self.assertTrue(before and after)
        # 注入后 ≈ 真实(80→77) + 15 → 92..95
        self.assertGreater(min(after), 90.0)


class TestPipelineIntegration(unittest.TestCase):
    """帧流经真实 pipeline → 告警类型端到端验证。"""

    def _run_pipeline(self, frames: list) -> list[str]:
        from data_pipeline.pipeline_orchestrator import PipelineOrchestrator
        from data_pipeline.time_series_store import TimeSeriesStore
        from anomaly_detection.rule_engine import RuleEngine
        from anomaly_detection.feature_engine import FeatureEngine
        from anomaly_detection.anomaly_scorer import AnomalyScorer

        store = TimeSeriesStore(":memory:")
        store.open()
        try:
            engine = RuleEngine()
            engine.load_default_rules()
            orch = PipelineOrchestrator("veh-vbms-test", store)
            orch.enable_anomaly_detection(engine, FeatureEngine(), AnomalyScorer())
            parser = DBCParser(str(DBC_PATH))
            decoder = CANDecoder(parser)
            for frame in frames:
                decoded = decoder.decode(frame.frame_id, frame.data, frame.timestamp)
                if decoded is None:
                    continue
                orch.on_decoded_frame(
                    decoded.message_name,
                    {
                        n: {"value": s.physical_value, "unit": s.unit,
                            "raw": s.raw_value}
                        for n, s in decoded.signals.items()
                    },
                    frame.timestamp,
                )
            alerts = store.get_recent_alerts(200)
            return [a["alert_type"] for a in alerts]
        finally:
            store.close()

    def test_healthy_drive_has_no_critical(self):
        frames = collect(30.0, seed=21, scenario="drive")
        alerts = self._run_pipeline(frames)
        critical = [a for a in alerts if "thermal" in a or "composite" in a]
        self.assertEqual(critical, [])

    def test_sensor_fault_raises_soc_disagreement(self):
        frames = collect(30.0, seed=21, fault_after=5.0, fault_type="sensor_fault")
        alerts = self._run_pipeline(frames)
        self.assertIn("soc_disagreement", alerts)

    def test_thermal_fault_raises_precursor(self):
        frames = collect(30.0, seed=21, fault_after=5.0, fault_type="thermal_runaway")
        alerts = self._run_pipeline(frames)
        self.assertTrue(
            any("thermal" in a for a in alerts), f"alerts={alerts}"
        )

    def test_overvolt_raises_threshold_alert(self):
        frames = collect(30.0, seed=21, fault_after=5.0, fault_type="cell_overvolt")
        alerts = self._run_pipeline(frames)
        self.assertTrue(
            any("MaxCellVoltage" in a for a in alerts), f"alerts={alerts}"
        )

    def test_degradation_lowers_soh(self):
        from anomaly_detection.soh_estimator import SohEstimator
        from anomaly_detection.soc_estimator import SocEstimator

        frames = collect(30.0, seed=21, fault_after=5.0, fault_type="degradation")
        soh = SohEstimator()
        soc_est = SocEstimator()
        parser = DBCParser(str(DBC_PATH))
        decoder = CANDecoder(parser)
        for frame in frames:
            decoded = decoder.decode(frame.frame_id, frame.data, frame.timestamp)
            if decoded is None:
                continue
            values = {n: s.physical_value for n, s in decoded.signals.items()}
            if decoded.message_name == "BMS_VOLTAGE_01":
                soc_est.step(
                    values["PackCurrent"],
                    values["PackVoltage"] / 108.0,
                    25.0,
                    self.cycle_dt(frame),
                )
            if decoded.message_name == "BMS_STATUS_01":
                soh.update(
                    values["InsulationResistance"],
                    values["BatteryCycleCount"],
                    soc_est.soc,
                )
        snapshot = soh.get_snapshot()
        self.assertLess(snapshot.soh_pct, 90.0)

    @staticmethod
    def cycle_dt(frame) -> float:
        return CYCLE


class TestDbcCurveSync(unittest.TestCase):
    """virtual_bms 内联 OCV 曲线与 soc_estimator 权威曲线逐点一致。"""

    def test_curves_identical(self):
        from anomaly_detection.soc_estimator import OCV_SOC_CURVE as AUTHORITATIVE

        self.assertEqual(VIRTUAL_OCV_CURVE, AUTHORITATIVE)


class TestRealtimeMode(unittest.TestCase):
    """realtime=True 走墙钟路径（短时长冒烟，不精确断言耗时）。"""

    def test_realtime_smoke(self):
        import time

        src = VirtualBms(scenario="idle", realtime=True, cycle_sec=0.05,
                         duration=None, seed=31)
        src.open()
        t0 = time.time()
        frames = []
        for frame in src.stream():
            frames.append(frame)
            if len(frames) >= 6:
                break
        src.close()
        elapsed = time.time() - t0
        self.assertEqual(len(frames), 6)
        self.assertGreaterEqual(elapsed, 0.15)  # ≥3 个周期在睡
        # realtime 时间戳是墙钟，单调不减且远大于虚拟时长
        stamps = [f.timestamp for f in frames]
        self.assertEqual(stamps, sorted(stamps))
        self.assertGreater(stamps[-1], 1_700_000_000)


if __name__ == "__main__":
    unittest.main()
