"""ISO 15765-2 (ISO-TP) 传输层单元测试

这一层是**纯字节逻辑**：不 import python-can、不做 I/O、不 sleep，
所以整个文件都不需要任何第三方依赖，裸环境（只装了 numpy）也照样跑。
"""

import sys
import unittest
from pathlib import Path

# isotp.py 只依赖标准库，走 src-layout 的 sys.path 即可（与 test_uds_protocol.py 一致）
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from uds_protocol.isotp import (  # noqa: E402
    CAN_CLASSIC_DLC,
    CANFD_MAX_DLC,
    FLOW_STATUS_CTS,
    FLOW_STATUS_OVERFLOW,
    FLOW_STATUS_WAIT,
    MAX_12BIT_PAYLOAD,
    IsoTp,
    IsoTpConfig,
    IsoTpError,
    IsoTpFrameType,
    IsoTpProtocolError,
    describe_frame,
    reassemble_frames,
    segment_payload,
)

# 经典 CAN：PCI 1 字节，SF 载荷 7、FF 载荷 6、CF 载荷 7
SF_CAP = CAN_CLASSIC_DLC - 1
FF_CAP = CAN_CLASSIC_DLC - 2

TESTER_CFG = IsoTpConfig(tx_id=0x7E0, rx_id=0x7E8)
ECU_CFG = IsoTpConfig(tx_id=0x7E8, rx_id=0x7E0)

MAX_WIRE_FRAMES = 2000  # 兜底：真出现协议死锁时别把 CI 挂死


def run_exchange(payload: bytes, tx_cfg=TESTER_CFG, rx_cfg=ECU_CFG):
    """把一次完整的 tester→ECU 传输在内存里跑完

    Returns:
        (重组出的载荷, 线上帧序列 [(方向, 数据域), ...])
    """
    tx, rx = IsoTp(tx_cfg), IsoTp(rx_cfg)
    wire: list[tuple[str, bytes]] = []
    out: bytes | None = None

    def pump_flow_control() -> None:
        """把接收侧挂起的 FC 送回发送侧"""
        fc = rx.take_flow_control()
        if fc is not None:
            wire.append(("fc", fc))
            tx.handle_flow_control(fc)

    wire.append(("data", tx.start_send(payload)))
    out = rx.feed(wire[-1][1])
    pump_flow_control()

    guard = 0
    while not tx.send_complete:
        guard += 1
        if guard > MAX_WIRE_FRAMES:
            raise AssertionError(
                f"传输未在 {MAX_WIRE_FRAMES} 帧内结束，疑似协议死锁；wire={wire[:12]}"
            )
        for frame in tx.pending_consecutive_frames():
            wire.append(("data", frame))
            got = rx.feed(frame)
            if got is not None:
                out = got
        pump_flow_control()

    return out, wire


class TestIsoTpConfig(unittest.TestCase):
    """配置的校验与派生属性"""

    def test_default_capacity_matches_classic_can(self):
        cfg = IsoTpConfig()
        self.assertEqual(cfg.max_frame_len, CAN_CLASSIC_DLC)
        self.assertEqual(cfg.single_frame_capacity, SF_CAP)
        self.assertEqual(cfg.first_frame_capacity, FF_CAP)
        self.assertEqual(cfg.consecutive_frame_capacity, SF_CAP)

    def test_canfd_capacity(self):
        cfg = IsoTpConfig(max_frame_len=CANFD_MAX_DLC)
        # 62 而不是 63：载荷 >15 字节必须用 2 字节 PCI 转义，占掉两格
        self.assertEqual(cfg.single_frame_capacity, 62)
        self.assertEqual(cfg.first_frame_capacity, 62)

    def test_swapped_exchanges_ids_only(self):
        cfg = IsoTpConfig(tx_id=0x7E0, rx_id=0x7E8, block_size=4, st_min_raw=0x0A)
        other = cfg.swapped()
        self.assertEqual((other.tx_id, other.rx_id), (0x7E8, 0x7E0))
        self.assertEqual(other.swapped().tx_id, cfg.tx_id)  # 换两次回到原点
        # 时序/流控参数应当原样带过去，否则对端行为会不一致
        self.assertEqual(other.block_size, cfg.block_size)
        self.assertEqual(other.st_min_raw, cfg.st_min_raw)
        self.assertEqual(other.max_frame_len, cfg.max_frame_len)
        self.assertEqual(other.padding, cfg.padding)

    def test_obd2_convention_ids(self):
        """OBD-II 惯例：Tester 0x7E0 发 / ECU 0x7E8 回；功能寻址 0x7DF"""
        self.assertEqual(TESTER_CFG.tx_id, 0x7E0)
        self.assertEqual(TESTER_CFG.rx_id, 0x7E8)
        # IsoTpConfig 是 slots=True 的 dataclass，没有 __dict__；
        # 直接靠 dataclass 生成的 __eq__ 比较即可
        self.assertEqual(TESTER_CFG.swapped(), ECU_CFG)
        # swapped() 是对合的：换两次回到原样
        self.assertEqual(TESTER_CFG.swapped().swapped(), TESTER_CFG)

    def test_max_frame_len_too_small_rejected(self):
        # 至少要装下 FF 的 2 字节 PCI + 1 字节载荷，否则多帧永远发不完
        with self.assertRaises(ValueError) as ctx:
            IsoTpConfig(max_frame_len=2)
        self.assertIn("max_frame_len", str(ctx.exception))

    def test_padding_out_of_range_rejected(self):
        for bad in (-1, 256, 0x100):
            with self.assertRaises(ValueError, msg=f"padding={bad} 应当被拒绝"):
                IsoTpConfig(padding=bad)

    def test_padding_none_is_allowed(self):
        self.assertIsNone(IsoTpConfig(padding=None).padding)


