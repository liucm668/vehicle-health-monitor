"""data/dbc_files/sample_bms_gbt38661.dbc 的回归测试，兼带两个真实 bug 的防回归。

这份 DBC 的报文名与语义取自 GB/T 27930-2015（BMS 与充电机的 CAN 通信协议），
故障诊断项对应 GB/T 38661-2020，但**位布局/PGN/分辨率是本项目的工程建模**——
GB/T 27930 全文付费，无法核对逐位定义。详见 DBC 文件头的 CM_ 溯源声明。

顺带锁死这次为了写它才暴露出来的两个真 bug：

1. ``can_decoder`` 的 Motorola（大端 @0）提取：旧实现把大端信号当连续区间，
   ``lsb = msb - bit_length + 1``，一旦跨字节就得到负数，直接
   ``ValueError: negative shift count``。仓库里既有的 sample_powertrain.dbc
   全用 ``@1`` 小端，所以这条路径过去 0 覆盖——而 docstring 却写着支持大端。
2. ``dbc_parser`` 的扩展帧 ID 标记位：Vector DBC 把 29 位 ID 或上
   ``0x80000000``，而 python-can 的 ``msg.arbitration_id`` 是不带标记位的裸 ID。
   不剥掉标记位，BO_/CM_/VAL_ 三处都会查不到表。
"""

from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from can_parser.can_decoder import CANDecoder  # noqa: E402
from can_parser.dbc_parser import DBCParser  # noqa: E402

DBC_DIR = PROJECT_ROOT / "data" / "dbc_files"
BMS_DBC = DBC_DIR / "sample_bms_gbt38661.dbc"
POWERTRAIN_DBC = DBC_DIR / "sample_powertrain.dbc"

EXTENDED_ID_FLAG = 0x80000000


def _to_pipeline_signals(frame) -> dict:
    """把 decode() 的输出转成 on_decoded_frame() 声明的形状

    CANDecoder.decode() 返回 DecodedFrame，其 .signals 是 dict[str, DecodedSignal]
    （对象，物理值在 .physical_value）；而 PipelineOrchestrator.on_decoded_frame()
    的签名是 signals: dict[str, dict[str, Any]]，内部按 ["value"]/["unit"]/["raw"]
    取值。仓库里此前没有任何代码把这两头接起来，所以「CAN 帧 -> 解码 -> 异常
    检测」这条链路根本没法端到端跑通——pipeline_orchestrator 覆盖率卡在 64%
    正是这个原因。这个适配函数就是补上缺的那一环。
    """
    return {
        name: {"value": sig.physical_value, "unit": sig.unit, "raw": sig.raw_value}
        for name, sig in frame.signals.items()
    }


# (消息名, 裸ID, 帧字节十六进制, {信号名: 期望物理值})
# 帧字节是用 SignalDef.physical_to_raw + _motorola_bit_positions 反向编码、
# 再手工核对过字节位置的，不是从解码结果倒抄的——倒抄等于自证。
FRAME_FIXTURES = [
    (
        "BMS_VOLTAGE_01",
        0x18FF02F4,
        "1F 40 75 30 10 68 0F 3C",
        {
            "PackVoltage": 400.0,
            "PackCurrent": -100.0,
            "MaxCellVoltage": 4.2,
            "MinCellVoltage": 3.9,
        },
    ),
    (
        "BMS_TEMP_01",
        0x18FF03F4,
        "41 3C 07 0C 10 00 00 00",
        {
            "BatteryTemp": 25.0,
            "MinBatteryTemp": 20.0,
            "MaxTempCellNumber": 7.0,
            "MinTempCellNumber": 12.0,
            "TempProbeCount": 16.0,
        },
    ),
    (
        "BMS_STATUS_01",
        0x18FF01F4,
        "C8 49 13 88 00 2D 01 40",
        {
            "SOC_Display": 80.0,
            "ChargePermission": 1.0,
            "FaultFlag_CellOvervolt": 2.0,
            "FaultFlag_CellUndervolt": 0.0,
            "FaultFlag_OverTemp": 1.0,
            "InsulationResistance": 5000.0,
            "EstRemainingChargeTime": 45.0,
            "BatteryCycleCount": 320.0,
        },
    ),
    (
        "BMS_CHARGE_PARAM_01",
        0x18FF05F4,
        "01 A4 23 28 11 30 5F 00",
        {
            "MaxAllowCellVoltage": 4.2,
            "MaxAllowChargeCurrent": 100.0,
            "MaxAllowPackVoltage": 440.0,
            "MaxAllowTemp": 55.0,
        },
    ),
    (
        "CHARGER_STATUS_01",
        0x18FF0756,
        "10 04 1C 20 01 00 00 00",
        {
            "ChargerOutputVoltage": 410.0,
            "ChargerOutputCurrent": -80.0,
            "ChargeMode": 1.0,
        },
    ),
]

