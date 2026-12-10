"""
UDS over CAN —— ISO-TP 传输层与 CAN 链路的粘合

这一层把两件本来就各自成立的东西接起来：
  - src/uds_protocol/isotp.py 的纯协议状态机（分段/重组，不碰 I/O）
  - src/can_capture/can_bus_reader.py 的 CANBusReader（收发原始帧，不懂 UDS）

为什么要单独抽一个 CanLink ABC，而不是直接吃 CANBusReader：
  1. 测试。ISO-TP 的时序（等流控、STmin、序号回绕）不该依赖真硬件，
     更不该依赖 python-can 的 virtual 总线起两条对打的通道。
  2. 解耦。uds_protocol 不应该反向 import can_capture —— 诊断协议是纯逻辑，
     CAN 只是它的一种承载方式（还有 DoIP、K-Line）。一旦 uds_protocol 依赖了
     can_capture，将来想单独用 UDS 就得连 python-can 一起装。
     所以 CanLink 的接口刻意用 (arb_id, data, is_extended) 元组而不是 CANFrame。
  3. 换硬件。CANBusReaderLink 只是 CANBusReader 的一层薄适配；
     用 cantact、socketcan 模拟器或者别的库，实现同一个 CanLink 即可。

角色区分（这点很容易搞混）：
  - UdsCanTransport 是**诊断仪侧**：主动发请求、等响应。
    它实现 `process_request(raw) -> bytes`，与 EcuSimulator.process_request
    签名完全一致，所以能直接塞给 UdsClient —— UdsClient 的 docstring 里
    那句「实际项目中替换为 CAN/DoIP 传输层」说的就是这个。
  - UdsEcuCanNode 是**ECU 侧**：被动收请求、调 ECU 逻辑、回响应。
    它的 serve() 是单线程轮询，够 demo 和台架用；真 ECU 会跑在 AUTOSAR
    的 BSW 里，这里只求把协议流程走通。

已知限制（刻意不做，做全了就不是教学项目了）：
  - 不支持功能寻址（0x7DF）。ISO 15765-2 允许 FF 用功能寻址广播，
    但那样一个请求会收到多个 ECU 的响应，需要仲裁；这里只处理物理寻址。
  - 不做 N_As/N_Ar 重传（CAN 帧发失败就重发）。CANBusReader.send() 已经
    把失败转成异常，由调用方决定要不要重试。
  - 单线程。同一时刻只跑一个未完成的请求，符合 UDS 的语义。
"""

from __future__ import annotations

import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import Any

from .constants import SID
from .ecu_simulator import EcuSimulator
from .isotp import (
    IsoTp,
    IsoTpConfig,
    IsoTpError,
    IsoTpTimeoutError,
)

__all__ = [
    "CanLink",
    "CanBusReaderLink",
    "UdsCanTransport",
    "UdsEcuCanNode",
]


# --------------------------------------------------------------------------
# 链路抽象
# --------------------------------------------------------------------------


class CanLink(ABC):
    """发送/接收一帧 CAN 报文所需的最小接口

    刻意不用 can_capture.base.CANFrame 当返回值，理由见模块 docstring 第 2 条。
    """

    @abstractmethod
    def send_frame(self, arb_id: int, data: bytes, is_extended: bool = False) -> None:
        """发一帧。失败应抛异常，不要静默丢弃。"""

    @abstractmethod
    def recv_frame(self, timeout: float) -> tuple[int, bytes, bool] | None:
        """收一帧，返回 (arbitration_id, data, is_extended)；超时返回 None"""

    def drain(self, timeout: float = 0.0) -> None:
        """清空积压的帧。默认实现就是反复 recv 到超时为止。"""
        while self.recv_frame(timeout) is not None:
            pass


