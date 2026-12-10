"""UDS over CAN 传输层测试（P6）

分三层，从不依赖硬件到依赖硬件：

1. TestCanLinkContract       —— 纯 Python 假 Link，验证 CanLink 契约，不门控
2. TestUdsTransportInProcess —— 用内存队列把 UdsCanTransport 与 UdsEcuCanNode
                                对接起来，跑完整 ISO-TP 分段/流控，不门控
3. TestUdsOverVirtualCan     —— 换成 python-can 的 virtual 接口，走真实
                                队列/ socket 栈，需要 python-can，门控跳过

第 2 层是主力：它证明协议实现本身是对的；第 3 层只证明适配层接得对。
分开的好处是，没装 python-can 的机器上仍然守得住 ISO-TP 的正确性。

注意 UdsClient 的高层方法返回的是**解析后的 Python 值**（bool / str / int /
list），不是 UdsResponse 对象；要断言报文结构得用 client.send(UdsRequest(...))
或 client.last_exchange。这两条路径本文件都覆盖。
"""

from __future__ import annotations

import queue
import struct
import sys
import threading
import time
import unittest
from importlib.util import find_spec
from pathlib import Path

ROOT = Path(__file__).parent.parent
# can_transport 不 import can_capture（刻意解耦），但本测试要同时用两边，
# 所以两条路径都得插：repo 根给 `src.can_capture...`，src 给 `uds_protocol...`
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from uds_protocol.can_transport import (  # noqa: E402
    CanBusReaderLink,
    CanLink,
    UdsCanTransport,
    UdsEcuCanNode,
)
from uds_protocol.constants import NRC, SESSION_TYPE, SID  # noqa: E402
from uds_protocol.ecu_simulator import EcuSimulator  # noqa: E402
from uds_protocol.isotp import (  # noqa: E402
    CAN_CLASSIC_DLC,
    IsoTpConfig,
    IsoTpTimeoutError,
    describe_frame,
)
from uds_protocol.message import NegativeResponse, UdsRequest, UdsResponse  # noqa: E402
from uds_protocol.uds_client import UdsClient, UdsTransport  # noqa: E402

HAS_PYTHON_CAN = find_spec("can") is not None

TESTER_CFG = IsoTpConfig(tx_id=0x7E0, rx_id=0x7E8)

# ReadDataByIdentifier(F190) 的响应报文长度：
#   0x62(SID+0x40) + 0x00(sub_function) + F1 90(DID回显) + 17字节VIN = 21 字节
VIN_RESPONSE_LEN = 21


# ---------------------------------------------------------------------------
# 测试替身：两条 CanLink 用内存队列对接，等于一条不丢帧的理想 CAN 总线
# ---------------------------------------------------------------------------
class QueueLink(CanLink):
    """把 send_frame 塞进 outbox、从 inbox 取帧的 CanLink。

    drain() 继承 ABC 的默认实现（循环 recv_frame 到 None），
    配合 timeout=0.0 的 get_nowait 语义正好能清空 inbox。
    """

    def __init__(self, outbox: queue.Queue, inbox: queue.Queue):
        self.outbox = outbox
        self.inbox = inbox
        self.sent: list[tuple[int, bytes, bool]] = []

    def send_frame(self, arb_id: int, data: bytes, is_extended: bool = False) -> None:
        item = (arb_id, bytes(data), is_extended)
        self.sent.append(item)
        self.outbox.put(item)

    def recv_frame(self, timeout: float) -> tuple[int, bytes, bool] | None:
        try:
            if timeout and timeout > 0:
                return self.inbox.get(timeout=timeout)
            return self.inbox.get_nowait()
        except queue.Empty:
            return None


class LinkedPair:
    """一对背靠背的 QueueLink，模拟同一条总线上的两个节点"""

    def __init__(self) -> None:
        self.a_to_b: queue.Queue = queue.Queue()
        self.b_to_a: queue.Queue = queue.Queue()

    @property
    def link_a(self) -> QueueLink:
        return QueueLink(self.a_to_b, self.b_to_a)

    @property
    def link_b(self) -> QueueLink:
        return QueueLink(self.b_to_a, self.a_to_b)