# pipeline_orchestrator.enable_anomaly_detection() 默认装载的 7 条国标规则，
# 只认这几个信号名；DBC 改名就会静默失配，所以钉死在这里。
RULE_ENGINE_SIGNALS = (
    "MaxCellVoltage",
    "MinCellVoltage",
    "PackVoltage",
    "SOC_Display",
    "BatteryTemp",
)


class TestBmsDbcStructure(unittest.TestCase):
    """DBC 解析层：报文/信号规模、扩展帧标记位、溯源元数据是否真的挂上了"""

    @classmethod
    def setUpClass(cls):
        cls.parser = DBCParser(BMS_DBC)

    def test_message_and_signal_counts(self):
        self.assertEqual(len(self.parser.messages), 6)
        total_signals = sum(len(m.signals) for m in self.parser.messages.values())
        self.assertEqual(total_signals, 26)

    def test_extended_flag_stripped_from_message_ids(self):
        """python-can 给的是裸 ID，查表必须能直接命中"""
        for raw_id in (
            0x18FF01F4,
            0x18FF02F4,
            0x18FF03F4,
            0x18FF05F4,
            0x18FF06F4,
            0x18FF0756,
        ):
            msg = self.parser.get_message(raw_id)
            self.assertIsNotNone(msg, f"裸ID 0x{raw_id:08X} 查不到消息")
            self.assertEqual(msg.frame_id, raw_id)
            self.assertTrue(msg.is_extended, f"{msg.name} 应被识别为 29 位扩展帧")

    def test_no_table_key_keeps_extended_flag(self):
        for key in self.parser.messages:
            self.assertFalse(
                key & EXTENDED_ID_FLAG,
                f"messages 键 0x{key:08X} 仍带着扩展帧标记位，没剥干净",
            )

    def test_extended_flag_stripped_from_comments(self):
        """CM_ 里的消息 ID 同样带标记位，不剥掉注释会整条丢失"""
        status = self.parser.get_message(0x18FF01F4)
        self.assertTrue(status.comment, "BMS_STATUS_01 的 CM_ BO_ 注释丢了")
        soc = status.signals["SOC_Display"]
        self.assertTrue(soc.comment, "SOC_Display 的 CM_ SG_ 注释丢了")

    def test_extended_flag_stripped_from_value_tables(self):
        """VAL_ 里的消息 ID 也带标记位，不剥掉枚举表挂不到信号上"""
        status = self.parser.get_message(0x18FF01F4)
        perm = status.signals["ChargePermission"]
        self.assertEqual(perm.value_descriptions.get(1), "Allowed")
        self.assertEqual(perm.value_descriptions.get(0), "NotAllowed")

        mode = self.parser.get_message(0x18FF0756).signals["ChargeMode"]
        self.assertEqual(mode.value_descriptions.get(1), "Automatic")

    def test_all_signals_big_endian(self):
        """J1939 体系规定大端；这份 DBC 全部应是 @0"""
        for msg in self.parser.messages.values():
            for sig in msg.signals.values():
                self.assertEqual(
                    sig.byte_order,
                    "big_endian",
                    f"{msg.name}.{sig.name} 不是大端",
                )

    def test_rule_engine_signals_present(self):
        names = {
            sig.name for msg in self.parser.messages.values() for sig in msg.signals.values()
        }
        for required in RULE_ENGINE_SIGNALS:
            self.assertIn(required, names, f"规则引擎需要的信号 {required} 在 DBC 里缺失")

    def test_every_message_has_transmitter_and_dlc8(self):
        for msg in self.parser.messages.values():
            self.assertIn(msg.transmitter, ("BMS", "CHARGER"), msg.name)
            self.assertEqual(msg.dlc, 8, f"{msg.name} 的 DLC 应是 8")

    def test_legacy_powertrain_dbc_unaffected(self):
        """旧样例的 394240000 < 0x80000000，剥标记位必须是恒等操作"""
        parser = DBCParser(POWERTRAIN_DBC)
        msg = parser.get_message(394240000)
        self.assertIsNotNone(msg)
        self.assertEqual(msg.name, "BMS_STATUS_01")
        self.assertFalse(msg.is_extended, "不带标记位的 ID 不应被当成扩展帧")
        # 它的信号注释和枚举表在改动前就挂着，别改坏。
        # 注意旧样例只有 4 条 CM_ SG_、1 条 VAL_，**零条 CM_ BO_**，所以报文级
        # comment 本来就该是空串；这一断言同时验证新加的 CM_ BO_ 分支不会对
        # 没有报文注释的文件误报。
        self.assertEqual(msg.comment, "")
        self.assertTrue(
            msg.signals["PackVoltage"].comment, "旧样例的 CM_ SG_ 注释解析坏了"
        )
        self.assertEqual(msg.signals["SOC_Display"].value_descriptions.get(100), "Full")


