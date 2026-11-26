"""CAN解码器单元测试 (unittest版，无需pytest)

验证从原始字节到物理值的完整解码链路。
使用手工构造的测试数据，确保位提取逻辑正确。
"""

import sys
import unittest
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.can_parser.dbc_parser import DBCParser, SignalDef
from src.can_parser.can_decoder import CANDecoder


SAMPLE_DBC = Path(__file__).parent.parent / "data" / "dbc_files" / "sample_powertrain.dbc"


class TestFrameDecoding(unittest.TestCase):
    """整帧解码测试"""

    @classmethod
    def setUpClass(cls):
        parser = DBCParser(SAMPLE_DBC)
        cls.decoder = CANDecoder(parser)

    def test_decode_engine_data(self):
        """ENGINE_DATA_01 (ID=1536): EngineSpeed=1000rpm, CoolantTemp=90°C"""
        # Construct 8-byte payload:
        # EngineSpeed: 8000 raw (0x1F40) at bits [0:16] little-endian → bytes[0]=0x40, bytes[1]=0x1F
        # ActualEngPctTorque: 75 raw at bits [16:24]
        # EngineCoolantTemp: 130 raw (90°C) at bits [24:32]
        data = bytes([0x40, 0x1F, 0x4B, 0x82, 0x00, 0x00, 0x00, 0x00])
        result = self.decoder.decode(frame_id=1536, data=data, timestamp=1.0)

        self.assertIsNotNone(result)
        self.assertEqual(result.message_name, "ENGINE_DATA_01")
        self.assertAlmostEqual(result.signals["EngineSpeed"].physical_value, 1000.0, delta=0.125)
        self.assertAlmostEqual(result.signals["EngineCoolantTemp"].physical_value, 90.0, delta=1.0)

    def test_decode_bms_status(self):
        """BMS_STATUS_01 (ID=394240000): PackVoltage=400V, SOC=80%"""
        # PackVoltage: 4000 raw (400.0V) at bits [0:16] LE → 0xA0, 0x0F
        # PackCurrent: 500 raw (50.0A discharge) at bits [16:32] LE signed → 0xF4, 0x01
        # SOC_Display: 160 raw (80.0%) at bits [32:40]
        data = bytes([0xA0, 0x0F, 0xF4, 0x01, 0xA0, 0x00, 0x00, 0x00])
        result = self.decoder.decode(frame_id=394240000, data=data, timestamp=2.0)

        self.assertIsNotNone(result)
        self.assertEqual(result.message_name, "BMS_STATUS_01")
        self.assertAlmostEqual(result.signals["PackVoltage"].physical_value, 400.0, delta=0.1)
        self.assertAlmostEqual(result.signals["SOC_Display"].physical_value, 80.0, delta=0.5)

    def test_unknown_frame_returns_none(self):
        result = self.decoder.decode(frame_id=0xDEADBEEF, data=bytes(8), timestamp=0.0)
        self.assertIsNone(result)

    def test_batch_decode_skips_unknown(self):
        frames = [
            (1536, bytes([0x40, 0x1F, 0x4B, 0x82, 0, 0, 0, 0]), 1.0),
            (0xDEADBEEF, bytes(8), 1.5),  # Should be skipped
            (394240000, bytes([0xA0, 0x0F, 0xF4, 0x01, 0xA0, 0, 0, 0]), 2.0),
        ]
        results = self.decoder.decode_batch(frames)
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0].message_name, "ENGINE_DATA_01")
        self.assertEqual(results[1].message_name, "BMS_STATUS_01")


class TestBitExtraction(unittest.TestCase):
    """底层位提取边界测试"""

    def test_single_bit_signal(self):
        """1-bit信号提取"""
        sig = SignalDef(
            name="Flag", message_id=0, start_bit=0, bit_length=1,
            byte_order="little_endian", value_type="+",
        )
        # Bit 0 set
        raw = CANDecoder._extract_signal(bytes([0x01]), sig)
        self.assertEqual(raw, 1)
        # Bit 0 clear
        raw = CANDecoder._extract_signal(bytes([0x00]), sig)
        self.assertEqual(raw, 0)

    def test_signed_overflow(self):
        """有符号信号最大值/最小值"""
        sig = SignalDef(
            name="Signed8", message_id=0, start_bit=0, bit_length=8,
            byte_order="little_endian", value_type="-",
            factor=1.0, offset=0,
        )
        # Max positive: 0x7F = 127
        self.assertEqual(CANDecoder._extract_signal(bytes([0x7F]), sig), 127)
        # Min negative: 0x80 = -128
        self.assertEqual(CANDecoder._extract_signal(bytes([0x80]), sig), -128)


if __name__ == "__main__":
    unittest.main()
