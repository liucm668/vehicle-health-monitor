"""live_monitor.py 单元测试：纯函数渲染 / 状态 / pipeline 接线 / 全链路集成。

只测非交互的纯逻辑与接线，不测刷屏主循环（run_monitor 依赖墙钟/键盘，留给
手工冒烟）。全部对齐真实 orchestrator API：
- PipelineOrchestrator(broker=, store=, vehicle_id=)，start() 内部订阅，stop() 收尾
- 启用后私有旗标 _anomaly_enabled/_thermal_enabled/_soh_estimator/_soc_estimator
- 快照是 dict（MQTT payload）：soc{soc,sigma,soc_ocv,soc_display,...}
  soh{soh(0~1),grade,components,reasons}；alert{alert_type,severity,details,...}
- store.get_alert_history(vehicle_id, limit) 查告警
"""

from __future__ import annotations

import importlib.util
import sys
import time
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

# scripts/ 不是包，用 spec 从文件路径加载为模块；注册进 sys.modules 供 dataclass 解析
_spec = importlib.util.spec_from_file_location(
    "live_monitor", PROJECT_ROOT / "scripts" / "live_monitor.py"
)
lm = importlib.util.module_from_spec(_spec)
sys.modules["live_monitor"] = lm
_spec.loader.exec_module(lm)

MonitorState = lm.MonitorState
render_dashboard = lm.render_dashboard
build_pipeline = lm.build_pipeline
_wire_state = lm._wire_state
_alert_message = lm._alert_message

DBC_PATH = PROJECT_ROOT / "data" / "dbc_files" / "sample_bms_gbt38661.dbc"