class TestMotorolaBitPositions(unittest.TestCase):
    """Motorola 位序展开：start_bit 是 MSB，同字节内递减，到 bit0 跳下一字节 bit7"""

    def test_within_single_byte(self):
        self.assertEqual(CANDecoder._motorola_bit_positions(7, 8), [7, 6, 5, 4, 3, 2, 1, 0])

    def test_spans_two_bytes(self):
        # 16 位大端跨 byte0/byte1：LE 位编号是 7..0 再接 15..8，不连续
        self.assertEqual(
            CANDecoder._motorola_bit_positions(7, 16),
            [7, 6, 5, 4, 3, 2, 1, 0, 15, 14, 13, 12, 11, 10, 9, 8],
        )

    def test_unaligned_12bit(self):
        """非字节对齐：MSB 在 byte0.bit3，取完 byte0 低 4 位后整段落到 byte1

        注意跳跃只发生在**字节边界**（pos % 8 == 0）上，不是每 4 位跳一次：
        3,2,1,0 走完 byte0，跳到 byte1.bit7（LE 15），然后在 byte1 内一路
        递减 15→8 走完剩下 8 位。共 4 + 8 = 12 位。
        """
        self.assertEqual(
            CANDecoder._motorola_bit_positions(3, 12),
            [3, 2, 1, 0, 15, 14, 13, 12, 11, 10, 9, 8],
        )

    def test_16bit_from_bit11_spans_byte1_and_byte2(self):
        """start=11（byte1.bit3）的 12 位信号：byte1 低 4 位 + byte2 全 8 位"""
        self.assertEqual(
            CANDecoder._motorola_bit_positions(11, 12),
            [11, 10, 9, 8, 23, 22, 21, 20, 19, 18, 17, 16],
        )

    def test_never_returns_negative_position(self):
        """旧实现的 bug 就是算出负位移，直接 ValueError: negative shift count"""
        for start in range(0, 64):
            for length in (1, 2, 4, 8, 12, 16, 24, 32):
                positions = CANDecoder._motorola_bit_positions(start, length)
                self.assertEqual(len(positions), length)
                self.assertTrue(
                    all(p >= 0 for p in positions),
                    f"start={start} len={length} 出现负位号 {positions}",
                )


