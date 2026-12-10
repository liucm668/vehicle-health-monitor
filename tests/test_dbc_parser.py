"""DBC解析器单元测试 (unittest版，无需pytest)

验证手写解析器的正确性，覆盖：
- 消息/信号解析
- 物理值转换
- 注释和VAL_解析
- 边界情况（空文件、未知ID）
"""

import sys
import unittest
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.can_parser.dbc_parser import DBCParser, SignalDef

SAMPLE_DBC = Path(__file__).parent.parent / "data" / "dbc_files" / "sample_powertrain.dbc"


class TestDBCParsing(unittest.TestCase):
    """DBC文件结构解析测试"""

    @classmethod
    def setUpClass(cls):
        cls.parser = DBCParser(SAMPLE_DBC)

    def test_message_count(self):
        self.assertEqual(self.parser.message_count, 3)

    def test_signal_count(self):
        # FUELCRATE_01(4) + ENGINE_DATA_01(5) + BMS_STATUS_01(5) = 14
        self.assertEqual(self.parser.signal_count, 14)

    def test_get_message_by_id(self):
        msg = self.parser.get_message(1536)
        self.assertIsNotNone(msg)
        self.assertEqual(msg.name, "ENGINE_DATA_01")
        self.assertEqual(msg.dlc, 8)
        self.assertEqual(msg.transmitter, "ECU")

    def test_get_message_unknown_id(self):
        self.assertIsNone(self.parser.get_message(0xDEADBEEF))

    def test_get_signal_by_name(self):
        sig = self.parser.get_signal("EngineSpeed")
        self.assertIsNotNone(sig)
        self.assertEqual(sig.bit_length, 16)
        self.assertEqual(sig.factor, 0.125)
        self.assertEqual(sig.unit, "rpm")

    def test_signal_comment_parsed(self):
        sig = self.parser.get_signal("EngineSpeed")
        self.assertIn("曲轴位置传感器", sig.comment)

    def test_bms_signal_comment(self):
        sig = self.parser.get_signal("PackCurrent")
        self.assertIn("正值为放电", sig.comment)

    def test_list_signals(self):
        signals = self.parser.list_signals(1536)
        self.assertIn("EngineSpeed", signals)
        self.assertIn("EngineCoolantTemp", signals)
        self.assertEqual(len(signals), 5)

    def test_summary_output(self):
        summary = self.parser.summary()
        self.assertIn("ENGINE_DATA_01", summary)
        self.assertIn("BMS_STATUS_01", summary)


class TestPhysicalConversion(unittest.TestCase):
    """原始值 ↔ 物理值转换测试"""

    def test_unsigned_positive(self):
        sig = SignalDef(
            name="TestSig", message_id=0, start_bit=0, bit_length=16,
            byte_order="little_endian", value_type="+",
            factor=0.125, offset=0,
        )
        # EngineSpeed: raw=8000 → 1000 rpm
        self.assertAlmostEqual(sig.raw_to_physical(8000), 1000.0, places=1)

    def test_signed_negative_current(self):
        """电池电流为有符号信号，负值表示充电"""
        sig = SignalDef(
            name="PackCurrent", message_id=0, start_bit=16, bit_length=16,
            byte_order="little_endian", value_type="-",
            factor=0.1, offset=0,
        )
        # Charging at -50A → raw = -500
        self.assertAlmostEqual(sig.raw_to_physical(-500), -50.0, places=1)
        # Discharging at 100A → raw = 1000
        self.assertAlmostEqual(sig.raw_to_physical(1000), 100.0, places=1)

    def test_offset_conversion(self):
        """温度信号带偏移: physical = raw * 1 + (-40)"""
        sig = SignalDef(
            name="CoolantTemp", message_id=0, start_bit=24, bit_length=8,
            byte_order="little_endian", value_type="+",
            factor=1.0, offset=-40,
        )
        # raw=40 → 0°C, raw=130 → 90°C
        self.assertAlmostEqual(sig.raw_to_physical(40), 0.0, places=1)
        self.assertAlmostEqual(sig.raw_to_physical(130), 90.0, places=1)

    def test_roundtrip(self):
        """raw → physical → raw 应保持一致"""
        sig = SignalDef(
            name="SOC", message_id=0, start_bit=32, bit_length=8,
            byte_order="little_endian", value_type="+",
            factor=0.5, offset=0,
        )
        for raw in [0, 50, 100, 200, 255]:
            physical = sig.raw_to_physical(raw)
            recovered = sig.physical_to_raw(physical)
            self.assertEqual(recovered, raw)


class TestEdgeCases(unittest.TestCase):
    """边界情况测试"""

    def test_nonexistent_file(self):
        with self.assertRaises(FileNotFoundError):
            DBCParser("/nonexistent/path/file.dbc")

    def test_empty_dbc(self):
        # 两处修正：
        # 1) 原先用 NamedTemporaryFile(delete=False) 且从不删除，每跑一次就在
        #    临时目录漏一个 tmpXXXXXXXX.dbc（仓库根下确实残留过一个）。
        # 2) 不能改用 tempfile.TemporaryDirectory()：本机沙箱拒绝系统 temp 区
        #    的 chmod，会抛 PermissionError [WinError 5]。改走仓库既有约定
        #    data/_test_output/（已在 .gitignore 里，test_data_pipeline.py 同款）。
        out_dir = Path(__file__).resolve().parent.parent / "data" / "_test_output"
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / "empty_fixture.dbc"
        try:
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                f.write('VERSION ""\n\nNS_ :\n\nBS_:\n\nBU_:\n')
            parser = DBCParser(str(path))
            self.assertEqual(parser.message_count, 0)
            self.assertEqual(parser.signal_count, 0)
        finally:
            path.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
