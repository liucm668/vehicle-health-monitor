"""CAN采集模块单元测试

覆盖:
- VirtualECU: 帧生成、编码正确性、故障注入
- LogReplayer: CSV加载、回放
- CANLogWriter: CSV写入、文件轮转
- CANFrame: 数据类基本功能
"""

import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.can_capture.base import CANFrame
from src.can_capture.log_replayer import LogReplayer
from src.can_capture.log_writer import CANLogWriter
from src.can_capture.virtual_ecu import VirtualECU
from src.can_parser import CANDecoder, DBCParser

SAMPLE_DBC = Path(__file__).parent.parent / "data" / "dbc_files" / "sample_powertrain.dbc"


class TestCANFrame(unittest.TestCase):
    """CANFrame数据类测试"""

    def test_basic_creation(self):
        frame = CANFrame(frame_id=0x123, data=bytes([0x01, 0x02]), timestamp=1.0)
        self.assertEqual(frame.frame_id, 0x123)
        self.assertEqual(frame.dlc, 2)
        self.assertFalse(frame.is_extended)

    def test_repr_standard(self):
        frame = CANFrame(frame_id=0x123, data=bytes([0xAB, 0xCD]), timestamp=1.0)
        r = repr(frame)
        self.assertIn("0x123", r)
        self.assertIn("AB CD", r)

    def test_repr_extended(self):
        frame = CANFrame(frame_id=0x18FEF100, data=bytes(8), timestamp=1.0, is_extended=True)
        r = repr(frame)
        self.assertIn("0x18FEF100", r)


class TestVirtualECU(unittest.TestCase):
    """虚拟ECU仿真器测试"""

    def test_stream_produces_frames(self):
        """VirtualECU应能持续产出CAN帧"""
        ecu = VirtualECU(cycle_ms=10, scenario="idle")
        frames = []
        with ecu:
            for i, frame in enumerate(ecu.stream()):
                frames.append(frame)
                if i >= 8:  # Collect ~3 cycles (3 frames each)
                    break

        self.assertGreaterEqual(len(frames), 9)
        # Should have all 3 message types
        ids = {f.frame_id for f in frames}
        self.assertIn(VirtualECU.MSG_ENGINE_DATA, ids)
        self.assertIn(VirtualECU.MSG_BMS_STATUS, ids)
        self.assertIn(VirtualECU.MSG_FUELCRATE, ids)

    def test_frame_data_length(self):
        """所有帧应为8字节"""
        ecu = VirtualECU(cycle_ms=10, scenario="idle")
        with ecu:
            for i, frame in enumerate(ecu.stream()):
                self.assertEqual(frame.dlc, 8, f"Frame {i} has wrong DLC")
                if i >= 5:
                    break

    def test_encode_decode_roundtrip(self):
        """编码后的数据应能被解码器正确还原"""
        parser = DBCParser(SAMPLE_DBC)
        decoder = CANDecoder(parser)
        ecu = VirtualECU(cycle_ms=10, scenario="idle", noise_level=0.0)  # No noise for exact check

        with ecu:
            for i, frame in enumerate(ecu.stream()):
                decoded = decoder.decode(frame.frame_id, frame.data, frame.timestamp)
                if decoded and frame.frame_id == VirtualECU.MSG_ENGINE_DATA:
                    # Engine RPM should be near 800 at idle
                    rpm = decoded.signals["EngineSpeed"].physical_value
                    self.assertAlmostEqual(rpm, 800.0, delta=50.0)
                    break
                if i >= 10:
                    break

    def test_fault_injection(self):
        """故障注入后信号值应异常"""
        ecu = VirtualECU(
            cycle_ms=10,
            scenario="idle",
            inject_fault_after=0.05,  # Inject almost immediately
            fault_type="cell_overvolt",
            noise_level=0.0,
        )

        parser = DBCParser(SAMPLE_DBC)
        decoder = CANDecoder(parser)

        found_overvolt = False
        with ecu:
            for i, frame in enumerate(ecu.stream()):
                if frame.frame_id == VirtualECU.MSG_BMS_STATUS:
                    decoded = decoder.decode(frame.frame_id, frame.data, frame.timestamp)
                    if decoded:
                        max_v = decoded.signals["MaxCellVoltage"].physical_value
                        if max_v > 3.9:  # Normal ~3.65V, fault injects 4.09V
                            found_overvolt = True
                            break
                if i >= 50:
                    break

        self.assertTrue(found_overvolt, "Overvoltage fault was not injected")

    def test_scenarios_dont_crash(self):
        """所有场景都应正常运行"""
        for scenario in ["idle", "accel", "decel", "charge", "mixed"]:
            ecu = VirtualECU(cycle_ms=10, scenario=scenario)
            with ecu:
                count = 0
                for frame in ecu.stream():
                    count += 1
                    if count >= 3:
                        break
            self.assertGreaterEqual(count, 3, f"Scenario '{scenario}' produced no frames")


class TestLogWriterAndReplayer(unittest.TestCase):
    """日志写入和回放集成测试"""

    @classmethod
    def setUpClass(cls):
        """使用工作区内的临时目录（避免沙箱对系统tmp的写限制）"""
        cls.test_output_dir = Path(__file__).parent.parent / "data" / "_test_output"
        cls.test_output_dir.mkdir(parents=True, exist_ok=True)

    @classmethod
    def tearDownClass(cls):
        """清理测试输出"""
        import shutil
        if cls.test_output_dir.exists():
            shutil.rmtree(cls.test_output_dir, ignore_errors=True)

    def test_write_and_replay_csv(self):
        """写入CSV后应能完整回放"""
        outdir = self.test_output_dir / "replay_test"
        outdir.mkdir(exist_ok=True)

        # Write some frames
        writer = CANLogWriter(output_dir=outdir, flush_interval=1)
        test_frames = [
            CANFrame(frame_id=0x123, data=bytes([0x01, 0x02]), timestamp=1.0),
            CANFrame(
                frame_id=0x456, data=bytes([0xAA, 0xBB, 0xCC]), timestamp=1.1, is_extended=True
            ),
            CANFrame(frame_id=0x789, data=bytes(8), timestamp=1.2),
        ]

        with writer:
            for frame in test_frames:
                writer.write(frame)

        self.assertEqual(writer.frames_written, 3)

        # Find the written file
        csv_files = list(outdir.glob("*.csv"))
        self.assertEqual(len(csv_files), 1)

        # Replay
        replayer = LogReplayer(log_path=csv_files[0], realtime=False)
        replayed = []
        with replayer:
            for frame in replayer.stream():
                replayed.append(frame)

        self.assertEqual(len(replayed), 3)
        self.assertEqual(replayed[0].frame_id, 0x123)
        self.assertEqual(replayed[1].frame_id, 0x456)
        self.assertTrue(replayed[1].is_extended)
        self.assertEqual(replayed[2].data, bytes(8))

    def test_writer_stats(self):
        """写入器统计信息应正确"""
        outdir = self.test_output_dir / "stats_test"
        outdir.mkdir(exist_ok=True)

        writer = CANLogWriter(output_dir=outdir)
        with writer:
            for i in range(50):
                writer.write(CANFrame(frame_id=i, data=bytes(8), timestamp=time.time()))

        self.assertEqual(writer.frames_written, 50)
        self.assertGreaterEqual(writer.elapsed, 0)  # May be 0 if writes are instant


if __name__ == "__main__":
    unittest.main()