class RecordingReader:
    """假 CANBusReader，只为验证 CanBusReaderLink 的鸭子类型适配"""

    def __init__(self) -> None:
        self.sent: list[tuple[int, bytes, bool]] = []
        self.opened = 0
        self.closed = 0
        self._queue: queue.Queue = queue.Queue()

    def send(self, frame_id: int, data: bytes, is_extended: bool = False,
             timeout: float = 1.0) -> None:
        self.sent.append((frame_id, bytes(data), is_extended))

    def recv(self, timeout: float | None = None):
        try:
            return self._queue.get_nowait()
        except queue.Empty:
            return None

    def open(self) -> None:
        self.opened += 1

    def close(self) -> None:
        self.closed += 1


class FakeFrame:
    """假 CANFrame，只提供 CanBusReaderLink.recv_frame 用到的三个属性"""

    def __init__(self, frame_id: int, data: bytes, is_extended: bool = False):
        self.frame_id = frame_id
        self.data = data
        self.is_extended = is_extended


class EcuThread:
    """把 UdsEcuCanNode 跑在后台 daemon 线程里

    真实 ECU 是并发响应的，同线程串行跑就测不出超时与竞态。
    线程里的异常会静默消失，所以显式存进 self.error 供断言。
    """

    def __init__(self, link: CanLink, ecu: EcuSimulator | None = None,
                 config: IsoTpConfig | None = None):
        self.node = UdsEcuCanNode(link, ecu, config)
        self.error: BaseException | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        try:
            while not self._stop.is_set():
                self.node.handle_one(timeout=0.05)
        except BaseException as exc:  # noqa: BLE001 - 测试里要把异常捞出来
            self.error = exc

    def start(self) -> EcuThread:
        self._thread.start()
        return self

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._thread.join(timeout=timeout)