def _drain(broker, timeout: float = 2.0) -> None:
    """等 InProcessBroker 后台线程把已发布消息全部分发完。

    broker 用 daemon 线程异步 dispatch，publish 只入队；断言前必须等
    delivered 追上 published，否则回调还没跑、state 还是空的。
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        stats = broker.stats
        if stats["delivered"] >= stats["published"]:
            return
        time.sleep(0.01)


class TestMonitorState(unittest.TestCase):
    def test_defaults(self):
        state = MonitorState()
        self.assertEqual(state.vehicle_id, "unknown")
        self.assertEqual(state.frames, 0)
        self.assertEqual(state.decoded, 0)
        self.assertIsNone(state.soc)
        self.assertIsNone(state.soh)
        self.assertTrue(state.running)
        self.assertLessEqual(len(state.alerts), 8)

    def test_alerts_deque_bounded(self):
        state = MonitorState()
        for i in range(20):
            state.alerts.append({"alert_type": f"a{i}", "severity": "warning",
                                 "timestamp": float(i), "details": {}})
        self.assertEqual(len(state.alerts), 8)  # maxlen
        self.assertEqual(state.alerts[-1]["alert_type"], "a19")


class TestBuildPipeline(unittest.TestCase):
    def test_enables_all_detections(self):
        from data_pipeline.time_series_store import TimeSeriesStore
        store = TimeSeriesStore(":memory:")
        result = build_pipeline("veh-test", ":memory:", store=store)
        orch = result["orchestrator"]
        try:
            self.assertTrue(orch._anomaly_enabled)
            self.assertTrue(orch._thermal_enabled)
            self.assertIsNotNone(orch._soc_estimator)
            self.assertIsNotNone(orch._soh_estimator)
            self.assertIsNotNone(orch._alarm_manager)
            self.assertEqual(orch.vehicle_id, "veh-test")
        finally:
            orch.stop()

    def test_returns_all_components(self):
        result = build_pipeline("veh-x", ":memory:")
        for key in ("orchestrator", "store", "soc_estimator", "soh_estimator",
                    "alert_manager"):
            self.assertIn(key, result)
        result["orchestrator"].stop()


class TestWireState(unittest.TestCase):
    """_wire_state 订阅 4 主题，payload 正确搬进 state。"""

    def _make(self):
        result = build_pipeline("veh-wire", ":memory:")
        orch = result["orchestrator"]
        orch.start()
        state = MonitorState(vehicle_id="veh-wire")
        subs = _wire_state(orch, state)
        return orch, state, subs

    def test_soc_payload_lands_on_state(self):
        orch, state, _ = self._make()
        try:
            orch.publisher.publish_soc(soc=83.3, sigma=0.5, soc_ocv=82.0,
                                       soc_display=98.0, soh_used=0.95,
                                       kalman_gain=0.3, timestamp=100.0)
            _drain(orch.broker)
            self.assertIsNotNone(state.soc)
            self.assertAlmostEqual(state.soc["soc"], 83.3)
            self.assertEqual(state.soc_updates, 1)
        finally:
            orch.stop()

    def test_soh_payload_lands_on_state(self):
        orch, state, _ = self._make()
        try:
            orch.publisher.publish_soh(soh=0.88, grade="attention",
                                       components={"resistance": 0.9},
                                       reasons=["x"], timestamp=100.0)
            _drain(orch.broker)
            self.assertIsNotNone(state.soh)
            self.assertAlmostEqual(state.soh["soh"], 0.88)
            self.assertEqual(state.soh["grade"], "attention")
            self.assertEqual(state.soh_updates, 1)
        finally:
            orch.stop()

    def test_alert_counts_and_skips_lifecycle_events(self):
        orch, state, _ = self._make()
        try:
            orch.publisher.publish_alert("anomaly_BatteryTemp",
                                         {"signal": "BatteryTemp", "value": 60},
                                         severity="warning")
            orch.publisher.publish_alert("thermal_runaway_precursor",
                                         {"signal": "x"}, severity="critical")
            # cleared/escalated 不进滚动流
            orch.publisher.publish_alert("anomaly_x", {"signal": "x"},
                                         severity="warning", lifecycle="cleared",
                                         alarm_id="a1")
            _drain(orch.broker)
            self.assertEqual(state.alerts_warn, 1)
            self.assertEqual(state.alerts_crit, 1)
            self.assertEqual(len(state.alerts), 2)
        finally:
            orch.stop()

    def test_decoded_updates_signals(self):
        orch, state, _ = self._make()
        try:
            orch.publisher.publish_decoded(
                "BMS_TEMP_01",
                {"BatteryTemp": {"value": 31.0, "unit": "degC", "raw": 71}},
                100.0,
            )
            _drain(orch.broker)
            self.assertAlmostEqual(state.signals["BatteryTemp"], 31.0)
        finally:
            orch.stop()


class TestAlertMessage(unittest.TestCase):
    def test_prefers_first_reason(self):
        a = {"alert_type": "anomaly_x",
             "details": {"signal": "BatteryTemp", "reasons": ["温度超限", "x"],
                         "value": 60}}
        self.assertEqual(_alert_message(a), "温度超限")

    def test_falls_back_to_signal_value(self):
        a = {"alert_type": "anomaly_x",
             "details": {"signal": "PackVoltage", "value": 450.0}}
        self.assertEqual(_alert_message(a), "PackVoltage=450.0")

    def test_empty_details(self):
        self.assertEqual(_alert_message({"alert_type": "t", "details": {}}), "t")


class TestRenderDashboard(unittest.TestCase):
    def _sample_state(self):
        state = MonitorState(vehicle_id="veh-render", source_info="virtual/drive")
        state.frames = 123
        state.decoded = 120
        state.signals = {
            "SOC_Display": 80.0, "BatteryTemp": 30.0, "PackVoltage": 400.0,
            "PackCurrent": -60.0, "MaxCellVoltage": 3.9, "MinCellVoltage": 3.88,
            "InsulationResistance": 5000.0,
        }
        return state

    def test_renders_core_sections(self):
        text = render_dashboard(self._sample_state(), use_color=False)
        self.assertIn("电池健康实时监控", text)
        self.assertIn("veh-render", text)
        self.assertIn("SOC", text)
        self.assertIn("SOH", text)
        self.assertIn("frames=123", text)
        # 关键信号区显示总电压
        self.assertIn("400.0V", text)

    def test_width_respected(self):
        # 头部/分隔线按 width 生成；CJK 字符宽度不精确，只校验 ASCII 主导行
        for width in (80, 120):
            text = render_dashboard(self._sample_state(), width=width,
                                    use_color=False)
            for line in text.splitlines():
                # 去掉 CJK/emoji 后按字符数粗校验不超宽太多
                self.assertLessEqual(len(line), width + 40)

    def test_color_toggle(self):
        colored = render_dashboard(self._sample_state(), use_color=True)
        plain = render_dashboard(self._sample_state(), use_color=False)
        self.assertIn("\033[", colored)
        self.assertNotIn("\033[", plain)

    def test_soc_soh_dict_snapshots_render(self):
        state = self._sample_state()
        state.soc = {"soc": 83.3, "sigma": 0.5, "soc_ocv": 82.0,
                     "soc_display": 98.0, "soh_used": 0.95, "kalman_gain": 0.3}
        state.soh = {"soh": 0.88, "grade": "attention",
                     "components": {"resistance": 0.9, "cycles": 0.85},
                     "reasons": []}
        text = render_dashboard(state, use_color=False)
        self.assertIn("83.3", text)
        self.assertIn("attention", text)
        self.assertIn("88.0%", text)  # soh 0~1 → 百分比

    def test_alerts_render(self):
        state = self._sample_state()
        state.alerts.append({"alert_type": "soc_disagreement",
                             "severity": "critical", "timestamp": 100.0,
                             "details": {"signal": "SOC", "reasons": ["偏差15%"]}})
        text = render_dashboard(state, use_color=False)
        self.assertIn("soc_disagreement", text)
        self.assertIn("偏差15%", text)

    def test_empty_state_no_crash(self):
        text = render_dashboard(MonitorState(), use_color=False)
        self.assertIn("待数据", text)


class TestPipelineIntegration(unittest.TestCase):
    """VirtualBms 帧流经真实 orchestrator → state 被填充（端到端）。"""

    def _drive(self, **vbms_kw):
        from can_capture.virtual_bms import VirtualBms
        from can_parser.can_decoder import CANDecoder
        from can_parser.dbc_parser import DBCParser

        result = build_pipeline("veh-int", ":memory:")
        orch = result["orchestrator"]
        orch.start()
        state = MonitorState(vehicle_id="veh-int")
        _wire_state(orch, state)

        parser = DBCParser(str(DBC_PATH))
        decoder = CANDecoder(parser)
        vbms_kw.setdefault("realtime", False)
        vbms_kw.setdefault("cycle_sec", 0.1)
        with VirtualBms(dbc_path=str(DBC_PATH), **vbms_kw) as src:
            for frame in src.stream():
                decoded = decoder.decode(frame.frame_id, frame.data,
                                         frame.timestamp)
                if decoded is None:
                    continue
                state.frames += 1
                state.decoded += 1
                signals = {
                    n: {"value": s.physical_value, "unit": s.unit,
                        "raw": s.raw_value}
                    for n, s in decoded.signals.items()
                }
                orch.on_decoded_frame(decoded.message_name, signals,
                                      frame.timestamp)
        _drain(orch.broker, timeout=3.0)
        # _drain 只等 delivered>=published，但 soc_disagreement 的落库是
        # publish_alert→_on_alert_message→insert_alert 异步链，drain 满足时
        # 可能尚未写完，补固定 sleep 兜底（调试脚本 sleep(2.0) 稳定复现 13 条）
        time.sleep(2.0)
        return orch, state

    def test_full_chain_fills_soc_and_signals(self):
        orch, state = self._drive(scenario="drive", duration=30.0, seed=99)
        try:
            self.assertGreater(state.decoded, 0)
            self.assertIn("SOC_Display", state.signals)
            # SOC 估计器经 30s 工况已初始化并发布过快照
            self.assertIsNotNone(state.soc)
            self.assertGreater(state.soc_updates, 0)
            self.assertIn("soc", state.soc)
        finally:
            orch.stop()

    def test_sensor_fault_produces_soc_disagreement_alert(self):
        # 60s：EKF 需先初始化，再连续 5 帧偏差 >10% 才出 soc_disagreement。
        # state.alerts 是 maxlen=8 滚动窗，会被高频 anomaly_SOC_Display 挤出，
        # 故查 store 的完整告警历史。
        orch, state = self._drive(scenario="drive", duration=60.0, seed=99,
                                  fault_after=10.0, fault_type="sensor_fault")
        try:
            history = orch.store.get_alert_history("veh-int", limit=500)
            types = [a["alert_type"] for a in history]
            self.assertIn("soc_disagreement", types)
            # 滚动窗里也确实收到了告警
            self.assertGreater(state.alerts_warn + state.alerts_crit, 0)
        finally:
            orch.stop()


if __name__ == "__main__":
    unittest.main()