class TestBmsFrameDecoding(unittest.TestCase):
    """解码层：真实帧字节 → 物理值"""

    @classmethod
    def setUpClass(cls):
        cls.parser = DBCParser(BMS_DBC)
        cls.decoder = CANDecoder(cls.parser)

    def test_known_frames_decode_to_expected_values(self):
        for msg_name, raw_id, hex_data, expected in FRAME_FIXTURES:
            with self.subTest(message=msg_name):
                data = bytes.fromhex(hex_data.replace(" ", ""))
                frame = self.decoder.decode(raw_id, data, timestamp=1.0)
                self.assertIsNotNone(frame, f"{msg_name} 解码返回 None")
                self.assertEqual(frame.message_name, msg_name)
                for sig_name, want in expected.items():
                    got = frame.signals[sig_name].physical_value
                    self.assertAlmostEqual(
                        got,
                        want,
                        places=3,
                        msg=f"{msg_name}.{sig_name} 解出 {got}，期望 {want}",
                    )

    def test_current_signals_use_offset_encoding(self):
        """三个电流信号必须是无符号 raw + 负 offset（J1939 正规写法）

        防回归：它们一度被写成 @0-（二进制补码）再配负 offset，等于把符号编码
        两次。physical_to_raw(0.0) 给出 raw=32000（正数），而 _extract_signal
        在 raw >= 2^15 时会做符号扩展，实测 raw=32768 解出 -3238.40 而不是
        38.40、raw=65535 解出 -1600.05 而不是 1676.75 —— 放电电流一超过
        38.4 A 就被读成几千安的负值。原夹具帧 PackCurrent 落在 raw=0x7530
        =30000，刚好在下半区，把这个 bug 掩盖了。
        """
        for name, factor, offset, raw_zero in (
            ("PackCurrent", 0.05, -1600.0, 32000),
            ("MaxAllowChargeCurrent", 0.1, -800.0, 8000),
            ("ChargerOutputCurrent", 0.1, -800.0, 8000),
        ):
            sig = self.parser.get_signal(name)
            self.assertIsNotNone(sig, f"信号 {name} 在 DBC 里缺失")
            self.assertEqual(
                sig.value_type,
                "+",
                f"{name} 必须是无符号 raw(@0+)，否则符号被编码两次",
            )
            self.assertAlmostEqual(sig.factor, factor)
            self.assertAlmostEqual(sig.offset, offset)
            self.assertEqual(
                int(sig.physical_to_raw(0.0)), raw_zero, f"{name} 的零电流点 raw 不对"
            )

            # 全 raw 区间都必须能往返，尤其 >= 2^15 的上半区（当初出错的地方）
            positions = CANDecoder._motorola_bit_positions(sig.start_bit, sig.bit_length)
            for raw in (0, 30000, 32000, 32767, 32768, 40000, 65535):
                data = bytearray(8)
                for i, le_bit in enumerate(positions):
                    if (raw >> (sig.bit_length - 1 - i)) & 1:
                        data[le_bit // 8] |= 1 << (le_bit % 8)
                frame = self.decoder.decode(sig.message_id, bytes(data))
                self.assertIsNotNone(frame, f"{name} raw={raw} 解码返回 None")
                want = raw * factor + offset
                got = frame.signals[name].physical_value
                self.assertAlmostEqual(
                    got, want, places=2,
                    msg=f"{name} raw={raw} 解出 {got}，期望 {want}",
                )

    def test_unknown_id_returns_none(self):
        self.assertIsNone(self.decoder.decode(0x18FF99F4, b"\x00" * 8))

    def test_short_data_does_not_crash(self):
        """实车上截断帧很常见，解码器应给出结果而不是抛异常"""
        frame = self.decoder.decode(0x18FF01F4, b"\xC8\x49")
        self.assertIsNotNone(frame)
        # 高位字节缺失时按 0 补齐，SOC_Display 只依赖 byte0，仍应正确
        self.assertAlmostEqual(frame.signals["SOC_Display"].physical_value, 80.0, places=3)


class TestBmsPipelineIntegration(unittest.TestCase):
    """全链路：DBC 解码出的物理值能不能驱动国标规则集

    这是这次补 DBC 的真正目的——此前 pipeline_orchestrator 的异常检测分支
    覆盖率只有 64%，因为没有任何测试把「真实报文 -> 解码 -> 规则 -> 告警」
    串起来（缺的就是 _to_pipeline_signals 那一环）。

    TimeSeriesStore 用 ":memory:" 而不落盘：本机沙箱拒绝系统 temp 区的 chmod，
    tempfile.TemporaryDirectory() 会抛 PermissionError [WinError 5]，sqlite
    跟着报 unable to open database file。":memory:" 完全绕开文件系统。
    """

    @classmethod
    def setUpClass(cls):
        cls.parser = DBCParser(BMS_DBC)
        cls.decoder = CANDecoder(cls.parser)

    def _decode(self, raw_id: int, hex_data: str):
        frame = self.decoder.decode(raw_id, bytes.fromhex(hex_data.replace(" ", "")))
        self.assertIsNotNone(frame)
        # 关键：转成 on_decoded_frame() 要的 dict[str, dict] 形状
        return frame.message_name, _to_pipeline_signals(frame)

    def _drain(self, orch, store, timeout: float = 10.0) -> None:
        """等 InProcessBroker 把已发布的消息全部投递完，再 flush 落库

        InProcessBroker.publish() 只是 put_nowait 进队列，派发由 start() 起的
        后台 daemon 线程做，所以喂完帧立刻断言必然读到 0。告警还要再走一跳
        （_run_anomaly_detection -> publish_alert -> _on_alert_message ->
        store.insert_alert），因此收敛条件是「delivered 追上 published，且
        published 连续几轮不再增长」——只等一次相等会在第二跳还没发出时就退出。
        """
        deadline = time.monotonic() + timeout
        last_published = -1
        stable = 0
        while time.monotonic() < deadline:
            b = orch.broker.stats
            if b["delivered"] >= b["published"] and b["published"] == last_published:
                stable += 1
                if stable >= 3:
                    break
            else:
                stable = 0
            last_published = b["published"]
            time.sleep(0.005)
        else:
            self.fail(f"等待 broker 投递超时: {orch.broker.stats}")
        store.flush()

    def _make_orchestrator(self):
        from data_pipeline.pipeline_orchestrator import PipelineOrchestrator
        from data_pipeline.time_series_store import TimeSeriesStore

        store = TimeSeriesStore(db_path=":memory:")
        return PipelineOrchestrator(store=store, vehicle_id="test-bms"), store

    def test_healthy_frames_produce_no_alerts(self):
        orch, store = self._make_orchestrator()
        orch.start()
        orch.enable_anomaly_detection()
        try:
            # 400V / 4.2V / 3.9V / 80% / 25degC —— 全部在国标限值内
            for ts in (1.0, 2.0, 3.0):
                orch.on_decoded_frame(*self._decode(0x18FF02F4, "1F 40 75 30 10 68 0F 3C"), ts)
                orch.on_decoded_frame(*self._decode(0x18FF01F4, "C8 49 13 88 00 2D 01 40"), ts)
                orch.on_decoded_frame(*self._decode(0x18FF03F4, "41 3C 07 0C 10 00 00 00"), ts)
            self._drain(orch, store)
            self.assertEqual(store.total_alerts, 0, "健康数据不该产生任何告警")
            self.assertGreater(store.total_signals, 0, "信号应已落库")
        finally:
            orch.stop()

    def test_overvoltage_and_overtemp_frames_raise_alerts(self):
        orch, store = self._make_orchestrator()
        orch.start()
        orch.enable_anomaly_detection()
        try:
            # 稳态先喂几帧，让 RateOfChangeRule 建立参考点
            for ts in (1.0, 2.0, 3.0):
                orch.on_decoded_frame(*self._decode(0x18FF02F4, "1F 40 75 30 10 68 0F 3C"), ts)

            # 单体过压 4.35V（> 4.2 上限）+ 过温 61degC（> 55 上限）
            #   MaxCellVoltage raw 4350 -> 0x10FE, MinCellVoltage raw 4200 -> 0x1068
            orch.on_decoded_frame(
                *self._decode(0x18FF02F4, "1F 40 10 FE 10 68 00 00"), 4.0
            )
            #   BatteryTemp 61degC -> raw 101 = 0x65
            orch.on_decoded_frame(*self._decode(0x18FF03F4, "65 3C 07 0C 10 00 00 00"), 4.0)

            self._drain(orch, store)
            self.assertGreater(store.total_alerts, 0, "过压/过温必须触发告警")

            stats = orch.stats
            self.assertGreater(stats["anomaly_detection"]["evaluated"], 0)
        finally:
            orch.stop()

    def test_rate_of_change_rule_fires_on_voltage_collapse(self):
        orch, store = self._make_orchestrator()
        orch.start()
        orch.enable_anomaly_detection()
        try:
            # 400V 稳态
            for ts in (1.0, 2.0, 3.0):
                orch.on_decoded_frame(*self._decode(0x18FF02F4, "1F 40 75 30 10 68 0F 3C"), ts)
            alerts_before = store.total_alerts

            # 1 秒内塌到 100V：既越下限 240V，又触发 300V/s 的变化率（阈值 200）
            #   PackVoltage raw 2000 = 0x07D0, PackCurrent raw 32000 = 0x7D00
            orch.on_decoded_frame(*self._decode(0x18FF02F4, "07 D0 7D 00 10 68 0F 3C"), 4.0)

            self._drain(orch, store)
            self.assertGreater(
                store.total_alerts,
                alerts_before,
                "电压骤降应同时触发阈值规则与变化率规则",
            )
        finally:
            orch.stop()

    def test_anomaly_disabled_by_default(self):
        orch, store = self._make_orchestrator()
        orch.start()
        try:
            self.assertFalse(orch._anomaly_enabled)
            # 明知过压，但没开异常检测，就不该有告警
            orch.on_decoded_frame(*self._decode(0x18FF02F4, "1F 40 10 FE 10 68 00 00"), 1.0)
            self._drain(orch, store)
            # 信号照常落库——没开的只是异常检测分支，不是整条管道
            self.assertGreater(store.total_signals, 0, "关掉异常检测时信号仍应入库")
            self.assertEqual(store.total_alerts, 0, "没启用异常检测就不该有告警")
            # stats 只在 _anomaly_enabled 为真时才写 anomaly_detection 这个键，
            # 没启用时它压根不存在，所以不能去读 ["evaluated"]（会 KeyError）
            self.assertNotIn("anomaly_detection", orch.stats)
        finally:
            orch.stop()


if __name__ == "__main__":
    unittest.main(verbosity=2)