class TestFrameType(unittest.TestCase):
    """PCI 高 4 位的帧型判定"""

    def test_all_four_types(self):
        cases = {
            IsoTpFrameType.SINGLE: bytes([0x02, 0x3E, 0x00]),
            IsoTpFrameType.FIRST: bytes([0x10, 0x14]) + b"\x00" * 6,
            IsoTpFrameType.CONSECUTIVE: bytes([0x21]) + b"\x00" * 7,
            IsoTpFrameType.FLOW_CONTROL: bytes([0x30, 0x00, 0x00]),
        }
        for expected, frame in cases.items():
            with self.subTest(frame=frame.hex()):
                self.assertIs(IsoTp.frame_type(frame), expected)

    def test_frame_type_values_match_spec(self):
        self.assertEqual(int(IsoTpFrameType.SINGLE), 0x0)
        self.assertEqual(int(IsoTpFrameType.FIRST), 0x1)
        self.assertEqual(int(IsoTpFrameType.CONSECUTIVE), 0x2)
        self.assertEqual(int(IsoTpFrameType.FLOW_CONTROL), 0x3)

    def test_empty_frame_rejected(self):
        with self.assertRaises(IsoTpProtocolError) as ctx:
            IsoTp.frame_type(b"")
        self.assertIn("空帧", str(ctx.exception))

    def test_reserved_frame_type_rejected(self):
        # 0x40-0xFF 的高 4 位是保留帧型
        with self.assertRaises(IsoTpProtocolError) as ctx:
            IsoTp.frame_type(bytes([0x70, 0x00]))
        msg = str(ctx.exception)
        self.assertIn("0x7", msg)
        self.assertIn("0x70", msg)


class TestStMinConversion(unittest.TestCase):
    """STmin 原始字节 → 秒（ISO 15765-2 表 24）"""

    def test_millisecond_range(self):
        self.assertEqual(IsoTp.st_min_to_seconds(0x00), 0.0)
        self.assertEqual(IsoTp.st_min_to_seconds(0x0A), 0.01)
        self.assertEqual(IsoTp.st_min_to_seconds(0x7F), 0.127)

    def test_microsecond_range(self):
        # 0xF1-0xF9 表示 100-900µs
        self.assertAlmostEqual(IsoTp.st_min_to_seconds(0xF1), 0.0001)
        self.assertAlmostEqual(IsoTp.st_min_to_seconds(0xF5), 0.0005)
        self.assertAlmostEqual(IsoTp.st_min_to_seconds(0xF9), 0.0009)

    def test_reserved_values_fall_back_to_slowest(self):
        # 保留值按标准应忽略；这里保守当成最大 127ms，宁可慢不要刷屏
        for raw in (0x80, 0xF0, 0xFA, 0xFF):
            with self.subTest(raw=hex(raw)):
                self.assertEqual(IsoTp.st_min_to_seconds(raw), 0.127)

    def test_property_reflects_last_flow_control(self):
        tp = IsoTp(TESTER_CFG)
        self.assertEqual(tp.st_min_seconds, 0.0)  # 还没收到任何 FC
        tp.start_send(b"\x00" * 30)
        tp.handle_flow_control(bytes([0x30, 0x00, 0x0A]))
        self.assertAlmostEqual(tp.st_min_seconds, 0.01)


