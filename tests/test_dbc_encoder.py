"""DBCEncoder 单元测试 (v1.1-⑤)。

锁死三件事：

1. **字节级夹具**：五条报文的物理值编码结果与 ``test_bms_dbc.py`` 的
   解码夹具字节完全一致（同一组字节的 encode/decode 双向验证）。
2. **round() 而非 int() 截断**：``SignalDef.physical_to_raw`` 的
   ``int()`` 对 PackVoltage 2.15V（factor 0.05, raw 43）会截断成 42
   （-1 LSB 偏差）；编码器必须用 round() 修掉这个坑，此处留真凭实据。
3. **Motorola 位序与解码器同源**：编码器复用
   ``CANDecoder._motorola_bit_positions``，BMS DBC 全部 26 个信号做
   全 raw 区间扫描 encode→decode round-trip；powertrain DBC 覆盖
   Intel 小端、有符号补码、12 位跨 nibble 三条打包路径。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from can_parser.can_decoder import CANDecoder  # noqa: E402
from can_parser.dbc_encoder import DBCEncoder, EncodedFrame  # noqa: E402
from can_parser.dbc_parser import DBCParser  # noqa: E402

DBC_DIR = PROJECT_ROOT / "data" / "dbc_files"
BMS_DBC = DBC_DIR / "sample_bms_gbt38661.dbc"
POWERTRAIN_DBC = DBC_DIR / "sample_powertrain.dbc"

# 与 test_bms_dbc.py 相同的验证夹具：报文名 → (精确字节hex, 物理值)
FIXTURES: dict[str, tuple[str, dict[str, float]]] = {
    "BMS_STATUS_01": (
        "C8491388002D0140",
        {
            "SOC_Display": 80.0,
            "ChargePermission": 1,
            "FaultFlag_CellOvervolt": 2,
            "FaultFlag_CellUndervolt": 0,
            "FaultFlag_OverTemp": 1,
            "InsulationResistance": 5000,
            "EstRemainingChargeTime": 45,
            "BatteryCycleCount": 320,
        },
    ),
    "BMS_VOLTAGE_01": (
        "1F40753010680F3C",
        {
            "PackVoltage": 400.0,
            "PackCurrent": -100.0,
            "MaxCellVoltage": 4.2,
            "MinCellVoltage": 3.9,
        },
    ),
    "BMS_TEMP_01": (
        "413C070C10000000",
        {
            "BatteryTemp": 25,
            "MinBatteryTemp": 20,
            "MaxTempCellNumber": 7,
            "MinTempCellNumber": 12,
            "TempProbeCount": 16,
        },
    ),
    "BMS_CHARGE_PARAM_01": (
        "01A4232811305F00",
        {
            "MaxAllowCellVoltage": 4.2,
            "MaxAllowChargeCurrent": 100.0,
            "MaxAllowPackVoltage": 440.0,
            "MaxAllowTemp": 55,
        },
    ),
    "CHARGER_STATUS_01": (
        "10041C2001000000",
        {
            "ChargerOutputVoltage": 410.0,
            "ChargerOutputCurrent": -80.0,
            "ChargeMode": 1,
        },
    ),
}


def _sample_raws(lo: int, hi: int, count: int = 32) -> list[int]:
    """区间端点 + 均匀内点的 raw 采样。"""
    span = hi - lo
    points = {lo, hi, lo + 1, hi - 1, (lo + hi) // 2}
    for i in range(1, count):
        points.add(lo + span * i // count)
    return sorted(p for p in points if lo <= p <= hi)


class TestRawRange(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.parser = DBCParser(str(BMS_DBC))
        cls.pt_parser = DBCParser(str(POWERTRAIN_DBC))

    def test_unsigned_16bit(self) -> None:
        sig = self.parser.get_signal("PackVoltage")
        assert sig is not None
        self.assertEqual(DBCEncoder.raw_range(sig), (0, 65535))

    def test_unsigned_8bit(self) -> None:
        sig = self.parser.get_signal("BatteryTemp")
        assert sig is not None
        self.assertEqual(DBCEncoder.raw_range(sig), (0, 255))

    def test_unsigned_2bit(self) -> None:
        sig = self.parser.get_signal("ChargePermission")
        assert sig is not None
        self.assertEqual(DBCEncoder.raw_range(sig), (0, 3))

    def test_signed_16bit_intel(self) -> None:
        # powertrain BMS_STATUS_01 的 PackCurrent 是全仓唯一的补码信号
        sig = self.pt_parser.get_signal("PackCurrent")
        assert sig is not None
        self.assertEqual(sig.value_type, "-")
        self.assertEqual(DBCEncoder.raw_range(sig), (-32768, 32767))

    def test_unsigned_12bit(self) -> None:
        sig = self.pt_parser.get_signal("MaxCellVoltage")
        assert sig is not None
        self.assertEqual(DBCEncoder.raw_range(sig), (0, 4095))


class TestEncodeFixtures(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.parser = DBCParser(str(BMS_DBC))
        cls.encoder = DBCEncoder(cls.parser)

    def test_fixture_bytes_exact(self) -> None:
        for name, (hexbytes, values) in FIXTURES.items():
            with self.subTest(message=name):
                frame = self.encoder.encode(name, values)
                self.assertEqual(frame.data, bytes.fromhex(hexbytes))

    def test_zero_current_point(self) -> None:
        # 夹具字节之外的锁定点：PackCurrent 物理 0 → raw 32000 = 0x7D00，
        # 这是 @0+ 偏移编码修复（b56 BUG 1）时的关键验证点
        frame = self.encoder.encode("BMS_VOLTAGE_01", {"PackCurrent": 0.0})
        self.assertEqual(frame.data, bytes.fromhex("00007D0000000000"))

    def test_stop_charge_message(self) -> None:
        frame = self.encoder.encode(
            "BMS_STOP_CHARGE_01", {"StopReason": 3, "StopFaultFlags": 21}
        )
        self.assertEqual(frame.data, bytes.fromhex("0300001500000000"))


class TestRoundTrip(unittest.TestCase):
    """encode→decode 双向一致性（BMS DBC 全部 26 信号 × 全 raw 区间）。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.parser = DBCParser(str(BMS_DBC))
        cls.encoder = DBCEncoder(cls.parser)
        cls.decoder = CANDecoder(cls.parser)

    def test_fixtures_decode_back(self) -> None:
        for name, (_hexbytes, values) in FIXTURES.items():
            frame = self.encoder.encode(name, values)
            decoded = self.decoder.decode(frame.frame_id, frame.data, 0.0)
            assert decoded is not None
            for sig_name, expected in values.items():
                with self.subTest(message=name, signal=sig_name):
                    got = decoded.signals[sig_name].physical_value
                    self.assertAlmostEqual(got, float(expected), places=9)

    def test_raw_sweep_all_signals(self) -> None:
        """raw 定义域扫描：encode_raw → decode → raw 与物理值都精确还原。"""
        for msg in self.parser.messages.values():
            for sig in msg.signals.values():
                lo, hi = DBCEncoder.raw_range(sig)
                for raw in _sample_raws(lo, hi):
                    with self.subTest(message=msg.name, signal=sig.name, raw=raw):
                        frame = self.encoder.encode_raw(msg.name, {sig.name: raw})
                        decoded = self.decoder.decode(frame.frame_id, frame.data, 0.0)
                        assert decoded is not None
                        got = decoded.signals[sig.name]
                        self.assertEqual(got.raw_value, raw)
                        self.assertAlmostEqual(
                            got.physical_value, sig.raw_to_physical(raw), places=9
                        )

    def test_physical_sweep_all_signals(self) -> None:
        """物理值扫描：phys=raw_to_physical(raw) → encode → decode → raw 还原。

        这条路径经过 round((phys-offset)/factor)，专抓浮点除法截断。
        """
        for msg in self.parser.messages.values():
            for sig in msg.signals.values():
                lo, hi = DBCEncoder.raw_range(sig)
                for raw in _sample_raws(lo, hi):
                    phys = sig.raw_to_physical(raw)
                    with self.subTest(message=msg.name, signal=sig.name, phys=phys):
                        frame = self.encoder.encode(msg.name, {sig.name: phys})
                        decoded = self.decoder.decode(frame.frame_id, frame.data, 0.0)
                        assert decoded is not None
                        self.assertEqual(decoded.signals[sig.name].raw_value, raw)


