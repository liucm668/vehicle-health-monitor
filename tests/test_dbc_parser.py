"""DBC解析器单元测试

验证手写解析器的正确性，覆盖：
- 消息/信号解析
- 物理值转换
- 注释和VAL_解析
- 边界情况（空文件、未知ID）
"""

import pytest
from pathlib import Path

from src.can_parser.dbc_parser import DBCParser, SignalDef


SAMPLE_DBC = Path(__file__).parent.parent / "data" / "dbc_files" / "sample_powertrain.dbc"


@pytest.fixture
def parser():
    return DBCParser(SAMPLE_DBC)


class TestDBCParsing:
    """DBC文件结构解析测试"""

    def test_message_count(self, parser: DBCParser):
        assert parser.message_count == 3

    def test_signal_count(self, parser: DBCParser):
        # FUELCRATE_01(4) + ENGINE_DATA_01(5) + BMS_STATUS_01(5) = 14
        assert parser.signal_count == 14

    def test_get_message_by_id(self, parser: DBCParser):
        msg = parser.get_message(1536)
        assert msg is not None
        assert msg.name == "ENGINE_DATA_01"
        assert msg.dlc == 8
        assert msg.transmitter == "ECU"

    def test_get_message_unknown_id(self, parser: DBCParser):
        assert parser.get_message(0xDEADBEEF) is None

    def test_get_signal_by_name(self, parser: DBCParser):
        sig = parser.get_signal("EngineSpeed")
        assert sig is not None
        assert sig.bit_length == 16
        assert sig.factor == 0.125
        assert sig.unit == "rpm"

    def test_signal_comment_parsed(self, parser: DBCParser):
        sig = parser.get_signal("EngineSpeed")
        assert "曲轴位置传感器" in sig.comment

    def test_bms_signal_comment(self, parser: DBCParser):
        sig = parser.get_signal("PackCurrent")
        assert "正值为放电" in sig.comment

    def test_list_signals(self, parser: DBCParser):
        signals = parser.list_signals(1536)
        assert "EngineSpeed" in signals
        assert "EngineCoolantTemp" in signals
        assert len(signals) == 5

    def test_summary_output(self, parser: DBCParser):
        summary = parser.summary()
        assert "ENGINE_DATA_01" in summary
        assert "BMS_STATUS_01" in summary


class TestPhysicalConversion:
    """原始值 ↔ 物理值转换测试"""

    def test_unsigned_positive(self):
        sig = SignalDef(
            name="TestSig", message_id=0, start_bit=0, bit_length=16,
            byte_order="little_endian", value_type="+",
            factor=0.125, offset=0,
        )
        # EngineSpeed: raw=8000 → 1000 rpm
        assert sig.raw_to_physical(8000) == 1000.0

    def test_signed_negative_current(self):
        """电池电流为有符号信号，负值表示充电"""
        sig = SignalDef(
            name="PackCurrent", message_id=0, start_bit=16, bit_length=16,
            byte_order="little_endian", value_type="-",
            factor=0.1, offset=0,
        )
        # Charging at -50A → raw = -500
        assert sig.raw_to_physical(-500) == -50.0
        # Discharging at 100A → raw = 1000
        assert sig.raw_to_physical(1000) == 100.0

    def test_offset_conversion(self):
        """温度信号带偏移: physical = raw * 1 + (-40)"""
        sig = SignalDef(
            name="CoolantTemp", message_id=0, start_bit=24, bit_length=8,
            byte_order="little_endian", value_type="+",
            factor=1.0, offset=-40,
        )
        # raw=40 → 0°C, raw=130 → 90°C
        assert sig.raw_to_physical(40) == 0.0
        assert sig.raw_to_physical(130) == 90.0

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
            assert recovered == raw


class TestEdgeCases:
    """边界情况测试"""

    def test_nonexistent_file(self):
        with pytest.raises(FileNotFoundError):
            DBCParser("/nonexistent/path/file.dbc")

    def test_empty_data_dir(self, tmp_path):
        empty_dbc = tmp_path / "empty.dbc"
        empty_dbc.write_text("VERSION \"\"\n\nNS_ :\n\nBS_:\n\nBU_:\n")
        parser = DBCParser(empty_dbc)
        assert parser.message_count == 0
        assert parser.signal_count == 0