class TestSingleFrame(unittest.TestCase):
    """SF：载荷 ≤7 字节，一帧发完"""

    def test_encode_and_decode(self):
        payload = bytes([0x3E, 0x00])  # TesterPresent 正响应就是这两字节
        frame = IsoTp(TESTER_CFG).start_send(payload)
        self.assertEqual(frame, bytes([0x02, 0x3E, 0x00]) + b"\x00" * 5)
        self.assertEqual(IsoTp(ECU_CFG).feed(frame), payload)

    def test_max_single_frame_payload(self):
        payload = bytes(range(1, SF_CAP + 1))  # 7 字节，正好塞满
        frame = IsoTp(TESTER_CFG).start_send(payload)
        self.assertEqual(len(frame), CAN_CLASSIC_DLC)
        self.assertEqual(frame[0], SF_CAP)
        self.assertEqual(IsoTp(ECU_CFG).feed(frame), payload)

    def test_one_byte_over_single_frame_becomes_multiframe(self):
        frame = IsoTp(TESTER_CFG).start_send(bytes(SF_CAP + 1))
        self.assertEqual(frame[0] >> 4, 0x1)  # 变成 FF 了

    def test_empty_payload_rejected(self):
        with self.assertRaises(IsoTpProtocolError) as ctx:
            IsoTp(TESTER_CFG).start_send(b"")
        self.assertIn("不能为空", str(ctx.exception))

    def test_single_frame_is_immediately_complete(self):
        tp = IsoTp(TESTER_CFG)
        tp.start_send(b"\x3E\x00")
        self.assertTrue(tp.send_complete)
        self.assertFalse(tp.awaiting_flow_control)
        self.assertEqual(tp.pending_consecutive_frames(), [])

    def test_zero_length_single_frame_rejected(self):
        # 首字节 0x00 是 CAN-FD 的转义形态，长度看第二字节；
        # 第二字节也是 0 就意味着空报文，UDS 报文不会为空，当对端出错
        with self.assertRaises(IsoTpProtocolError) as ctx:
            IsoTp(ECU_CFG).feed(bytes([0x00]) + b"\x00" * 7)
        self.assertIn("长度为 0", str(ctx.exception))

    def test_escape_pci_without_length_byte_rejected(self):
        # 只发了一个 0x00 字节，转义形态缺第二字节
        with self.assertRaises(IsoTpProtocolError) as ctx:
            IsoTp(ECU_CFG).feed(bytes([0x00]))
        self.assertIn("第二字节", str(ctx.exception))

    def test_declared_length_over_capacity_rejected(self):
        with self.assertRaises(IsoTpProtocolError) as ctx:
            IsoTp(ECU_CFG).feed(bytes([SF_CAP + 1]) + b"\x00" * 7)
        self.assertIn("超过本链路上限", str(ctx.exception))

    def test_truncated_single_frame_rejected(self):
        # 声明 5 字节载荷，实际只给了 3 字节
        with self.assertRaises(IsoTpProtocolError) as ctx:
            IsoTp(ECU_CFG).feed(bytes([0x05, 0xAA, 0xBB, 0xCC]))
        self.assertIn("装不下", str(ctx.exception))


class TestFirstFrame(unittest.TestCase):
    """FF：12 位长度字段的编解码"""

    def test_length_field_split_across_two_bytes(self):
        total = 0x123
        frame = IsoTp(TESTER_CFG).start_send(bytes(total))
        self.assertEqual(frame[0], 0x10 | ((total >> 8) & 0x0F))
        self.assertEqual(frame[1], total & 0xFF)
        self.assertEqual(frame[:2], bytes([0x11, 0x23]))

    def test_first_frame_carries_six_bytes_classic(self):
        payload = bytes(range(20))
        frame = IsoTp(TESTER_CFG).start_send(payload)
        self.assertEqual(len(frame), CAN_CLASSIC_DLC)
        self.assertEqual(frame[2:], payload[:FF_CAP])

    def test_receiver_arms_flow_control_on_first_frame(self):
        rx = IsoTp(ECU_CFG)
        self.assertIsNone(rx.feed(IsoTp(TESTER_CFG).start_send(bytes(20))))
        self.assertTrue(rx.receive_in_progress)
        fc = rx.take_flow_control()
        self.assertIsNotNone(fc)
        self.assertEqual(fc[0] & 0x0F, FLOW_STATUS_CTS)
        self.assertEqual(fc[1], ECU_CFG.block_size)
        self.assertEqual(fc[2], ECU_CFG.st_min_raw)
        self.assertIsNone(rx.take_flow_control())  # 只发一次，取过就没了

    def test_first_frame_claiming_single_frame_size_rejected(self):
        # 长度 ≤7 本该用 SF；用 FF 发说明对端状态机不对
        bad = bytes([0x10, SF_CAP]) + b"\x00" * 6
        with self.assertRaises(IsoTpProtocolError) as ctx:
            IsoTp(ECU_CFG).feed(bad)
        self.assertIn("本该用单帧", str(ctx.exception))

    def test_truncated_first_frame_rejected(self):
        with self.assertRaises(IsoTpProtocolError):
            IsoTp(ECU_CFG).feed(bytes([0x10]))
        # 只带 3 字节载荷的 FF（经典 CAN 应带 6 字节）
        with self.assertRaises(IsoTpProtocolError) as ctx:
            IsoTp(ECU_CFG).feed(bytes([0x10, 0x20, 0x01, 0x02, 0x03]))
        self.assertIn("少于本链路应有", str(ctx.exception))

    def test_payload_over_12bit_limit_rejected(self):
        with self.assertRaises(IsoTpProtocolError) as ctx:
            IsoTp(TESTER_CFG).start_send(bytes(MAX_12BIT_PAYLOAD + 1))
        msg = str(ctx.exception)
        self.assertIn(str(MAX_12BIT_PAYLOAD), msg)
        self.assertIn("32 位转义长度", msg)

    def test_max_12bit_payload_is_accepted(self):
        """4095 字节是 12 位长度字段的边界值，必须能过"""
        frames = segment_payload(bytes(MAX_12BIT_PAYLOAD))
        self.assertEqual(frames[0][:2], bytes([0x1F, 0xFF]))
        self.assertEqual(reassemble_frames(frames), bytes(MAX_12BIT_PAYLOAD))


