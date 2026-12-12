"""tests/test_bench_capture.py — v1.2 台架采集脚本测试

用 virtual 接口模拟台架链路，验证 bench_capture.py 的三个模式逻辑。
不依赖真实硬件。
"""
from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
SRC_DIR = REPO_ROOT / "src"

# 加载 bench_capture 模块
sys.path.insert(0, str(SRC_DIR))
spec = importlib.util.spec_from_file_location("bench_capture", SCRIPTS_DIR / "bench_capture.py")
bench = importlib.util.module_from_spec(spec)
sys.modules["bench_capture"] = bench
spec.loader.exec_module(bench)


class TestModeProbe(unittest.TestCase):
    """硬件自检模式"""

    def test_probe_returns_zero(self):
        """probe 模式应返回 0（成功）"""
        with patch("builtins.print"):
            result = bench.mode_probe()
        self.assertEqual(result, 0)

    def test_probe_checks_python_can(self):
        """probe 应检测 python-can"""
        with patch("builtins.print") as mock_print:
            bench.mode_probe()
        output = " ".join(str(c) for c in mock_print.call_args_list)
        self.assertIn("python-can", output)

    def test_probe_checks_pyserial(self):
        """probe 应检测 pyserial"""
        with patch("builtins.print") as mock_print:
            bench.mode_probe()
        output = " ".join(str(c) for c in mock_print.call_args_list)
        self.assertIn("pyserial", output)

    def test_probe_lists_adapters(self):
        """probe 应列出常见适配器"""
        with patch("builtins.print") as mock_print:
            bench.mode_probe()
        output = " ".join(str(c) for c in mock_print.call_args_list)
        self.assertIn("slcan", output)
        self.assertIn("gs_usb", output)
        self.assertIn("pcan", output)

    def test_probe_shows_checklist(self):
        """probe 应显示接线检查清单"""
        with patch("builtins.print") as mock_print:
            bench.mode_probe()
        output = " ".join(str(c) for c in mock_print.call_args_list)
        self.assertIn("终端电阻", output)
        self.assertIn("120", output)


class TestModeLoopback(unittest.TestCase):
    """环回测试模式"""

    def test_loopback_returns_zero(self):
        """loopback 模式应返回 0（100% 解码）"""
        with patch("builtins.print"):
            result = bench.mode_loopback(duration=1.0)
        self.assertEqual(result, 0)

    def test_loopback_decodes_all_frames(self):
        """loopback 应解码所有帧"""
        with patch("builtins.print") as mock_print:
            bench.mode_loopback(duration=1.0)
        output = " ".join(str(c) for c in mock_print.call_args_list)
        self.assertIn("100.0%", output)

    def test_loopback_uses_virtual_bms(self):
        """loopback 应使用 VirtualBms"""
        with patch("can_capture.virtual_bms.VirtualBms") as mock_bms:
            mock_bms.return_value.stream.return_value = iter([])
            with patch("builtins.print"):
                bench.mode_loopback(duration=1.0)
            mock_bms.assert_called_once()

    def test_loopback_loads_dbc(self):
        """loopback 应加载 BMS DBC"""
        with patch("builtins.print") as mock_print:
            bench.mode_loopback(duration=1.0)
        output = " ".join(str(c) for c in mock_print.call_args_list)
        self.assertIn("DBC", output)
        self.assertIn("6 messages", output)


class TestModeCapture(unittest.TestCase):
    """正式采集模式（用 mock 模拟硬件）"""

    def _make_args(self, **kwargs):
        """构造 argparse.Namespace"""
        defaults = {
            "mode": "capture",
            "duration": 1.0,
            "dbc": "data/dbc_files/sample_bms_gbt38661.dbc",
            "interface": "virtual",
            "channel": "vcan0",
            "bitrate": 500000,
            "recv_timeout": 1.0,
            "pipeline": False,
            "vehicle_id": "bench001",
            "db": None,
            "quiet": True,
        }
        defaults.update(kwargs)
        return type("Args", (), defaults)()

    def test_capture_with_virtual_interface(self):
        """capture 模式用 virtual 接口应成功"""
        args = self._make_args()
        with patch("builtins.input", return_value=""):  # 跳过安全提示
            with patch("builtins.print"):
                result = bench.mode_capture(args)
        self.assertEqual(result, 0)

    def test_capture_opens_can_reader(self):
        """capture 应打开 CANBusReader"""
        args = self._make_args()
        with patch("can_capture.can_bus_reader.CANBusReader") as mock_reader:
            mock_reader.return_value.open.return_value = None
            mock_reader.return_value.stream.return_value = iter([])
            mock_reader.return_value.resolved_channel = "vcan0"
            with patch("builtins.input", return_value=""):
                with patch("builtins.print"):
                    bench.mode_capture(args)
            mock_reader.return_value.open.assert_called_once()

    def test_capture_loads_dbc(self):
        """capture 应加载 DBC"""
        args = self._make_args()
        with patch("builtins.input", return_value=""):
            with patch("builtins.print") as mock_print:
                bench.mode_capture(args)
        output = " ".join(str(c) for c in mock_print.call_args_list)
        self.assertIn("DBC", output)

    def test_capture_with_pipeline(self):
        """capture --pipeline 应启动编排器"""
        args = self._make_args(pipeline=True)
        with patch("data_pipeline.pipeline_orchestrator.PipelineOrchestrator") as mock_orch:
            mock_orch.return_value.start.return_value = None
            mock_orch.return_value.stop.return_value = None
            mock_orch.return_value.stats = {}
            with patch("builtins.input", return_value=""):
                with patch("builtins.print"):
                    bench.mode_capture(args)
            mock_orch.return_value.start.assert_called_once()
            mock_orch.return_value.stop.assert_called_once()

    def test_capture_handles_open_failure(self):
        """capture 打开失败应返回 1"""
        args = self._make_args(interface="bogus")
        with patch("can_capture.can_bus_reader.CANBusReader") as mock_reader:
            mock_reader.return_value.open.side_effect = ValueError("bogus interface")
            with patch("builtins.input", return_value=""):
                with patch("builtins.print"):
                    result = bench.mode_capture(args)
        self.assertEqual(result, 1)

    def test_capture_missing_dbc_returns_one(self):
        """capture DBC 不存在应返回 1"""
        args = self._make_args(dbc="nonexistent.dbc")
        with patch("builtins.input", return_value=""):
            with patch("builtins.print"):
                result = bench.mode_capture(args)
        self.assertEqual(result, 1)


class TestMainDispatch(unittest.TestCase):
    """main() 分发逻辑"""

    def test_main_probe(self):
        """main --mode probe 调用 mode_probe"""
        with patch("bench_capture.mode_probe", return_value=0) as mock:
            with patch("sys.argv", ["bench_capture.py", "--mode", "probe"]):
                result = bench.main()
        mock.assert_called_once()
        self.assertEqual(result, 0)

    def test_main_loopback(self):
        """main --mode loopback 调用 mode_loopback"""
        with patch("bench_capture.mode_loopback", return_value=0) as mock:
            with patch("sys.argv", ["bench_capture.py", "--mode", "loopback"]):
                result = bench.main()
        mock.assert_called_once()
        self.assertEqual(result, 0)

    def test_main_capture(self):
        """main --mode capture 调用 mode_capture"""
        with patch("bench_capture.mode_capture", return_value=0) as mock:
            with patch("sys.argv", ["bench_capture.py", "--mode", "capture"]):
                result = bench.main()
        mock.assert_called_once()
        self.assertEqual(result, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