class CanBusReaderLink(CanLink):
    """把 CANBusReader 适配成 CanLink

    典型用法（诊断仪侧）：

        reader = CANBusReader(interface="slcan", channel="COM3", bitrate=500000)
        link = CanBusReaderLink(reader)
        client = UdsClient(UdsCanTransport(link))
        client.switch_session(SESSION_TYPE.EXTENDED)

    CANBusReader 的 duration / recv_timeout 仍然有效：duration 到点后
    recv_frame() 会开始返回 None，UdsCanTransport 随即按超时处理。
    """

    def __init__(self, reader: Any):
        self.reader = reader

    def send_frame(self, arb_id: int, data: bytes, is_extended: bool = False) -> None:
        self.reader.send(arb_id, data, is_extended=is_extended)

    def recv_frame(self, timeout: float) -> tuple[int, bytes, bool] | None:
        frame = self.reader.recv(timeout=timeout)
        if frame is None:
            return None
        return frame.frame_id, frame.data, frame.is_extended

    def open(self) -> None:
        self.reader.open()

    def close(self) -> None:
        self.reader.close()


# --------------------------------------------------------------------------
# 诊断仪侧
# --------------------------------------------------------------------------


class UdsCanTransport:
    """诊断仪侧的 UDS over CAN 传输层

    实现 `process_request(raw: bytes) -> bytes`，与 EcuSimulator.process_request
    同签名，因此可以直接当 UdsClient 的 transport：

        UdsClient(UdsCanTransport(link))          # 走真实 CAN
        UdsClient(EcuSimulator())                 # 走进程内模拟

    一次 process_request 的完整线上过程（以读 VIN 这种长响应为例）：

        tester  --FF (总长, 前 6 字节)-->   ECU
        tester  <--FC (CTS, BS, STmin)--    ECU
        tester  --CF sn=1 ... sn=N------>   ECU      (可能分多个 BS 窗口)
        tester  <--SF 或 FF+FC+CF---------  ECU      (响应，方向相反)

    注意 FC 是**双向**的：我方分段发请求时要等对方的 FC，
    对方分段回响应时也要等我方的 FC。两件事都在 _pump 里处理。

    Args:
        link: CanLink 实现
        config: ISO-TP 配置（tx_id/rx_id/BS/STmin/超时）。None 用默认 0x7E0/0x7E8
        p2_timeout: 等完整响应的总超时（秒）。ISO 14229 的 P2_Server_Max 默认 50ms，
            但那是 ECU 开始回响应的时间；分段传输加上 STmin 会远超它，
            所以这里给的是"整条报文收完"的预算，默认放宽到 5s。
        send_own_fc: 收到对端 FF 后是否自动回流控帧。诊断仪侧必须为 True；
            ECU 侧的 UdsEcuCanNode 用它自己的实例，同样为 True。
    """

    def __init__(
        self,
        link: CanLink,
        config: IsoTpConfig | None = None,
        p2_timeout: float = 5.0,
        send_own_fc: bool = True,
    ):
        self.link = link
        self.config = config or IsoTpConfig()
        self.p2_timeout = p2_timeout
        self.send_own_fc = send_own_fc
        self.tp = IsoTp(self.config)
        self._stats: dict[str, int] = {
            "requests": 0,
            "responses": 0,
            "timeouts": 0,
            "pending_received": 0,
        }
        # 上一次事务里收发的帧，供 demo 打印和测试断言用；只存元信息不存对象
        self._last_trace: list[dict[str, Any]] = []

    # -- 对外主入口 -------------------------------------------------------

    def process_request(self, raw: bytes) -> bytes:
        """发一条 UDS 请求报文，阻塞到收完整响应

        与 EcuSimulator.process_request 签名一致，可以直接替换。

        Args:
            raw: 完整的请求报文字节，例如 bytes([0x22, 0xF1, 0x90])

        Returns:
            完整的响应报文字节

        Raises:
            IsoTpTimeoutError: p2_timeout 内没收到完整响应
            IsoTpProtocolError: 对端发了违反 ISO 15765-2 的帧
        """
        self.tp.reset()
        self._last_trace = []
        self._stats["requests"] += 1

        # 清掉上一轮可能残留的帧（比如上次超时后对端才慢吞吞发完的 CF），
        # 否则会把旧数据当成这次的响应
        self.link.drain(timeout=0.0)

        first = self.tp.start_send(raw)
        self._send(first, "SF/FF")

        deadline = time.monotonic() + self.p2_timeout
        response: bytes | None = None

        while response is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._stats["timeouts"] += 1
                raise IsoTpTimeoutError(
                    f"{self.p2_timeout}s 内没有收到完整 UDS 响应"
                    f"（tx=0x{self.config.tx_id:03X} rx=0x{self.config.rx_id:03X}）"
                )
            response = self._pump(min(remaining, 0.05))

        self._stats["responses"] += 1
        return response

    # -- 内部收发 ---------------------------------------------------------

    def _send(self, data: bytes, kind: str) -> None:
        self.link.send_frame(self.config.tx_id, data, self.config.is_extended)
        self._last_trace.append(
            {
                "dir": "tx",
                "kind": kind,
                "arb_id": self.config.tx_id,
                "data": data.hex(" ").upper(),
                "len": len(data),
            }
        )

    def _flush_consecutive(self) -> None:
        """把当前流控窗口内能发的 CF 全发出去，每帧之间遵守 STmin"""
        for frame in self.tp.pending_consecutive_frames():
            self._send(frame, "CF")
            st_min = self.tp.st_min_seconds
            if st_min > 0:
                time.sleep(st_min)

    def _pump(self, timeout: float) -> bytes | None:
        """收一帧并推进状态机，返回重组好的响应或 None

        同时承担三件事：
          1. 我方还在分段发请求 → 把收到的 FC 交给 tp，然后继续发 CF
          2. 对方在分段回响应 → 把收到的 FF/CF 交给 tp，必要时回 FC
          3. 对方回了 0x78 (RESPONSE_PENDING) → 延长等待预算

        Returns:
            完整响应报文；本轮没凑齐则 None
        """
        got = self.link.recv_frame(timeout)
        if got is None:
            return None

        arb_id, data, is_extended = got
        if not data:
            return None
        # 总线上可能还有别的 ECU / 别的诊断仪的流量，不是发给我们的直接丢
        if arb_id != self.config.rx_id or is_extended != self.config.is_extended:
            return None

        self._last_trace.append(
            {
                "dir": "rx",
                "kind": "?",
                "arb_id": arb_id,
                "data": data.hex(" ").upper(),
                "len": len(data),
            }
        )

        frame_type = data[0] >> 4

        # 情况 1：流控帧。只有我方还在分段发请求时才该收到它
        if frame_type == 0x3:
            if self.tp.send_complete:
                # 我方已经发完还收到 FC，说明对端状态机乱了。丢掉比崩掉好
                return None
            proceed = self.tp.handle_flow_control(data)
            if proceed:
                self._flush_consecutive()
            # WAIT 状态则原地继续等下一个 FC，deadline 不变
            return None

        # 情况 2/3：数据帧（SF / FF / CF），交给接收侧
        payload = self.tp.feed(data)

        # 收到 FF 说明对方要分段回响应，必须回流控，否则对方会一直等
        pending_fc = self.tp.take_flow_control()
        if pending_fc is not None and self.send_own_fc:
            self._send(pending_fc, "FC")

        if payload is None:
            return None

        # 0x78 RequestCorrectlyReceived-ResponsePending：ECU 还没算完，
        # 让我们继续等。按 ISO 14229 每收到一次就把 P2* 预算重置一遍。
        if self._is_response_pending(payload):
            self._stats["pending_received"] += 1
            return None

        return payload

    @staticmethod
    def _is_response_pending(payload: bytes) -> bool:
        """判断是不是 7F <sid> 78 这种"再等等"的否定响应"""
        if len(payload) < 3 or payload[0] != 0x7F:
            return False
        from .constants import NRC  # 局部 import 只为可读性，无循环风险

        return payload[2] == NRC.RESPONSE_PENDING

    # -- 诊断辅助 ---------------------------------------------------------

    @property
    def stats(self) -> dict[str, int]:
        return self._stats.copy()

    @property
    def last_trace(self) -> list[dict[str, Any]]:
        """上一次 process_request 的逐帧记录，给 demo 打印用"""
        return list(self._last_trace)

    def __repr__(self) -> str:
        return (
            f"UdsCanTransport(tx=0x{self.config.tx_id:03X}, "
            f"rx=0x{self.config.rx_id:03X}, "
            f"p2_timeout={self.p2_timeout}s, "
            f"requests={self._stats['requests']})"
        )