class TestMultiFrameRoundTrip(unittest.TestCase):
    """分段 → 重组的往返一致性"""

    def test_all_sizes_around_boundaries(self):
        # 覆盖 SF 上界、FF 下界，以及各种 CF 余数
        sizes = [1, 2, 6, 7, 8, 9, 13, 14, 20, 21, 27, 50, 64, 100, 255, 300, 1000]
        for size in sizes:
            payload = bytes((i * 7 + 3) & 0xFF for i in range(size))
            with self.subTest(size=size):
                out, wire = run_exchange(payload)
                self.assertEqual(out, payload)
                # SF 只有 1 帧；多帧 = 1 FF + N CF，且接收方回过 FC
                data_frames = [f for kind, f in wire if kind == "data"]
                if size <= SF_CAP:
                    self.assertEqual(len(data_frames), 1)
                    self.assertEqual(wire[0][0], "data")
                else:
                    self.assertEqual(data_frames[0][0] >> 4, 0x1)
                    self.assertGreater(len(data_frames), 1)
                    self.assertIn("fc", [kind for kind, _ in wire])

    def test_every_frame_is_full_length_when_padding_on(self):
        out, wire = run_exchange(bytes(100))
        self.assertEqual(out, bytes(100))
        for kind, frame in wire:
            self.assertEqual(len(frame), CAN_CLASSIC_DLC, f"{kind} 帧未补齐")

    def test_consecutive_payload_bytes_are_contiguous(self):
        """把所有 CF 的载荷拼起来必须等于原载荷去掉 FF 那 6 字节

        100 字节 = FF(6) + 14 个 CF；94 字节摊到 14×7=98 格，
        末尾 4 格是 0x00 填充。载荷本身不含 0x00，所以 rstrip 能精确还原。
        """
        payload = bytes(range(100))
        _, wire = run_exchange(payload)
        cfs = [f for kind, f in wire if kind == "data" and f[0] >> 4 == 0x2]
        self.assertEqual(len(cfs), 14)
        joined = b"".join(f[1:] for f in cfs)
        self.assertEqual(len(joined), 14 * SF_CAP)
        self.assertEqual(joined.rstrip(b"\x00"), payload[FF_CAP:])
        # CF 序号必须连续 1..15 再回绕到 0
        sns = [f[0] & 0x0F for f in cfs]
        self.assertEqual(sns, [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14])

    def test_stats_count_frames(self):
        tx = IsoTp(TESTER_CFG)
        tx.start_send(bytes(20))  # 1 FF + ceil(14/7) = 2 CF
        tx.handle_flow_control(bytes([0x30, 0x00, 0x00]))
        tx.pending_consecutive_frames()
        stats = tx.stats
        self.assertEqual(stats["ff_sent"], 1)
        self.assertEqual(stats["cf_sent"], 2)
        self.assertEqual(stats["sf_sent"], 0)
        self.assertEqual(stats["fc_received"], 1)

    def test_segment_reassemble_helpers(self):
        for size in (1, 7, 8, 19, 100, 4095):
            payload = bytes((i * 13) & 0xFF for i in range(size))
            with self.subTest(size=size):
                self.assertEqual(reassemble_frames(segment_payload(payload)), payload)

    def test_reassemble_incomplete_sequence_raises(self):
        frames = segment_payload(bytes(40))
        with self.assertRaises(IsoTpProtocolError) as ctx:
            reassemble_frames(frames[:2])  # 掐掉尾巴
        self.assertIn("不完整", str(ctx.exception))


class TestSequenceNumberWrap(unittest.TestCase):
    """CF 序号是 4 位，15 之后必须回绕到 0"""

    def test_sequence_wraps_after_fifteen(self):
        # FF 带 6 字节，之后每 CF 带 7 字节；18 个 CF 能覆盖 1,2..15,0,1,2
        payload = bytes(FF_CAP + 18 * SF_CAP)
        _, wire = run_exchange(payload)
        sns = [f[0] & 0x0F for kind, f in wire if kind == "data" and f[0] >> 4 == 0x2]
        self.assertEqual(len(sns), 18)
        self.assertEqual(sns, [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 0, 1, 2])

    def test_wrong_sequence_number_rejected(self):
        rx = IsoTp(ECU_CFG)
        rx.feed(IsoTp(TESTER_CFG).start_send(bytes(40)))
        rx.take_flow_control()
        with self.assertRaises(IsoTpProtocolError) as ctx:
            rx.feed(bytes([0x23]) + b"\x00" * 7)  # 该给 SN=1，却给了 3
        msg = str(ctx.exception)
        self.assertIn("序号错乱", msg)
        self.assertIn("期望 1", msg)
        self.assertIn("收到 3", msg)

    def test_bad_sequence_resets_receiver_state(self):
        rx = IsoTp(ECU_CFG)
        rx.feed(IsoTp(TESTER_CFG).start_send(bytes(40)))
        rx.take_flow_control()
        with self.assertRaises(IsoTpProtocolError):
            rx.feed(bytes([0x29]) + b"\x00" * 7)
        self.assertFalse(rx.receive_in_progress)  # 半截报文必须丢掉，别污染下一轮
        # 丢掉之后，迟到的 CF 应当被安静忽略而不是抛错
        self.assertIsNone(rx.feed(bytes([0x21]) + b"\x00" * 7))


