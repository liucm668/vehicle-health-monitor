"""CAN解码器单元测试

验证从原始字节到物理值的完整解码链路。
使用手工构造的测试数据，确保位提取逻辑正确。
"""

import pytest
from pathlib import Path

from src.can_parser.dbc_parser import DBCParser
from src.can_parser.can_decoder import CANDecoder


SAMPLE_DBC = Path(__file__).parent.parent / "data" / "dbc_files" / "sample_powertrain.dbc"


@pytest.fixture
def decoder():
    parser = DBCParser(SAMPLE_DBC)
    return CANDecoder(parser)


class TestFrameDecoding:
    """整帧解码测试"""

    def test_decode_engine_data(self, decoder: CANDecoder):
        """ENGINE_DATA_01 (ID=1536): EngineSpeed=1000rpm, CoolantTemp=90°C"""
        # Construct 8-byte payload:
        # EngineSpeed: 8000 raw (0x1F40) at bits [0:16] little-endian → bytes[0]=0x40, bytes[1]=0x1F
        # ActualEngPctTorque: 75 raw (75% torque, physical=75-125=-50%) at bits [16:24]
        # EngineCoolantTemp: 130 raw (90°C) at bits [24:32]
        # Rest zeros
        data = bytes([0x40, 0x1F, 0x4B, 0x82, 0x00, 0x00, 0x00, 0x00])
        result = decoder.decode(frame_id=1536, data=data, timestamp=1.0)

        assert result is not None
        assert result.message_name == "ENGINE_DATA_01"
        assert result.signals["EngineSpeed"].physical_value == pytest.approx(1000.0, abs=0.125)
        assert result.signals["EngineCoolantTemp"].physical_value == pytest.approx(90.0, abs=1.0)

    def test_decode_bms_status(self, decoder: CANDecoder):
        """BMS_STATUS_01 (ID=394240000): PackVoltage=400V, SOC=80%"""
        # PackVoltage: 4000 raw (400.0V) at bits [0:16] LE → 0xA0, 0x0F
        # PackCurrent: 500 raw (50.0A discharge) at bits [16:32] LE signed → 0xF4, 0x01
        # SOC_Display: 160 raw (80.0%) at bits [32:40]
        data = bytes([0xA0, 0x0F, 0xF4, 0x01, 0xA0, 0x00, 0x00, 0x00])
        result = decoder.decode(frame_id=394240000, data=data, timestamp=2.0)

        assert result is not None
        assert result.message_name == "BMS_STATUS_01"
        assert result.signals["PackVoltage"].physical_value == pytest.approx(400.0, abs=0.1)
        assert result.signals["SOC_Display"].physical_value == pytest.approx(80.0, abs=0.5)

    def test_unknown_frame_returns_none(self, decoder: CANDecoder):
        result = decoder.decode(frame_id=0xDEADBEEF, data=bytes(8), timestamp=0.0)
        assert result is None

    def test_batch_decode_skips_unknown(self, decoder: CANDecoder):
        frames = [
            (1536, bytes([0x40, 0x1F, 0x4B, 0x82, 0, 0, 0, 0]), 1.0),
            (0xDEADBEEF, bytes(8), 1.5),  # Should be skipped
            (394240000, bytes([0xA0, 0x0F, 0xF4, 0x01, 0xA0, 0, 0, 0]), 2.0),
        ]
        results = decoder.decode_batch(frames)
        assert len(results) == 2
        assert results[0].message_name == "ENGINE_DATA_01"
        assert results[1].message_name == "BMS_STATUS_01"


class TestBitExtraction:
    """底层位提取边界测试"""

    def test_single_bit_signal(self):
        """1-bit信号提取"""
        from src.can_parser.dbc_parser import SignalDef
        sig = SignalDef(
            name="Flag", message_id=0, start_bit=0, bit_length=1,
            byte_order="little_endian", value_type="+",
        )
        # Bit 0 set
        raw = CANDecoder._extract_signal(bytes([0x01]), sig)
        assert raw == 1
        # Bit 0 clear
        raw = CANDecoder._extract_signal(bytes([0x00]), sig)
        assert raw == 0

    def test_signed_overflow(self):
        """有符号信号最大值/最小值"""
        from src.can_parser.dbc_parser import SignalDef
        sig = SignalDef(
            name="Signed8", message_id=0, start_bit=0, bit_length=8,
            byte_order="little_endian", value_type="-",
            factor=1.0, offset=0,
        )
        # Max positive: 0x7F = 127
        assert CANDecoder._extract_signal(bytes([0x7F]), sig) == 127
        # Min negative: 0x80 = -128
        assert CANDecoder._extract_signal(bytes([0x80]), sig) == -128