# --------------------------------------------------------------------------
# ECU 侧
# --------------------------------------------------------------------------


class UdsEcuCanNode:
    """ECU 侧的 UDS over CAN 节点

    把 CANBusReaderLink 收到的请求喂给 EcuSimulator，再把响应发回去。
    与 UdsCanTransport 用的是同一套 IsoTp，但 tx_id / rx_id 要互换
    （ECU 的发送 ID 是诊断仪的接收 ID），所以构造时用 config.swapped()。

    典型用法：

        reader = CANBusReader(interface="virtual", channel="vhm_ecu",
                              receive_own_messages=True)
        node = UdsEcuCanNode(CanBusReaderLink(reader), EcuSimulator())
        node.serve(duration=30)          # 或者 stop_event 控制

    Args:
        link: CanLink 实现
        ecu: 任何实现了 `process_request(raw: bytes) -> bytes` 的对象，
            默认是 EcuSimulator。用 Protocol 而不是写死类型，方便接真 ECU 桩。
        config: **诊断仪侧**的配置；ECU 侧会自动 swapped()。
            传 None 则用 IsoTpConfig() 默认值再 swap。
        poll_interval: 空闲时的轮询间隔（秒）
    """

    def __init__(
        self,
        link: CanLink,
        ecu: Any = None,
        config: IsoTpConfig | None = None,
        poll_interval: float = 0.01,
    ):
        self.link = link
        self.ecu: EcuSimulator = ecu if ecu is not None else EcuSimulator()
        # 诊断仪 tx=0x7E0 rx=0x7E8 → ECU tx=0x7E8 rx=0x7E0
        self.config = (config or IsoTpConfig()).swapped()
        self.poll_interval = poll_interval
        self.tp = IsoTp(self.config)
        self._running = False
        self._requests_handled = 0
        self._errors = 0
        self._last_error: str | None = None
        # 每次事务的回调，demo 用它打印线上过程
        self.on_frame: Callable[[str, int, bytes], None] | None = None

    def handle_one(self, timeout: float | None = None) -> bool:
        """处理一条请求-响应事务

        Returns:
            True 表示处理了一条完整请求；
            False 表示超时没等到请求，或收到畸形帧被丢弃（两者都不该中断 serve）
        """
        try:
            request = self._receive(
                timeout if timeout is not None else self.poll_interval
            )
        except IsoTpError as exc:
            # 对端发来畸形帧：长度字段自相矛盾、连续帧序号跳变、单帧塞不下等等。
            # 真实总线上这属于常态（噪声、别的诊断仪、恶意注入），节点必须扛住
            # 并继续服务下一条请求——绝不能让服务线程就此退出。
            # 复位 IsoTp 状态机，丢掉这次收了一半的报文。
            self._errors += 1
            self._last_error = f"{type(exc).__name__}: {exc}"
            self.tp.reset()
            return False

        if request is None:
            return False

        try:
            response = self.ecu.process_request(request)
        except Exception as exc:  # noqa: BLE001
            # ECU 逻辑炸了不该让节点整个退出；记下来，回一个 GENERAL_REJECT
            self._errors += 1
            self._last_error = f"{type(exc).__name__}: {exc}"
            from .constants import NRC
            from .message import NegativeResponse

            sid = request[0] if request else SID.TESTER_PRESENT
            response = NegativeResponse(
                rejected_service_id=sid, nrc=NRC.GENERAL_REJECT.value
            ).to_bytes()

        self._send_response(response)
        self._requests_handled += 1
        return True

    def serve(
        self,
        duration: float | None = None,
        stop_event: threading.Event | None = None,
    ) -> int:
        """循环处理请求，直到 duration 到点或 stop_event 被置位

        Args:
            duration: 最多跑多少秒；None 表示一直跑到 stop_event
            stop_event: 外部停止信号，Streamlit 的停止按钮可以直接传进来

        Returns:
            本次 serve 处理掉的请求数
        """
        handled_before = self._requests_handled
        self._running = True
        deadline = None if duration is None else time.monotonic() + duration

        while self._running:
            if stop_event is not None and stop_event.is_set():
                break
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                poll = min(self.poll_interval, remaining)
            else:
                poll = self.poll_interval
            try:
                self.handle_one(poll)
            except IsoTpError as exc:
                # handle_one 已经吃掉了收帧侧的协议错误；能走到这里的通常是
                # _send_response 阶段出的问题（请求收到一半对方断了、响应超过
                # 12 位长度上限等）。记一笔、复位状态机，继续服务下一个。
                self._errors += 1
                self._last_error = f"{type(exc).__name__}: {exc}"
                self.tp.reset()

        self._running = False
        return self._requests_handled - handled_before

    def stop(self) -> None:
        """请求 serve() 退出。可从别的线程安全调用。"""
        self._running = False

    # -- 内部收发 ---------------------------------------------------------

    def _receive(self, timeout: float) -> bytes | None:
        """收一条完整请求。中途的分段/流控全在这里处理掉。"""
        self.tp.reset()
        deadline = time.monotonic() + timeout

        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None

            got = self.link.recv_frame(min(remaining, 0.05))
            if got is None:
                continue

            arb_id, data, is_extended = got
            if not data:
                continue
            if arb_id != self.config.rx_id or is_extended != self.config.is_extended:
                continue  # 不是发给这个 ECU 的
            if self.on_frame is not None:
                self.on_frame("rx", arb_id, data)

            # ECU 侧正常不会收到 FC（它从不主动分段发请求），
            # 但诊断仪可能用功能寻址发多帧，这时 FC 是我们自己发的回环，丢掉
            if data[0] >> 4 == 0x3:
                continue

            payload = self.tp.feed(data)

            pending_fc = self.tp.take_flow_control()
            if pending_fc is not None:
                self.link.send_frame(
                    self.config.tx_id, pending_fc, self.config.is_extended
                )
                if self.on_frame is not None:
                    self.on_frame("tx", self.config.tx_id, pending_fc)

            if payload is not None:
                return payload

    def _send_response(self, raw: bytes) -> None:
        """把响应分段发出去，期间自己处理诊断仪回过来的流控帧"""
        first = self.tp.start_send(raw)
        self.link.send_frame(self.config.tx_id, first, self.config.is_extended)
        if self.on_frame is not None:
            self.on_frame("tx", self.config.tx_id, first)

        # 单帧就到此为止
        if self.tp.send_complete:
            return

        # 多帧：等诊断仪的 FC，然后按窗口把 CF 发完
        deadline = time.monotonic() + self.tp.config.n_bs_timeout * 4
        while not self.tp.send_complete:
            if time.monotonic() > deadline:
                self._errors += 1
                self._last_error = "等诊断仪流控帧超时，响应未发完"
                return
            got = self.link.recv_frame(0.05)
            if got is None:
                continue
            arb_id, data, _ = got
            if arb_id != self.config.rx_id or not data or data[0] >> 4 != 0x3:
                continue
            if self.on_frame is not None:
                self.on_frame("rx", arb_id, data)
            if not self.tp.handle_flow_control(data):
                continue  # WAIT，接着等
            for frame in self.tp.pending_consecutive_frames():
                self.link.send_frame(self.config.tx_id, frame, self.config.is_extended)
                if self.on_frame is not None:
                    self.on_frame("tx", self.config.tx_id, frame)
                st_min = self.tp.st_min_seconds
                if st_min > 0:
                    time.sleep(st_min)

    # -- 诊断辅助 ---------------------------------------------------------

    @property
    def stats(self) -> dict[str, Any]:
        return {
            "tx_id": self.config.tx_id,
            "rx_id": self.config.rx_id,
            "requests_handled": self._requests_handled,
            "errors": self._errors,
            "last_error": self._last_error,
            "running": self._running,
        }

    def __repr__(self) -> str:
        return (
            f"UdsEcuCanNode(tx=0x{self.config.tx_id:03X}, "
            f"rx=0x{self.config.rx_id:03X}, "
            f"handled={self._requests_handled}, errors={self._errors})"
        )
