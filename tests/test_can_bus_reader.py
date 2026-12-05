"""CANBusReader（P6 实车对接）单元测试

设计要点：全部用例都跑在 python-can 的 virtual 总线上，**不需要任何硬件**，
因此在开发机和 CI 上都能执行；真实适配器（slcan/socketcan/pcan）的差异被
CANBusReader 收敛到 open() 的错误处理里，另有专门用例覆盖其报错路径。

覆盖:
- 未安装 python-can 时的友好 ImportError
- virtual 总线的发送/接收回环、扩展帧、can_filters 过滤
- can.Message.data 是 bytearray，转成 CANFrame 必须复制成 bytes
- stop() 能让 stream() 及时退出（不会卡死在驱动 recv 里）
- 接口名非法、设备不存在、未打开就 send 的错误路径
- open/close 幂等、with 语句、stats、repr
"""

import sys
import time
import unittest
from importlib.util import find_spec
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.can_capture.base import CANFrame
from src.can_capture.can_bus_reader import CANBusReader

HAS_PYTHON_CAN = find_spec("can") is not None


class TestCANBusReaderWithoutLibrary(unittest.TestCase):
    """python-can 未安装时的降级行为（不依赖库是否真的存在）"""

    def test_missing_python_can_gives_install_hint(self):
        """缺库时 open() 必须抛 ImportError 且带上安装命令，而不是裸 ModuleNotFoundError"""
        # sys.modules["can"] = None 会让 import can 抛 ImportError，
        # 这是模拟「没装 python-can」最干净的办法，不需要真的卸载它
        with mock.patch.dict(sys.modules, {"can": None}):
            reader = CANBusReader(interface="virtual", channel="unused")
            with self.assertRaises(ImportError) as ctx:
                reader.open()
        self.assertIn("pip install python-can", str(ctx.exception))

    def test_construction_does_not_import_python_can(self):
        """构造函数绝不能碰 python-can，否则没装硬件库的人连 VirtualECU 都用不了"""
        with mock.patch.dict(sys.modules, {"can": None}):
            reader = CANBusReader(interface="slcan", channel="COM3")
        self.assertFalse(reader.is_open)
        self.assertEqual(reader.interface, "slcan")
        self.assertEqual(reader.bitrate, 500000)

    def test_send_before_open_raises(self):
        """未打开就发送要给出可读原因，不能抛 AttributeError: 'NoneType'"""
        reader = CANBusReader(interface="virtual", channel="unused")
        with self.assertRaises(RuntimeError) as ctx:
            reader.send(0x123, b"\x01")
        self.assertIn("open()", str(ctx.exception))

    def test_close_before_open_is_safe(self):
        """从未 open 就 close 不应抛异常"""
        reader = CANBusReader(interface="virtual", channel="unused")
        reader.close()
        self.assertFalse(reader.is_open)