class TestFlowControl(unittest.TestCase):
    """FC 的三种状态与 BS 分块"""

    def setUp(self):
        self.payload = bytes(30)  # 1 FF + ceil(24/7)=4 CF

    def _started_tx(self):
        tp = IsoTp(TESTER_CFG)
        tp.start_send(self.payload)
        return tp

    def test_cts_with_bs_zero_releases_everything(self):
        tx = self._started_tx()
        self.assertTrue(tx.handle_flow_control(bytes([0x30, 0x00, 0x00])))
        frames = tx.pending_consecutive_frames()
        self.assertEqual(len(frames), 4)
        self.assertTrue(tx.send_complete)

    def test_block_size_limits_burst(self):
        tx = self._started_tx()
        tx.handle_flow_control(bytes([0x30, 0x02, 0x00]))  # BS=2
        first_burst = tx.pending_consecutive_frames()
        self.assertEqual(len(first_burst), 2)
        self.assertFalse(tx.send_complete)
        self.assertTrue(tx.awaiting_flow_control)
        self.assertEqual(tx.pending_consecutive_frames(), [])  # 窗口用尽，不能偷发

        tx.handle_flow_control(bytes([0x30, 0x02, 0x00]))
        second_burst = tx.pending_consecutive_frames()
        self.assertEqual(len(second_burst), 2)
        self.assertTrue(tx.send_complete)

    def test_block_size_larger_than_remaining_is_clamped(self):
        tx = self._started_tx()
        tx.handle_flow_control(bytes([0x30, 0xFF, 0x00]))  # BS=255 > 剩余 4 帧
        self.assertEqual(len(tx.pending_consecutive_frames()), 4)
        self.assertTrue(tx.send_complete)

    def test_wait_keeps_sender_pending(self):
        tx = self._started_tx()
        self.assertFalse(tx.handle_flow_control(bytes([0x31, 0x00, 0x00])))
        self.assertTrue(tx.awaiting_flow_control)
        self.assertFalse(tx.send_complete)
        self.assertEqual(tx.pending_consecutive_frames(), [])
        self.assertEqual(tx.stats["fc_wait"], 1)
        # WAIT 之后必须还能靠一个 CTS 恢复
        self.assertTrue(tx.handle_flow_control(bytes([0x30, 0x00, 0x00])))
        self.assertEqual(len(tx.pending_consecutive_frames()), 4)

    def test_overflow_aborts_and_raises(self):
        tx = self._started_tx()
        with self.assertRaises(IsoTpProtocolError) as ctx:
            tx.handle_flow_control(bytes([0x32, 0x00, 0x00]))
        self.assertIn("Overflow", str(ctx.exception))
        self.assertFalse(tx.awaiting_flow_control)
        self.assertEqual(tx.pending_consecutive_frames(), [])
        self.assertEqual(tx.stats["aborted"], 1)

    def test_reserved_flow_status_rejected(self):
        tx = self._started_tx()
        for status in (0x03, 0x0F):
            with self.subTest(status=hex(status)):
                with self.assertRaises(IsoTpProtocolError) as ctx:
                    tx.handle_flow_control(bytes([0x30 | status, 0x00, 0x00]))
                self.assertIn("保留值", str(ctx.exception))

    def test_short_flow_control_rejected(self):
        tx = self._started_tx()
        with self.assertRaises(IsoTpProtocolError) as ctx:
            tx.handle_flow_control(bytes([0x30, 0x00]))  # 缺 STmin
        self.assertIn("太短", str(ctx.exception))

    def test_non_flow_control_frame_rejected_here(self):
        tx = self._started_tx()
        with self.assertRaises(IsoTpProtocolError) as ctx:
            tx.handle_flow_control(bytes([0x21]) + b"\x00" * 7)
        self.assertIn("期望流控帧", str(ctx.exception))

    def test_receiver_with_block_size_re_arms_flow_control(self):
        """接收方 BS>0 时，每收满一块要再回一个 CTS

        用完整的 run_exchange 跑一遍，才能验证 FC 真的被回灌给发送方、
        发送方也确实按窗口停下来等了 —— 手工喂帧容易漏掉 FF 那一步。
        41 字节载荷 = FF(6) + 5 个 CF(7)，接收方 block_size=2：
          FF 触发 FC#1 → CF1,CF2 触发 FC#2 → CF3,CF4 触发 FC#3 → CF5 收满直接返回
        """
        rx_cfg = IsoTpConfig(tx_id=0x7E8, rx_id=0x7E0, block_size=2)
        payload = bytes(FF_CAP + 5 * SF_CAP)  # 41 字节，正好 5 个 CF
        out, wire = run_exchange(payload, TESTER_CFG, rx_cfg)

        self.assertEqual(out, payload)
        fcs = [f for kind, f in wire if kind == "fc"]
        data = [f for kind, f in wire if kind == "data"]
        self.assertEqual(len(fcs), 3, f"应收到 3 个流控帧，实际 {len(fcs)}")
        self.assertEqual(len(data), 6, "1 个 FF + 5 个 CF")
        # 每个 FC 都必须是 CTS 且带着接收方声明的 block_size=2
        for fc in fcs:
            self.assertEqual(fc[0] & 0xF0, 0x30)
            self.assertEqual(fc[1], 2)