def wait_for(predicate, timeout: float = 3.0, interval: float = 0.01) -> bool:
    """轮询等条件成立。真 CAN 栈是异步的，硬 sleep 会让测试既慢又不稳。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def wire_kinds(trace: list[dict], direction: str) -> list[str]:
    """从 last_trace 里取出某一方向所有帧的 ISO-TP 帧型名"""
    out = []
    for entry in trace:
        if entry["dir"] != direction:
            continue
        raw = bytes.fromhex(entry["data"].replace(" ", ""))
        out.append(describe_frame(raw)["type"])
    return out


# ---------------------------------------------------------------------------
# 第 1 层：CanLink 契约
# ---------------------------------------------------------------------------
class TestCanLinkContract(unittest.TestCase):
    """不需要任何第三方依赖"""

    def test_send_then_recv_roundtrip(self):
        pair = LinkedPair()
        a, b = pair.link_a, pair.link_b
        a.send_frame(0x7E0, b"\x3E\x00")
        self.assertEqual(b.recv_frame(0.1), (0x7E0, b"\x3E\x00", False))

    def test_recv_returns_none_on_empty(self):
        pair = LinkedPair()
        self.assertIsNone(pair.link_a.recv_frame(0.0))

    def test_drain_clears_inbox(self):
        pair = LinkedPair()
        a, b = pair.link_a, pair.link_b
        for i in range(5):
            a.send_frame(0x7E0, bytes([i]))
        b.drain(timeout=0.0)
        self.assertIsNone(b.recv_frame(0.0), "drain 之后 inbox 应为空")

    def test_extended_flag_is_preserved(self):
        pair = LinkedPair()
        a, b = pair.link_a, pair.link_b
        a.send_frame(0x18DAF110, b"\x02\x3E\x00", is_extended=True)
        self.assertEqual(b.recv_frame(0.1), (0x18DAF110, b"\x02\x3E\x00", True))

    def test_can_bus_reader_link_adapts_duck_typed_reader(self):
        """CanBusReaderLink 只认 send/recv 两个方法，不 import can_capture"""
        reader = RecordingReader()
        link = CanBusReaderLink(reader)
        link.send_frame(0x7E0, b"\x3E\x00")
        self.assertEqual(reader.sent, [(0x7E0, b"\x3E\x00", False)])
        self.assertIsNone(link.recv_frame(0.0))

        reader._queue.put(FakeFrame(0x7E8, b"\x7E\x00", False))
        self.assertEqual(link.recv_frame(0.0), (0x7E8, b"\x7E\x00", False))

    def test_can_bus_reader_link_forwards_open_close(self):
        reader = RecordingReader()
        link = CanBusReaderLink(reader)
        link.open()
        link.close()
        self.assertEqual((reader.opened, reader.closed), (1, 1))


# ---------------------------------------------------------------------------
# 第 2 层：UdsCanTransport + UdsEcuCanNode 内存对接（主力覆盖）
# ---------------------------------------------------------------------------
class TestUdsTransportInProcess(unittest.TestCase):
    """跑完整 ISO-TP，但不需要 python-can"""

    def setUp(self):
        self.pair = LinkedPair()
        self.transport = UdsCanTransport(self.pair.link_a, TESTER_CFG, p2_timeout=2.0)
        self.client = UdsClient(self.transport)
        self.ecu_thread = EcuThread(self.pair.link_b, config=TESTER_CFG).start()
        self.addCleanup(self.ecu_thread.stop)

    def assertNoEcuThreadError(self):
        self.assertIsNone(self.ecu_thread.error, f"ECU 线程异常: {self.ecu_thread.error}")

    # -- 单帧 ---------------------------------------------------------------
    def test_single_frame_tester_present(self):
        # tester_present(suppress_response=...) 返回 bool，不是响应对象
        self.assertTrue(self.client.tester_present())
        self.assertNoEcuThreadError()

        trace = self.transport.last_trace
        self.assertEqual(len(trace), 2, f"单帧应只有 1 TX + 1 RX，实际 {trace}")
        self.assertEqual(trace[0]["dir"], "tx")
        self.assertEqual(trace[1]["dir"], "rx")
        self.assertEqual(trace[0]["len"], CAN_CLASSIC_DLC, "默认开填充，应补齐 8 字节")
        self.assertEqual(wire_kinds(trace, "tx"), ["SINGLE"])
        self.assertEqual(wire_kinds(trace, "rx"), ["SINGLE"])

    def test_uds_client_accepts_transport_via_protocol(self):
        """UdsClient 认的是 process_request 契约，不是具体类型"""
        self.assertIsInstance(self.transport, UdsTransport)
        # .ecu 是保留的旧别名，scripts/uds_demo.py 与教学示例都在用
        self.assertIs(self.client.ecu, self.client.transport)

    def test_ecu_simulator_also_satisfies_the_protocol(self):
        """进程内直连仍然可用：EcuSimulator 结构性满足 UdsTransport"""
        simulator = EcuSimulator()
        self.assertIsInstance(simulator, UdsTransport)
        direct = UdsClient(simulator)
        self.assertTrue(direct.tester_present())
        # 直连模式下 last_trace 不存在，但 last_exchange 一样能用
        self.assertTrue(direct.last_exchange["is_positive"])

    # -- 多帧 ---------------------------------------------------------------
    def test_read_vin_is_multiframe(self):
        # read_vin() 返回解析后的 VIN 字符串
        vin = self.client.read_vin()
        self.assertIsInstance(vin, str)
        self.assertEqual(len(vin), 17, f"VIN 长度应为 17，实际 {vin!r}")
        self.assertEqual(vin, "LSVAU2180N2123456")

        # 21 字节 > 单帧容量 7，必须走 FF + 3×CF（6 + 7 + 7 + 1）
        rx_kinds = wire_kinds(self.transport.last_trace, "rx")
        self.assertEqual(rx_kinds[0], "FIRST", f"首帧类型错: {rx_kinds}")
        self.assertEqual(rx_kinds.count("CONSECUTIVE"), 3, f"应有 3 个连续帧: {rx_kinds}")
        # 诊断仪每收到首帧要回一个 FC(CTS)
        self.assertEqual(wire_kinds(self.transport.last_trace, "tx").count("FLOW_CONTROL"), 1)
        self.assertNoEcuThreadError()

    def test_read_vin_response_length_field_is_21(self):
        self.client.read_vin()
        rx = [t for t in self.transport.last_trace if t["dir"] == "rx"]
        first = bytes.fromhex(rx[0]["data"].replace(" ", ""))
        self.assertEqual(first[0] >> 4, 0x1, "第一个收到的帧应是 FirstFrame")
        total = ((first[0] & 0x0F) << 8) | first[1]
        self.assertEqual(total, VIN_RESPONSE_LEN, "FF 的 12 位长度字段应是 21")

    def test_raw_request_bytes_are_preserved(self):
        """直接用 send() 拿响应对象，验证 DID 在报文里的位置没被传输层挪动"""
        req = UdsRequest(service_id=SID.READ_DATA_BY_IDENTIFIER, data=b"\xF1\x90")
        resp = self.client.send(req)
        self.assertIsInstance(resp, UdsResponse)
        self.assertEqual(resp.service_id, SID.READ_DATA_BY_IDENTIFIER)
        self.assertEqual(resp.sub_function, 0x00)
        # data 里先是 2 字节 DID 回显，再是 17 字节 VIN
        self.assertEqual(resp.data[:2], b"\xF1\x90", "DID 应原样回显")
        self.assertEqual(resp.data[2:].decode("ascii"), "LSVAU2180N2123456")

        # 线上第一个 TX 帧也应是这个请求的单帧形态
        tx0 = bytes.fromhex(self.transport.last_trace[0]["data"].replace(" ", ""))
        self.assertEqual(tx0[0], 0x04, "SF 长度字段应为 4")
        self.assertEqual(tx0[1:5], b"\x22\x00\xF1\x90")

    def test_read_dtc_information_is_multiframe(self):
        dtcs = self.client.read_dtcs_by_status(0xFF)
        self.assertIsInstance(dtcs, list)
        self.assertGreater(len(dtcs), 0, "示例 ECU 应预置了若干 DTC")
        for dtc in dtcs:
            self.assertEqual(set(dtc), {"dtc_code", "dtc_hex", "status"})
            self.assertTrue(dtc["dtc_hex"].startswith("0x"))
        self.assertNoEcuThreadError()

    def test_read_number_of_dtcs_matches_list_length(self):
        count = self.client.read_number_of_dtcs(0xFF)
        self.assertIsInstance(count, int)
        self.assertGreaterEqual(count, 0, "失败会返回 -1")
        self.assertEqual(count, len(self.client.read_dtcs_by_status(0xFF)))
        self.assertNoEcuThreadError()

    # -- 会话与复位 ---------------------------------------------------------
    def test_session_switch_echoes_sub_function(self):
        self.assertTrue(self.client.switch_session(SESSION_TYPE.EXTENDED))
        resp = self.client.send(
            UdsRequest(service_id=SID.DIAGNOSTIC_SESSION_CONTROL,
                       sub_function=SESSION_TYPE.DEFAULT)
        )
        self.assertIsInstance(resp, UdsResponse)
        self.assertEqual(resp.sub_function, SESSION_TYPE.DEFAULT, "应回显会话类型")
        # 服务实现返回 P2_Server_Max = 25ms
        self.assertEqual(resp.data, struct.pack(">H", 25))
        self.assertNoEcuThreadError()

    def test_ecu_reset_needs_extended_session(self):
        """ECUReset 只在 Extended/Programming 会话下可用，默认会话应被拒"""
        self.assertFalse(self.client.ecu_reset(0x01), "默认会话下应返回 False")
        resp = self.client.send(UdsRequest(service_id=SID.ECU_RESET, sub_function=0x01))
        self.assertIsInstance(resp, NegativeResponse)
        self.assertEqual(resp.nrc, NRC.CONDITIONS_NOT_CORRECT)

        self.assertTrue(self.client.switch_session(SESSION_TYPE.EXTENDED))
        self.assertTrue(self.client.ecu_reset(0x01), "扩展会话下应成功")
        self.assertNoEcuThreadError()

    # -- 安全访问 -----------------------------------------------------------
    def test_security_access_seed_and_key(self):
        seed = self.client.security_access_request_seed()
        self.assertIsInstance(seed, int, "seed 是 4 字节大端整数，不是 bytes")
        self.assertGreaterEqual(seed, 0x00010000)
        self.assertLessEqual(seed, 0xFFFFFFFE)

        # 与服务端约定一致：key = seed XOR 0xA5A5A5A5（services.py 里的简化算法）
        key = seed ^ 0xA5A5A5A5
        self.assertTrue(self.client.security_access_send_key(key))
        self.assertNoEcuThreadError()

    def test_security_access_wrong_key_is_rejected(self):
        seed = self.client.security_access_request_seed()
        self.assertFalse(self.client.security_access_send_key(seed ^ 0xDEADBEEF))
        resp = self.client.send(
            UdsRequest(service_id=SID.SECURITY_ACCESS, sub_function=0x02,
                       data=struct.pack(">I", 0x12345678))
        )
        self.assertIsInstance(resp, NegativeResponse)
        self.assertEqual(resp.nrc, NRC.INVALID_KEY)
        self.assertNoEcuThreadError()

    def test_clear_dtc(self):
        # ClearDiagnosticInformation(0x14) 有会话前置条件：services.py 里
        # `if not session.is_in_extended_session(): return NRC.CONDITIONS_NOT_CORRECT`
        # 所以默认会话下必须先被拒，切到扩展会话才能清。顺带把这条前置条件也覆盖了。
        self.assertFalse(self.client.clear_all_dtcs())
        self.assertEqual(self.client._last_response.nrc, NRC.CONDITIONS_NOT_CORRECT)

        self.assertTrue(self.client.switch_session(SESSION_TYPE.EXTENDED))
        self.assertTrue(self.client.clear_all_dtcs())
        # 清完之后按掩码读应该空了
        self.assertEqual(self.client.read_dtcs_by_status(0xFF), [])
        self.assertNoEcuThreadError()

    # -- 统计与轨迹 ---------------------------------------------------------
    def test_stats_and_trace_shape(self):
        self.client.tester_present()
        stats = self.transport.stats
        self.assertEqual(stats["requests"], 1)
        self.assertEqual(stats["timeouts"], 0)
        self.assertEqual(stats["responses"], 1)

        trace = self.transport.last_trace
        self.assertEqual(len(trace), 2)
        for entry in trace:
            self.assertEqual(set(entry), {"dir", "kind", "arb_id", "data", "len"})
            self.assertIn(entry["dir"], ("tx", "rx"))
            # data 是空格分隔的大写十六进制，能被 fromhex 反解
            bytes.fromhex(entry["data"].replace(" ", ""))

    def test_stats_accumulate_across_requests(self):
        for _ in range(4):
            self.client.tester_present()
        stats = self.transport.stats
        self.assertEqual(stats["requests"], 4)
        self.assertEqual(stats["responses"], 4)
        self.assertEqual(stats["timeouts"], 0)
        self.assertNoEcuThreadError()

    def test_ecu_node_counts_handled_requests(self):
        self.client.tester_present()
        self.client.read_vin()
        node = self.ecu_thread.node
        self.assertTrue(
            wait_for(lambda: node.stats["requests_handled"] >= 2),
            f"ECU 节点应至少处理 2 条请求，实际 {node.stats}",
        )
        self.assertEqual(node.stats["errors"], 0)
        self.assertNoEcuThreadError()

    def test_arb_ids_are_swapped_between_tester_and_ecu(self):
        node = self.ecu_thread.node
        self.assertEqual(
            (self.transport.config.tx_id, self.transport.config.rx_id), (0x7E0, 0x7E8)
        )
        self.assertEqual((node.config.tx_id, node.config.rx_id), (0x7E8, 0x7E0))

    def test_ecu_node_serve_returns_handled_count(self):
        """serve() 在独立线程里跑，返回本次处理的请求数"""
        pair = LinkedPair()
        node = UdsEcuCanNode(pair.link_b, config=TESTER_CFG)
        stop = threading.Event()
        done: list[int] = []

        def run() -> None:
            done.append(node.serve(stop_event=stop))

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        try:
            transport = UdsCanTransport(pair.link_a, TESTER_CFG, p2_timeout=2.0)
            for _ in range(3):
                UdsClient(transport).tester_present()
            self.assertTrue(wait_for(lambda: node.stats["requests_handled"] >= 3))
        finally:
            stop.set()
            thread.join(timeout=5.0)

        self.assertEqual(done, [3], f"serve 应报告处理了 3 条请求，实际 {done}")


class TestUdsTransportFailurePaths(unittest.TestCase):
    """超时、错 ID、坏帧：这些路径不该把节点或客户端搞崩"""

    def test_timeout_when_no_ecu_answers(self):
        pair = LinkedPair()
        transport = UdsCanTransport(pair.link_a, TESTER_CFG, p2_timeout=0.2)
        client = UdsClient(transport)
        start = time.monotonic()
        with self.assertRaises(IsoTpTimeoutError):
            client.tester_present()
        elapsed = time.monotonic() - start
        self.assertGreaterEqual(elapsed, 0.15, "应真的等满了 p2_timeout")
        self.assertLess(elapsed, 2.0, "不该无限等")
        self.assertEqual(transport.stats["timeouts"], 1)
        self.assertEqual(transport.stats["responses"], 0)

    def test_wrong_rx_id_yields_timeout(self):
        pair = LinkedPair()
        # ECU 在 0x7E8 回帧，但诊断仪盯着 0x7FF → 永远收不到
        ecu = EcuThread(pair.link_b, config=TESTER_CFG).start()
        self.addCleanup(ecu.stop)
        transport = UdsCanTransport(
            pair.link_a,
            IsoTpConfig(tx_id=0x7E0, rx_id=0x7FF),
            p2_timeout=0.3,
        )
        start = time.monotonic()
        with self.assertRaises(IsoTpTimeoutError):
            UdsClient(transport).tester_present()
        self.assertLess(time.monotonic() - start, 2.0)
        self.assertEqual(transport.stats["timeouts"], 1)
        self.assertIsNone(ecu.error)

    def test_ecu_node_survives_malformed_frame(self):
        pair = LinkedPair()
        thread = EcuThread(pair.link_b, config=TESTER_CFG).start()
        self.addCleanup(thread.stop)

        # 往 ECU 的 rx_id 灌一帧非法数据（转义单帧却没有长度字节）
        pair.link_a.send_frame(0x7E0, b"\x00" * CAN_CLASSIC_DLC)
        time.sleep(0.3)

        # 节点线程不该死，后续正常请求仍能通
        transport = UdsCanTransport(pair.link_a, TESTER_CFG, p2_timeout=2.0)
        self.assertTrue(
            UdsClient(transport).tester_present(),
            "坏帧之后节点应仍能服务",
        )
        self.assertIsNone(thread.error, f"ECU 线程崩了: {thread.error}")

    def test_negative_response_crosses_the_link(self):
        """不支持的服务要原样把 NRC 传回来，而不是超时"""
        pair = LinkedPair()
        thread = EcuThread(pair.link_b, config=TESTER_CFG).start()
        self.addCleanup(thread.stop)
        transport = UdsCanTransport(pair.link_a, TESTER_CFG, p2_timeout=2.0)

        # 0x83 未实现，EcuSimulator 应回 serviceNotSupported
        raw = transport.process_request(bytes([0x83, 0x00]))
        self.assertEqual(raw[0], 0x7F, f"应是否定响应，实际 {raw!r}")
        resp = NegativeResponse.from_bytes(raw)
        self.assertEqual(resp.rejected_service_id, 0x83)
        self.assertEqual(resp.nrc, NRC.SERVICE_NOT_SUPPORTED)
        self.assertIsNone(thread.error)

    def test_unsupported_sub_function_returns_nrc(self):
        pair = LinkedPair()
        thread = EcuThread(pair.link_b, config=TESTER_CFG).start()
        self.addCleanup(thread.stop)
        transport = UdsCanTransport(pair.link_a, TESTER_CFG, p2_timeout=2.0)

        # 安全访问只实现了 level 1/2，level 0x05 应被拒
        raw = transport.process_request(bytes([SID.SECURITY_ACCESS, 0x05]))
        resp = NegativeResponse.from_bytes(raw)
        self.assertEqual(resp.nrc, NRC.SUBFUNCTION_NOT_SUPPORTED)
        self.assertIsNone(thread.error)


# ---------------------------------------------------------------------------
# 第 3 层：python-can virtual 接口（真实栈）
# ---------------------------------------------------------------------------
@unittest.skipUnless(HAS_PYTHON_CAN, "python-can not installed")
class TestUdsOverVirtualCan(unittest.TestCase):
    """走 python-can 的 virtual 总线，验证 CanBusReaderLink 适配层接得对

    virtual 接口按 channel 名组成总线：同名 channel 的两个 Bus 互相可见，
    所以 tester 与 ECU 必须用**同一个** channel。channel 名带类级自增序号，
    避免用例之间串帧。
    """

    _seq = 0

    def setUp(self):
        from src.can_capture.can_bus_reader import CANBusReader

        TestUdsOverVirtualCan._seq += 1
        channel = f"vhm_uds_{TestUdsOverVirtualCan._seq}"
        common = dict(
            interface="virtual",
            channel=channel,
            bitrate=500000,
            recv_timeout=0.05,
            # 真实 CAN 控制器不会把自己发的帧当 RX 收回来，这里保持一致；
            # 即使某些后端回灌，_pump/_receive 里的 rx_id 过滤也会挡掉
            receive_own_messages=False,
        )
        self.tester_reader = CANBusReader(**common)
        self.ecu_reader = CANBusReader(**common)
        self.tester_reader.open()
        self.ecu_reader.open()
        self.addCleanup(self.tester_reader.close)
        self.addCleanup(self.ecu_reader.close)

        self.transport = UdsCanTransport(
            CanBusReaderLink(self.tester_reader), TESTER_CFG, p2_timeout=3.0
        )
        self.client = UdsClient(self.transport)
        self.ecu_thread = EcuThread(
            CanBusReaderLink(self.ecu_reader), config=TESTER_CFG
        ).start()
        self.addCleanup(self.ecu_thread.stop)

    def test_single_frame_over_virtual_can(self):
        self.assertTrue(self.client.tester_present(), "虚拟总线上单帧应成功")
        self.assertEqual(wire_kinds(self.transport.last_trace, "rx"), ["SINGLE"])
        self.assertIsNone(self.ecu_thread.error)

    def test_multiframe_vin_over_virtual_can(self):
        vin = self.client.read_vin()
        self.assertIsInstance(vin, str)
        self.assertEqual(len(vin), 17)

        rx_kinds = wire_kinds(self.transport.last_trace, "rx")
        self.assertIn("FIRST", rx_kinds, f"VIN 响应应含首帧，实际 {rx_kinds}")
        self.assertIn("CONSECUTIVE", rx_kinds, f"VIN 响应应含连续帧，实际 {rx_kinds}")
        self.assertIsNone(self.ecu_thread.error)

    def test_security_access_over_virtual_can(self):
        seed = self.client.security_access_request_seed()
        self.assertIsInstance(seed, int)
        self.assertTrue(self.client.security_access_send_key(seed ^ 0xA5A5A5A5))
        self.assertIsNone(self.ecu_thread.error)

    def test_reader_stats_show_traffic(self):
        self.client.read_vin()
        stats = self.tester_reader.stats
        self.assertGreater(stats["frames_read"], 0, "诊断仪侧应收到过帧")
        self.assertEqual(stats["interface"], "virtual")
        self.assertEqual(stats["errors"], 0)

    def test_ecu_node_stats_over_virtual_can(self):
        self.client.tester_present()
        node = self.ecu_thread.node
        self.assertTrue(
            wait_for(lambda: node.stats["requests_handled"] >= 1),
            f"ECU 节点应处理过请求，实际 {node.stats}",
        )
        self.assertIsNone(self.ecu_thread.error)


if __name__ == "__main__":
    unittest.main(verbosity=2)