@unittest.skipUnless(HAS_PYTHON_CAN, "python-can not installed")
class TestCANBusReaderVirtual(unittest.TestCase):
    """在 python-can 的 virtual 总线上验证收发全链路（无需硬件）"""

    # 每个用例用独立 channel，避免 virtual 总线上的用例之间互相串帧
    _seq = 0

    def setUp(self):
        TestCANBusReaderVirtual._seq += 1
        self.channel = f"vhm_test_{TestCANBusReaderVirtual._seq}"
        self.reader = CANBusReader(
            interface="virtual",
            channel=self.channel,
            receive_own_messages=True,  # virtual 总线自发自收必须开
            recv_timeout=0.1,
        )
        self.reader.open()

    def tearDown(self):
        self.reader.close()

    def test_open_sets_is_open(self):
        self.assertTrue(self.reader.is_open)
        self.assertEqual(self.reader.stats["interface"], "virtual")

    def test_open_is_idempotent(self):
        """重复 open() 不应重建设备句柄（with 语句里很容易发生）"""
        bus_before = self.reader._bus
        self.reader.open()
        self.assertIs(self.reader._bus, bus_before)

    def test_send_and_receive_loopback(self):
        self.reader.send(0x123, b"\x01\x02\x03")
        frame = next(self.reader.stream())

        self.assertIsInstance(frame, CANFrame)
        self.assertEqual(frame.frame_id, 0x123)
        self.assertEqual(frame.data, b"\x01\x02\x03")
        self.assertEqual(frame.dlc, 3)
        self.assertFalse(frame.is_extended)
        self.assertEqual(frame.channel, self.channel)
        self.assertGreater(frame.timestamp, 0)

    def test_frame_data_is_immutable_bytes(self):
        """can.Message.data 是 bytearray，必须复制成 bytes

        否则驱动复用缓冲区时，先收到的帧会被后到的帧悄悄改写。
        """
        self.reader.send(0x123, b"\xAA\xBB")
        frame = next(self.reader.stream())
        self.assertIs(type(frame.data), bytes)

    def test_extended_frame_roundtrip(self):
        """29 位扩展ID（OBD-II 诊断物理寻址 0x18DAF110 就是扩展帧）"""
        self.reader.send(0x18DAF110, b"\x02\x10\x01", is_extended=True)
        frame = next(self.reader.stream())
        self.assertEqual(frame.frame_id, 0x18DAF110)
        self.assertTrue(frame.is_extended)
        self.assertIn("0x18DAF110", repr(frame))

    def test_full_dlc_frame(self):
        """经典CAN 满载 8 字节"""
        payload = bytes(range(8))
        self.reader.send(0x200, payload)
        frame = next(self.reader.stream())
        self.assertEqual(frame.data, payload)
        self.assertEqual(frame.dlc, 8)

    def test_can_filters_only_pass_matching_ids(self):
        """过滤交给 python-can 做，不匹配的ID根本不会进应用层"""
        reader = CANBusReader(
            interface="virtual",
            channel=f"{self.channel}_filtered",
            receive_own_messages=True,
            recv_timeout=0.1,
            can_filters=[{"can_id": 0x123, "can_mask": 0x7FF, "extended": False}],
        )
        with reader:
            reader.send(0x999, b"\xFF")  # 应被过滤掉
            reader.send(0x123, b"\x11")  # 应放行

            frames = []
            for frame in reader.stream():
                frames.append(frame)
                break

            self.assertEqual(len(frames), 1)
            self.assertEqual(frames[0].frame_id, 0x123)

    def test_stop_terminates_stream(self):
        """stop() 之后 stream() 必须尽快返回，不能卡死在 recv 里"""
        self.reader.send(0x111, b"\x01")
        gen = self.reader.stream()

        first = next(gen)
        self.assertEqual(first.frame_id, 0x111)

        self.reader.stop()
        remaining = list(gen)  # 若 stop() 无效，这里会永久阻塞
        self.assertEqual(remaining, [])

    def test_duration_stops_silent_stream_on_time(self):
        """总线一帧都没有时，duration 也必须按时返回

        回归测试：时长检查原先写在调用方的 for 循环体里，静默总线下循环体永不执行，
        `--duration` 形同虚设，脚本会永久阻塞。现在截止时间由 stream() 自己盯着。
        """
        reader = CANBusReader(
            interface="virtual",
            channel=self.channel,
            receive_own_messages=True,
            recv_timeout=0.5,
            duration=0.6,
        )
        with reader:
            started = time.monotonic()
            frames = list(reader.stream())  # 没人发帧，靠 duration 收尾
            elapsed = time.monotonic() - started

        self.assertEqual(frames, [])
        self.assertLess(elapsed, 3.0, "静默总线上 duration 没能及时结束 stream()")
        self.assertGreaterEqual(elapsed, 0.5, "duration 被提前截断了")

    def test_duration_still_delivers_frames_before_deadline(self):
        """duration 生效期间收到的帧不能被丢掉"""
        reader = CANBusReader(
            interface="virtual",
            channel=self.channel,
            receive_own_messages=True,
            recv_timeout=0.2,
            duration=1.5,
        )
        with reader:
            for i in range(3):
                reader.send(0x120 + i, bytes([i]))
            frames = list(reader.stream())

        self.assertEqual([f.frame_id for f in frames], [0x120, 0x121, 0x122])
        self.assertEqual(reader.stats["frames_read"], 3)

    def test_context_manager_closes(self):
        reader = CANBusReader(
            interface="virtual",
            channel=f"{self.channel}_ctx",
            receive_own_messages=True,
            recv_timeout=0.1,
        )
        with reader as opened:
            self.assertIs(opened, reader)
            self.assertTrue(reader.is_open)
        self.assertFalse(reader.is_open)

    def test_close_is_idempotent(self):
        self.reader.close()
        self.reader.close()  # 第二次不应抛异常
        self.assertFalse(self.reader.is_open)

    def test_stats_counts_frames(self):
        self.reader.send(0x123, b"\x01")
        self.reader.send(0x124, b"\x02")

        stream = self.reader.stream()
        next(stream)
        next(stream)

        stats = self.reader.stats
        self.assertEqual(stats["frames_read"], 2)
        self.assertEqual(stats["errors"], 0)
        self.assertTrue(stats["is_open"])
        self.assertIsNone(stats["last_error"])

    def test_repr_shows_state_and_config(self):
        r = repr(self.reader)
        self.assertIn("CANBusReader", r)
        self.assertIn("virtual", r)
        self.assertIn("state=open", r)
        self.reader.close()
        self.assertIn("state=closed", repr(self.reader))

    def test_decode_pipeline_end_to_end(self):
        """实车链路的等价验证：virtual 总线收到的帧能被项目自研 DBC 解码器解析

        这一步证明 CANBusReader 产出的 CANFrame 与 VirtualECU 产出的完全同构，
        上层 pipeline 不需要知道数据来自硬件还是仿真。
        """
        from src.can_parser import CANDecoder, DBCParser

        dbc = Path(__file__).parent.parent / "data" / "dbc_files" / "sample_powertrain.dbc"
        if not dbc.exists():
            self.skipTest(f"DBC 文件不存在: {dbc}")

        decoder = CANDecoder(DBCParser(dbc))
        # ENGINE_DATA_01 (0x600)：EngineSpeed 系数 0.125，raw=8000 → 1000 rpm
        self.reader.send(0x600, (8000).to_bytes(2, "little") + bytes(6))

        frame = next(self.reader.stream())
        decoded = decoder.decode(frame.frame_id, frame.data, frame.timestamp)

        self.assertIsNotNone(decoded)
        self.assertEqual(decoded.message_name, "ENGINE_DATA_01")
        self.assertAlmostEqual(decoded.signals["EngineSpeed"].physical_value, 1000.0, places=3)