class TestReceiveRobustness(unittest.TestCase):
    """乱序/迟到帧的容错"""

    def test_consecutive_frame_without_first_frame_ignored(self):
        rx = IsoTp(ECU_CFG)
        # 上一轮超时后的迟到 CF：忽略比报错更稳，否则会打断新一轮
        self.assertIsNone(rx.feed(bytes([0x21]) + b"\x11" * 7))
        self.assertFalse(rx.receive_in_progress)
        self.assertEqual(rx.stats["aborted"], 1)

    def test_flow_control_fed_to_receiver_raises_with_hint(self):
        rx = IsoTp(ECU_CFG)
        with self.assertRaises(IsoTpProtocolError) as ctx:
            rx.feed(bytes([0x30, 0x00, 0x00]))
        self.assertIn("handle_flow_control", str(ctx.exception))

    def test_single_frame_interrupts_half_received_multiframe(self):
        rx = IsoTp(ECU_CFG)
        rx.feed(IsoTp(TESTER_CFG).start_send(bytes(40)))
        self.assertTrue(rx.receive_in_progress)
        # 半截多帧里插进来一个 SF：丢掉半截，按 SF 走
        sf = bytes([0x02, 0x7F, 0x11])
        self.assertEqual(rx.feed(sf), bytes([0x7F, 0x11]))
        self.assertFalse(rx.receive_in_progress)
        self.assertEqual(rx.stats["aborted"], 1)

    def test_abort_receive_clears_state(self):
        rx = IsoTp(ECU_CFG)
        rx.feed(IsoTp(TESTER_CFG).start_send(bytes(40)))
        rx.abort_receive()
        self.assertFalse(rx.receive_in_progress)
        self.assertIsNone(rx.take_flow_control())
        self.assertEqual(rx.stats["aborted"], 1)

    def test_abort_receive_when_idle_is_noop(self):
        rx = IsoTp(ECU_CFG)
        rx.abort_receive()
        self.assertEqual(rx.stats["aborted"], 0)

    def test_reset_allows_reuse_after_partial_transfer(self):
        rx = IsoTp(ECU_CFG)
        rx.feed(IsoTp(TESTER_CFG).start_send(bytes(40)))
        rx.reset()
        self.assertFalse(rx.receive_in_progress)
        self.assertIsNone(rx.take_flow_control())
        # reset 之后必须能干净地跑一轮新的
        payload = bytes(25)
        out, _ = run_exchange(payload)
        self.assertEqual(out, payload)


class TestPadding(unittest.TestCase):
    """补齐策略"""

    def test_default_pads_with_zero_to_eight(self):
        frame = IsoTp(TESTER_CFG).start_send(b"\x3E\x00")
        self.assertEqual(len(frame), 8)
        self.assertEqual(frame[3:], b"\x00" * 5)

    def test_custom_padding_byte(self):
        cfg = IsoTpConfig(tx_id=0x7E0, rx_id=0x7E8, padding=0xAA)
        frame = IsoTp(cfg).start_send(b"\x3E\x00")
        self.assertEqual(frame, bytes([0x02, 0x3E, 0x00]) + b"\xAA" * 5)
        # 补齐字节不影响重组结果
        self.assertEqual(IsoTp(cfg.swapped()).feed(frame), b"\x3E\x00")

    def test_padding_none_keeps_frame_short(self):
        """有些 ECU 要求 DLC 严格等于载荷长度，这时不能补"""
        cfg = IsoTpConfig(tx_id=0x7E0, rx_id=0x7E8, padding=None)
        frame = IsoTp(cfg).start_send(b"\x3E\x00")
        self.assertEqual(frame, bytes([0x02, 0x3E, 0x00]))
        self.assertEqual(len(frame), 3)
        self.assertEqual(IsoTp(cfg.swapped()).feed(frame), b"\x3E\x00")

    def test_flow_control_is_padded_too(self):
        rx = IsoTp(ECU_CFG)
        rx.feed(IsoTp(TESTER_CFG).start_send(bytes(20)))
        self.assertEqual(len(rx.take_flow_control()), CAN_CLASSIC_DLC)