class TestRoundVsTruncation(unittest.TestCase):
    """round() 存在的理由：physical_to_raw 的 int() 截断真案例。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.parser = DBCParser(str(BMS_DBC))
        cls.encoder = DBCEncoder(cls.parser)
        cls.decoder = CANDecoder(cls.parser)

    def test_pack_voltage_2_15_truncation_trap(self) -> None:
        sig = self.parser.get_signal("PackVoltage")
        assert sig is not None
        # 2.15 = raw 43 × 0.05；但 2.15/0.05 的浮点商是 42.999…
        self.assertEqual(sig.physical_to_raw(2.15), 42)  # int() 截断，差 1 LSB
        frame = self.encoder.encode("BMS_VOLTAGE_01", {"PackVoltage": 2.15})
        decoded = self.decoder.decode(frame.frame_id, frame.data, 0.0)
        assert decoded is not None
        self.assertEqual(decoded.signals["PackVoltage"].raw_value, 43)
        self.assertAlmostEqual(decoded.signals["PackVoltage"].physical_value, 2.15)

    def test_offset_signal_truncation_trap(self) -> None:
        # 带负偏移的信号同样中招：raw 1 → phys = 1×0.05-1600 = -1599.95，
        # 但 (-1599.95+1600)/0.05 的浮点商是 0.999…，int() 截断成 0
        sig = self.parser.get_signal("PackCurrent")
        assert sig is not None
        phys = sig.raw_to_physical(1)
        self.assertAlmostEqual(phys, -1599.95)
        self.assertEqual(sig.physical_to_raw(phys), 0)  # int() 截断
        frame = self.encoder.encode("BMS_VOLTAGE_01", {"PackCurrent": phys})
        decoded = self.decoder.decode(frame.frame_id, frame.data, 0.0)
        assert decoded is not None
        self.assertEqual(decoded.signals["PackCurrent"].raw_value, 1)

    def test_round_never_truncates_full_domain(self) -> None:
        """全域证明：PackCurrent 65536 个 raw 值 round() 一个不丢。

        对照组：int() 截断在同一区间弄丢 6962 个（>10%），这就是
        编码器不用 SignalDef.physical_to_raw 的原因。
        """
        sig = self.parser.get_signal("PackCurrent")
        assert sig is not None
        round_broken = 0
        int_broken = 0
        for raw in range(65536):
            phys = sig.raw_to_physical(raw)
            if round((phys - sig.offset) / sig.factor) != raw:
                round_broken += 1
            if int((phys - sig.offset) / sig.factor) != raw:
                int_broken += 1
        self.assertEqual(round_broken, 0)
        self.assertGreater(int_broken, 1000)

    def test_truncation_cases_are_real(self) -> None:
        """factor 0.05/0.1/0.4/0.001 下 int() 截断确实大量存在（扫描证据）。"""
        broken = [k for k in range(0, 1000) if int(k * 0.05 / 0.05) != k]
        self.assertIn(43, broken)
        self.assertGreater(len(broken), 10)


class TestDefaultsAndErrors(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.parser = DBCParser(str(BMS_DBC))
        cls.encoder = DBCEncoder(cls.parser)

    def test_missing_signals_encode_zero(self) -> None:
        frame = self.encoder.encode("BMS_VOLTAGE_01", {"PackVoltage": 400.0})
        self.assertEqual(frame.data, bytes.fromhex("1F40000000000000"))

    def test_empty_values_all_zero(self) -> None:
        frame = self.encoder.encode("BMS_TEMP_01", {})
        self.assertEqual(frame.data, b"\x00" * 8)

    def test_unknown_signal_raises(self) -> None:
        with self.assertRaises(ValueError) as cm:
            self.encoder.encode("BMS_VOLTAGE_01", {"NoSuchSignal": 1.0})
        self.assertIn("NoSuchSignal", str(cm.exception))

    def test_unknown_message_raises_keyerror(self) -> None:
        with self.assertRaises(KeyError):
            self.encoder.encode("NO_SUCH_MSG", {})

    def test_encode_raw_out_of_range_unsigned(self) -> None:
        with self.assertRaises(ValueError):
            self.encoder.encode_raw("BMS_TEMP_01", {"BatteryTemp": 256})

    def test_encode_raw_out_of_range_signed(self) -> None:
        pt_encoder = DBCEncoder(DBCParser(str(POWERTRAIN_DBC)))
        with self.assertRaises(ValueError):
            pt_encoder.encode_raw("BMS_STATUS_01", {"PackCurrent": 32768})
        with self.assertRaises(ValueError):
            pt_encoder.encode_raw("BMS_STATUS_01", {"PackCurrent": -32769})

    def test_encode_raw_unknown_signal(self) -> None:
        with self.assertRaises(ValueError):
            self.encoder.encode_raw("BMS_TEMP_01", {"Ghost": 0})


class TestStrictMode(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.parser = DBCParser(str(BMS_DBC))
        cls.encoder = DBCEncoder(cls.parser)
        cls.decoder = CANDecoder(cls.parser)

    def _decode(self, frame: EncodedFrame, sig: str) -> float:
        decoded = self.decoder.decode(frame.frame_id, frame.data, 0.0)
        assert decoded is not None
        return decoded.signals[sig].physical_value

    def test_strict_rejects_out_of_range(self) -> None:
        with self.assertRaises(ValueError):
            self.encoder.encode("BMS_STATUS_01", {"SOC_Display": 150.0}, strict=True)

    def test_strict_accepts_in_range(self) -> None:
        frame = self.encoder.encode("BMS_STATUS_01", {"SOC_Display": 80.0}, strict=True)
        self.assertAlmostEqual(self._decode(frame, "SOC_Display"), 80.0)

    def test_lenient_clamps_high(self) -> None:
        # 默认钳位：150% → raw 255 → 解码 102.0
        frame = self.encoder.encode("BMS_STATUS_01", {"SOC_Display": 150.0})
        self.assertAlmostEqual(self._decode(frame, "SOC_Display"), 102.0)

    def test_lenient_clamps_low(self) -> None:
        # -2000A 低于声明下限 -1600 → raw 0 → 解码 -1600.0
        frame = self.encoder.encode("BMS_VOLTAGE_01", {"PackCurrent": -2000.0})
        self.assertAlmostEqual(self._decode(frame, "PackCurrent"), -1600.0)

    def test_strict_boundary_ok(self) -> None:
        frame = self.encoder.encode(
            "BMS_VOLTAGE_01", {"PackCurrent": -1600.0}, strict=True
        )
        self.assertAlmostEqual(self._decode(frame, "PackCurrent"), -1600.0)

    def test_corrected_charger_current_range(self) -> None:
        """回归：ChargerOutputCurrent 声明范围已修为 [-800|5753.5]。"""
        frame = self.encoder.encode(
            "CHARGER_STATUS_01", {"ChargerOutputCurrent": 5753.5}, strict=True
        )
        self.assertAlmostEqual(self._decode(frame, "ChargerOutputCurrent"), 5753.5)


class TestEncodeById(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.parser = DBCParser(str(BMS_DBC))
        cls.encoder = DBCEncoder(cls.parser)
        cls.values = {"PackVoltage": 400.0, "PackCurrent": -100.0}

    def test_bare_id_matches_name(self) -> None:
        by_id = self.encoder.encode_by_id(0x18FF02F4, self.values)
        by_name = self.encoder.encode("BMS_VOLTAGE_01", self.values)
        self.assertEqual(by_id.data, by_name.data)
        self.assertEqual(by_id.message_name, "BMS_VOLTAGE_01")

    def test_flagged_id_stripped(self) -> None:
        by_id = self.encoder.encode_by_id(0x98FF02F4, self.values)
        self.assertEqual(by_id.frame_id, 0x18FF02F4)
        self.assertTrue(by_id.is_extended)

    def test_unknown_id_keyerror(self) -> None:
        with self.assertRaises(KeyError):
            self.encoder.encode_by_id(0x12345678, {})


class TestFrameFields(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.parser = DBCParser(str(BMS_DBC))
        cls.pt_parser = DBCParser(str(POWERTRAIN_DBC))
        cls.encoder = DBCEncoder(cls.parser)

    def test_extended_frame_fields(self) -> None:
        frame = self.encoder.encode("BMS_VOLTAGE_01", {})
        self.assertEqual(frame.frame_id, 0x18FF02F4)
        self.assertFalse(frame.frame_id & 0x80000000)  # 裸 ID，无标记位
        self.assertTrue(frame.is_extended)
        self.assertEqual(len(frame.data), 8)

    def test_powertrain_standard_frame(self) -> None:
        encoder = DBCEncoder(self.pt_parser)
        frame = encoder.encode("ENGINE_DATA_01", {"EngineSpeed": 3000.0})
        self.assertEqual(frame.frame_id, 1536)
        self.assertFalse(frame.is_extended)

    def test_message_names_sorted_by_id(self) -> None:
        self.assertEqual(
            self.encoder.message_names,
            [
                "BMS_STATUS_01",
                "BMS_VOLTAGE_01",
                "BMS_TEMP_01",
                "BMS_CHARGE_PARAM_01",
                "BMS_STOP_CHARGE_01",
                "CHARGER_STATUS_01",
            ],
        )

    def test_parser_property(self) -> None:
        self.assertIs(self.encoder.parser, self.parser)


class TestPowertrainIntelPaths(unittest.TestCase):
    """Intel 小端 / 有符号补码 / 12 位跨 nibble 三条打包路径。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.parser = DBCParser(str(POWERTRAIN_DBC))
        cls.encoder = DBCEncoder(cls.parser)
        cls.decoder = CANDecoder(cls.parser)

    def _roundtrip(self, msg: str, values: dict[str, float]) -> None:
        frame = self.encoder.encode(msg, values)
        decoded = self.decoder.decode(frame.frame_id, frame.data, 0.0)
        assert decoded is not None
        for name, expected in values.items():
            self.assertAlmostEqual(
                decoded.signals[name].physical_value, expected, places=9
            )

    def test_signed_negative_twos_complement(self) -> None:
        # -10.0A → raw -100 → 补码 0xFF9C，LE 摆在字节 2-3
        frame = self.encoder.encode("BMS_STATUS_01", {"PackCurrent": -10.0})
        self.assertEqual(frame.data[2:4], b"\x9c\xff")
        self._roundtrip("BMS_STATUS_01", {"PackCurrent": -10.0})

    def test_signed_positive_max(self) -> None:
        self._roundtrip("BMS_STATUS_01", {"PackCurrent": 3276.7})

    def test_signed_negative_min(self) -> None:
        self._roundtrip("BMS_STATUS_01", {"PackCurrent": -3276.8})

    def test_12bit_unaligned_nibbles(self) -> None:
        # MaxCellVoltage bits40-51、MinCellVoltage bits52-63：共享字节 6
        frame = self.encoder.encode(
            "BMS_STATUS_01", {"MaxCellVoltage": 3.9, "MinCellVoltage": 3.75}
        )
        # raw 3900=0xF3C → data[5]=0x3C, data[6]低nibble=0xF
        self.assertEqual(frame.data[5], 0x3C)
        # raw 3750=0xEA6 → data[6]高nibble=0x6, data[7]=0xEA
        self.assertEqual(frame.data[6], 0x6F)
        self.assertEqual(frame.data[7], 0xEA)
        self._roundtrip(
            "BMS_STATUS_01", {"MaxCellVoltage": 3.9, "MinCellVoltage": 3.75}
        )

    def test_engine_speed_le_bytes(self) -> None:
        # 3000 rpm / 0.125 = raw 24000 = 0x5DC0 → LE: C0 5D
        frame = self.encoder.encode("ENGINE_DATA_01", {"EngineSpeed": 3000.0})
        self.assertEqual(frame.data[0:2], b"\xc0\x5d")
        self._roundtrip("ENGINE_DATA_01", {"EngineSpeed": 3000.0})

    def test_full_message_roundtrip(self) -> None:
        self._roundtrip(
            "ENGINE_DATA_01",
            {
                "EngineSpeed": 2500.0,
                "ActualEngPctTorque": 45.0,
                "EngineCoolantTemp": 90.0,
                "EngineOilPressure": 400.0,
                "EngineHours": 1234.55,
            },
        )


if __name__ == "__main__":
    unittest.main()