@unittest.skipUnless(HAS_PYTHON_CAN, "python-can not installed")
class TestCANBusReaderErrorPaths(unittest.TestCase):
    """实车对接最容易踩的坑：接口名写错、设备没插、后端依赖缺失"""

    def test_invalid_interface_raises_valueerror(self):
        reader = CANBusReader(interface="no_such_iface_xyz", channel="x")
        with self.assertRaises(ValueError) as ctx:
            reader.open()
        # 报错里要列出 python-can 真正支持的接口名，否则用户只能去翻文档
        self.assertIn("no_such_iface_xyz", str(ctx.exception))
        self.assertIn("socketcan", str(ctx.exception))
        self.assertIn("slcan", str(ctx.exception))

    def test_missing_serial_device_raises_runtimeerror(self):
        """设备不存在时应转成 RuntimeError + 中文排查提示，而非裸 CanInitializationError"""
        reader = CANBusReader(interface="slcan", channel="COM_VHM_NOPE", bitrate=500000)
        with self.assertRaises(RuntimeError) as ctx:
            reader.open()
        msg = str(ctx.exception)
        self.assertIn("初始化失败", msg)
        self.assertIn("COM_VHM_NOPE", msg)
        self.assertFalse(reader.is_open)

    def test_socketcan_unavailable_on_windows(self):
        """Windows 上没有 SocketCAN，报错要被收敛成可读信息而不是崩栈"""
        if sys.platform == "win32":
            reader = CANBusReader(interface="socketcan", channel="vcan9")
            with self.assertRaises((RuntimeError, OSError)):
                reader.open()
        else:
            self.skipTest("SocketCAN 仅在 Windows 上验证不可用分支")

    def test_interface_hints_are_all_valid(self):
        """文档里给出的接口提示必须是 python-can 真支持的，避免写出跑不通的例子"""
        import can

        for name in CANBusReader.INTERFACE_HINTS:
            self.assertIn(name, can.VALID_INTERFACES)


    def test_default_channels_are_all_valid_interfaces(self):
        """默认通道表的键必须是 python-can 真支持的接口名"""
        import can

        for name in CANBusReader.DEFAULT_CHANNELS:
            self.assertIn(name, can.VALID_INTERFACES)

    def test_interface_without_default_channel_requires_explicit(self):
        """没有默认通道的接口必须显式给 channel，且报错要列出已有默认值的接口

        回归测试：脚本层曾抢先做 channel 兜底，导致 `--interface bogus` 报出
        「没有默认通道」而不是「未知接口名」，把最常见的手误藏在了后面。
        """
        import can

        without_default = sorted(set(can.VALID_INTERFACES) - set(CANBusReader.DEFAULT_CHANNELS))
        if not without_default:
            self.skipTest("所有接口都有默认通道，本用例无适用对象")

        reader = CANBusReader(interface=without_default[0])
        with self.assertRaises(ValueError) as ctx:
            reader.open()
        self.assertIn("必须显式指定 channel", str(ctx.exception))
        self.assertIn("slcan→COM3", str(ctx.exception))

    def test_explicit_channel_wins_over_default(self):
        """显式传入的 channel 优先于 DEFAULT_CHANNELS"""
        reader = CANBusReader(interface="slcan", channel="COM_VHM_EXPLICIT")
        with self.assertRaises(RuntimeError) as ctx:
            reader.open()
        self.assertIn("COM_VHM_EXPLICIT", str(ctx.exception))
        self.assertNotIn("COM3", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