class TestCanFd(unittest.TestCase):
    """CAN-FD：64 字节帧"""

    def test_single_frame_capacity_is_62(self):
        """CAN-FD 单帧容量是 62 不是 63：载荷 >15 必须用 2 字节 PCI 转义"""
        cfg = IsoTpConfig(max_frame_len=CANFD_MAX_DLC)
        self.assertEqual(cfg.single_frame_capacity, 62)
        # 经典 CAN 仍是 7（2 字节 PCI 只能装 6，不如 1 字节 PCI 划算）
        self.assertEqual(IsoTpConfig().single_frame_capacity, SF_CAP)

    def test_short_payload_uses_one_byte_pci(self):
        """载荷 ≤15 用常规 1 字节 PCI，即使链路是 CAN-FD"""
        cfg = IsoTpConfig(max_frame_len=CANFD_MAX_DLC)
        payload = bytes(range(15))
        frame = IsoTp(cfg).start_send(payload)
        self.assertEqual(frame[0], 15)
        self.assertEqual(frame[:16], bytes([15]) + payload)
        self.assertEqual(IsoTp(cfg.swapped()).feed(frame), payload)

    def test_payload_over_15_uses_escaped_pci(self):
        """载荷 >15 必须转义：首字节 0x00，第二字节才是真实长度

        这是曾经的实现 bug——直接用 bytes([total]) 编码 63 字节载荷，
        结果 0x3F >> 4 == 0x3 被对端当成流控帧。
        """
        cfg = IsoTpConfig(max_frame_len=CANFD_MAX_DLC)
        payload = bytes(range(16))
        frame = IsoTp(cfg).start_send(payload)
        self.assertEqual(frame[0], 0x00, "转义形态首字节必须是 0x00")
        self.assertEqual(frame[1], 16)
        self.assertEqual(frame[0] >> 4, 0x0, "帧型必须仍是单帧")
        self.assertEqual(IsoTp(cfg.swapped()).feed(frame), payload)

    def test_single_frame_holds_up_to_62_bytes(self):
        cfg = IsoTpConfig(max_frame_len=CANFD_MAX_DLC)
        payload = bytes(range(62))
        frame = IsoTp(cfg).start_send(payload)
        self.assertEqual(frame[0], 0x00)
        self.assertEqual(frame[1], 62)
        self.assertEqual(len(frame), CANFD_MAX_DLC)  # 2 字节 PCI + 62 = 64，正好占满
        self.assertEqual(IsoTp(cfg.swapped()).feed(frame), payload)

    def test_63_bytes_needs_multiframe(self):
        """63 > 62，单帧装不下，必须走 FF+CF"""
        cfg = IsoTpConfig(max_frame_len=CANFD_MAX_DLC)
        out, wire = run_exchange(bytes(63), cfg, cfg.swapped())
        self.assertEqual(out, bytes(63))
        data = [f for kind, f in wire if kind == "data"]
        self.assertEqual(len(data), 2)  # FF(62) + CF(1)
        self.assertEqual(data[0][0] >> 4, 0x1)
        self.assertEqual(data[1][0] >> 4, 0x2)

    def test_escaped_pci_with_small_length_rejected(self):
        """转义形态只允许 >15 的长度，否则要求对端用 1 字节 PCI"""
        cfg = IsoTpConfig(max_frame_len=CANFD_MAX_DLC)
        with self.assertRaises(IsoTpProtocolError) as ctx:
            IsoTp(cfg).feed(bytes([0x00, 0x05]) + bytes(5) + bytes(56))
        self.assertIn("1 字节 PCI", str(ctx.exception))

    def test_64_bytes_needs_multiframe(self):
        cfg = IsoTpConfig(max_frame_len=CANFD_MAX_DLC)
        payload = bytes(64)
        out, wire = run_exchange(payload, cfg, cfg.swapped())
        self.assertEqual(out, payload)
        data = [f for kind, f in wire if kind == "data"]
        self.assertEqual(len(data), 2)  # FF(62) + CF(2)
        self.assertEqual(data[0][0] >> 4, 0x1)
        self.assertEqual(data[1][0] >> 4, 0x2)

    def test_large_payload_fewer_frames_than_classic(self):
        payload = bytes(200)
        _, classic_wire = run_exchange(payload)
        _, fd_wire = run_exchange(
            payload, IsoTpConfig(max_frame_len=64), IsoTpConfig(max_frame_len=64).swapped()
        )
        classic_count = len([1 for k, _ in classic_wire if k == "data"])
        fd_count = len([1 for k, _ in fd_wire if k == "data"])
        self.assertLess(fd_count, classic_count)
        self.assertEqual(fd_count, 4)  # FF(62) + 3×CF(63) = 251 ≥ 200


class TestDescribeFrame(unittest.TestCase):
    """describe_frame 给 demo 打印用的可读拆解"""

    def test_single_frame_fields(self):
        info = describe_frame(bytes([0x02, 0x3E, 0x00]) + b"\x00" * 5)
        self.assertEqual(info["type"], "SINGLE")
        self.assertEqual(info["payload_len"], 2)
        self.assertEqual(info["payload"], "3E 00")
        self.assertEqual(info["raw"], "02 3E 00 00 00 00 00 00")
        self.assertEqual(info["len"], 8)

    def test_first_frame_fields(self):
        info = describe_frame(bytes([0x10, 0x14]) + b"\x00" * 6)
        self.assertEqual(info["type"], "FIRST")
        self.assertEqual(info["total_len"], 20)

    def test_consecutive_frame_fields(self):
        info = describe_frame(bytes([0x2A]) + b"\x00" * 7)
        self.assertEqual(info["type"], "CONSECUTIVE")
        self.assertEqual(info["sequence_number"], 0x0A)

    def test_flow_control_fields(self):
        info = describe_frame(bytes([0x30, 0x04, 0x0A]) + b"\x00" * 5)
        self.assertEqual(info["type"], "FLOW_CONTROL")
        self.assertEqual(info["flow_status"], "CTS")
        self.assertEqual(info["block_size"], 4)
        self.assertEqual(info["st_min"], 0x0A)
        self.assertAlmostEqual(info["st_min_seconds"], 0.01)

    def test_flow_control_status_names(self):
        self.assertEqual(describe_frame(bytes([0x31, 0, 0]))["flow_status"], "WAIT")
        self.assertEqual(describe_frame(bytes([0x32, 0, 0]))["flow_status"], "OVERFLOW")
        self.assertEqual(
            describe_frame(bytes([0x35, 0, 0]))["flow_status"], "RESERVED_0x5"
        )


class TestRepr(unittest.TestCase):
    def test_repr_shows_ids_and_state(self):
        tp = IsoTp(TESTER_CFG)
        self.assertEqual(repr(tp), "IsoTp(tx=0x7E0, rx=0x7E8, dlc=8, state=idle)")
        tp.start_send(bytes(30))
        self.assertIn("state=awaiting-fc", repr(tp))
        tp.handle_flow_control(bytes([0x30, 0x00, 0x00]))
        self.assertIn("state=sending", repr(tp))
        tp.pending_consecutive_frames()
        self.assertIn("state=idle", repr(tp))

    def test_repr_receiving(self):
        rx = IsoTp(ECU_CFG)
        rx.feed(IsoTp(TESTER_CFG).start_send(bytes(30)))
        self.assertIn("state=receiving", repr(rx))


class TestUdsShapedPayloads(unittest.TestCase):
    """用真实 UDS 报文形状过一遍，确保和 P5 的服务层能对上"""

    def test_tester_present_request_and_response(self):
        req = bytes([0x3E, 0x00])
        resp = bytes([0x7E, 0x00])
        self.assertEqual(run_exchange(req)[0], req)
        self.assertEqual(run_exchange(resp)[0], resp)

    def test_negative_response_is_single_frame(self):
        resp = bytes([0x7F, 0x22, 0x31])  # requestOutOfRange
        frame = IsoTp(TESTER_CFG).start_send(resp)
        self.assertEqual(frame[0] >> 4, 0x0)
        self.assertEqual(run_exchange(resp)[0], resp)

    def test_read_dtc_response_exceeds_single_frame(self):
        """0x59 0x02 + 掩码 + 3 字节/DTC，DTC 一多必然多帧"""
        for dtc_count in (1, 2, 3, 5, 10, 30):
            body = bytes([0x59, 0x02, 0xFF]) + b"".join(
                bytes([0xC1, 0x00, 0x00 + i]) for i in range(dtc_count)
            )
            with self.subTest(dtc_count=dtc_count, total=len(body)):
                out, wire = run_exchange(body)
                self.assertEqual(out, body)
                kinds = {f[0] >> 4 for kind, f in wire if kind == "data"}
                if len(body) <= SF_CAP:
                    self.assertEqual(kinds, {0x0})
                else:
                    self.assertIn(0x1, kinds)
                    self.assertIn(0x2, kinds)

    def test_read_data_by_identifier_vin(self):
        """0x62 + DID(2) + 17 字节 VIN = 20 字节，教科书级的多帧例子"""
        body = bytes([0x62, 0xF1, 0x90]) + b"LSVAA1234H2123456"[:17]
        self.assertEqual(len(body), 20)
        out, wire = run_exchange(body)
        self.assertEqual(out, body)
        data = [f for kind, f in wire if kind == "data"]
        self.assertEqual(len(data), 3)  # FF(6) + CF(7) + CF(7)
        self.assertEqual([f[0] & 0x0F for f in data[1:]], [1, 2])


class TestErrorHierarchy(unittest.TestCase):
    def test_protocol_error_is_isotp_error(self):
        self.assertTrue(issubclass(IsoTpProtocolError, IsoTpError))
        self.assertTrue(issubclass(IsoTpError, Exception))

    def test_constants_match_spec(self):
        self.assertEqual(FLOW_STATUS_CTS, 0x00)
        self.assertEqual(FLOW_STATUS_WAIT, 0x01)
        self.assertEqual(FLOW_STATUS_OVERFLOW, 0x02)
        self.assertEqual(MAX_12BIT_PAYLOAD, 0x0FFF)
        self.assertEqual(CAN_CLASSIC_DLC, 8)
        self.assertEqual(CANFD_MAX_DLC, 64)


if __name__ == "__main__":
    unittest.main()
