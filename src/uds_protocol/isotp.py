"""ISO 15765-2 (ISO-TP) 传输层：分段与重组

UDS 报文经常超过一帧 CAN 的载荷上限——经典 CAN 一帧只有 8 字节，去掉 1 字节
协议控制信息(PCI)后单帧最多装 7 字节，而一条 ReadDTCInformation 的正响应轻松
超过几十字节。ISO-TP 就是负责把长报文切开、再在对端拼回来的那一层。

四种帧型（PCI 的高 4 位即帧型）：

    SF  Single Frame    0x0L                     载荷 ≤7 字节，一帧发完
    FF  First Frame     0x1H 0xLL                多帧的首帧，带 12 位总长度
    CF  Consecutive     0x2N                     后续帧，N 是 0..15 循环的序号
    FC  Flow Control    0x3S 0xBS 0xSTmin        接收方的流控：S=状态 BS=块大小

一次 20 字节的发送在总线上长这样：

    Tester → ECU   FF  [0x10,0x14, d0..d5]        总长 20，本帧带 6 字节
    ECU → Tester   FC  [0x30,0x00,0x00]           CTS，BS=0 表示后续不用再等流控
    Tester → ECU   CF  [0x21, d6..d12]            序号 1
    Tester → ECU   CF  [0x22, d13..d19]           序号 2，收尾

本模块**只做纯字节逻辑，不碰 CAN**：既收不发、不 import python-can、不 sleep。
收发与超时由 can_transport.py 驱动，这样协议状态机可以在没有硬件、甚至没有
python-can 的环境下被完整测试。

参考: ISO 15765-2:2016 §8（数据帧）、§9（流控）、§10（时序参数 N_Bs/N_Cr）
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from typing import Any

# 经典 CAN 一帧 8 字节；CAN-FD 最多 64 字节，改 max_frame_len 即可
CAN_CLASSIC_DLC = 8
CANFD_MAX_DLC = 64

# FF 里的长度字段是 12 位（PCI 低 4 位 + 第二字节），所以单条报文上限 4095。
# 超过要用 ISO 15765-2:2016 的 32 位转义长度（FF 前两字节为 0x10 0x00，
# 长度放在第 3-6 字节），本项目未实现，遇到会明确报错而不是静默截断。
MAX_12BIT_PAYLOAD = 0x0FFF

# SF 的 PCI 低 4 位只能表达 0-15，载荷超过 15 字节（只可能发生在 CAN-FD 上）
# 必须改用「首字节 0x00 + 第二字节存长度」的转义形态，见 ISO 15765-2:2016 §8.1
SF_DL_ESCAPE_LIMIT = 0x0F

# 流控状态（FC 第一字节低 4 位）
FLOW_STATUS_CTS = 0x00        # Continue To Send：可以继续发
FLOW_STATUS_WAIT = 0x01       # Wait：接收方还没准备好，稍后会给新的 FC
FLOW_STATUS_OVERFLOW = 0x02   # Overflow：报文太长接收方装不下，中止本次传输


class IsoTpFrameType(IntEnum):
    """ISO-TP 帧型，即 PCI 第一字节的高 4 位"""

    SINGLE = 0x0
    FIRST = 0x1
    CONSECUTIVE = 0x2
    FLOW_CONTROL = 0x3


class IsoTpError(Exception):
    """ISO-TP 层错误基类"""


class IsoTpProtocolError(IsoTpError):
    """对端违反了 ISO 15765-2，例如序号错乱、流控溢出、长度自相矛盾"""


class IsoTpTimeoutError(IsoTpError):
    """等待流控(FC)或后续帧(CF)超时，对应标准的 N_Bs / N_Cr 超时"""


@dataclass(slots=True)
class IsoTpConfig:
    """ISO-TP 链路配置

    一对 tx_id/rx_id 唯一确定一条单向逻辑通道。Tester 与 ECU 各自持有一份
    配置，两者的 tx/rx 正好互换——OBD-II 的惯例是 Tester 用 0x7E0 发、
    ECU 用 0x7E8 回（功能寻址请求则发 0x7DF）。

    Attributes:
        tx_id: 本端发送用的 CAN 仲裁ID
        rx_id: 本端接收用的 CAN 仲裁ID，不匹配的帧一律忽略
        is_extended: True 表示用 29 位扩展ID
        max_frame_len: 单帧字节数，经典 CAN 为 8，CAN-FD 可设 64
        block_size: 本端作为接收方时，在 FC 里告知对端「一次连发几帧再等我」；
            0 表示不限，让对端一口气发完（最常用，也最省事）
        st_min_raw: 本端作为接收方时写进 FC 的最小帧间隔原始字节，
            0x00-0x7F 表示 0-127ms，0xF1-0xF9 表示 100-900µs
        padding: 不足 max_frame_len 时用什么字节补齐；None 表示不补齐。
            量产车普遍要求补齐（很多 ECU 会校验 DLC 恒为 8），默认补 0x00
        n_bs_timeout: 发出 FF 后等 FC 的超时秒数（标准里的 N_Bs）
        n_cr_timeout: 收到 FF/CF 后等下一帧的超时秒数（标准里的 N_Cr）
    """

    tx_id: int = 0x7E0
    rx_id: int = 0x7E8
    is_extended: bool = False
    max_frame_len: int = CAN_CLASSIC_DLC
    block_size: int = 0
    st_min_raw: int = 0x00
    padding: int | None = 0x00
    n_bs_timeout: float = 1.0
    n_cr_timeout: float = 1.0

    def __post_init__(self) -> None:
        if self.max_frame_len < 3:
            # 至少要装得下 FF 的 2 字节 PCI + 1 字节载荷，否则多帧永远发不完
            raise ValueError(f"max_frame_len 至少为 3，收到 {self.max_frame_len}")
        if self.padding is not None and not 0 <= self.padding <= 0xFF:
            raise ValueError(f"padding 必须是 0-255 或 None，收到 {self.padding!r}")

    @property
    def single_frame_capacity(self) -> int:
        """单帧最多能装多少载荷

        单帧有两种 PCI 形态，容量取两者中更大的那个：
          - 1 字节 PCI `0x0L`：L 只有 4 位，载荷最多 15 字节，且受帧长限制
          - 2 字节 PCI `0x00 + LL`：ISO 15765-2:2016 给 CAN-FD 的转义形态，
            载荷 >15 字节时必须用它，容量是帧长减 2
        经典 CAN(8 字节) 走第一种，容量 7；CAN-FD(64 字节) 走第二种，容量 62。
        """
        one_byte_pci = min(SF_DL_ESCAPE_LIMIT, self.max_frame_len - 1)
        two_byte_pci = self.max_frame_len - 2
        if two_byte_pci > one_byte_pci and two_byte_pci > SF_DL_ESCAPE_LIMIT:
            return two_byte_pci
        return one_byte_pci

    @property
    def first_frame_capacity(self) -> int:
        """首帧能装多少载荷（扣掉 2 字节 PCI）"""
        return self.max_frame_len - 2

    @property
    def consecutive_frame_capacity(self) -> int:
        """后续帧能装多少载荷（扣掉 1 字节 PCI）"""
        return self.max_frame_len - 1

    def swapped(self) -> IsoTpConfig:
        """返回 tx/rx 互换的配置，用于构造链路对端（ECU 侧）"""
        return IsoTpConfig(
            tx_id=self.rx_id,
            rx_id=self.tx_id,
            is_extended=self.is_extended,
            max_frame_len=self.max_frame_len,
            block_size=self.block_size,
            st_min_raw=self.st_min_raw,
            padding=self.padding,
            n_bs_timeout=self.n_bs_timeout,
            n_cr_timeout=self.n_cr_timeout,
        )


class IsoTp:
    """ISO 15765-2 分段/重组状态机（纯逻辑，不做任何 I/O）

    用法（发送侧）::

        tp = IsoTp(IsoTpConfig(tx_id=0x7E0, rx_id=0x7E8))
        first = tp.start_send(payload)      # 得到第一帧（SF 或 FF）的数据域
        bus.send(0x7E0, first)
        # 若是多帧，收到对端 FC 后：
        tp.handle_flow_control(fc_data)
        for cf in tp.pending_consecutive_frames():
            bus.send(0x7E0, cf)

    用法（接收侧）::

        payload = tp.feed(frame_data)       # 未收全时为 None
        fc = tp.take_flow_control()         # 若需要回流控，这里拿到 FC 数据域
        if payload is not None:
            ...                             # 重组完成
    """

    def __init__(self, config: IsoTpConfig | None = None) -> None:
        self.config = config or IsoTpConfig()

        # ── 发送侧状态 ──
        self._tx_payload = b""
        self._tx_offset = 0        # 已经放进帧里的字节数
        self._tx_sn = 0            # 下一个 CF 该用的序号（1..15 循环）
        self._tx_active = False    # 是否正处于多帧发送中
        self._tx_awaiting_fc = False
        self._tx_bs_remaining = 0  # 当前流控窗口还允许连发几帧
        self._tx_st_min_raw = 0    # 对端最近一次 FC 里要求的帧间隔

        # ── 接收侧状态 ──
        self._rx_buffer = bytearray()
        self._rx_total = 0
        self._rx_sn = 0            # 期望的下一个 CF 序号
        self._rx_active = False
        self._rx_fc_pending: bytes | None = None
        self._rx_cf_in_block = 0   # 当前流控块里已收到几帧 CF（block_size>0 时用）

        self._stats: dict[str, int] = {
            "sf_sent": 0, "ff_sent": 0, "cf_sent": 0, "fc_sent": 0,
            "sf_received": 0, "cf_received": 0, "fc_received": 0,
            "fc_wait": 0, "aborted": 0,
        }

    # ------------------------------------------------------------------
    # 通用
    # ------------------------------------------------------------------

    @staticmethod
    def frame_type(frame: bytes) -> IsoTpFrameType:
        """取一帧数据域的帧型"""
        if not frame:
            raise IsoTpProtocolError("空帧无法判定 ISO-TP 帧型")
        try:
            return IsoTpFrameType(frame[0] >> 4)
        except ValueError:
            raise IsoTpProtocolError(
                f"未知的 ISO-TP 帧型 0x{frame[0] >> 4:X}（首字节 0x{frame[0]:02X}）"
            ) from None

    @staticmethod
    def st_min_to_seconds(raw: int) -> float:
        """把 FC 里的 STmin 原始字节换算成秒

        0x00-0x7F → 0-127ms；0xF1-0xF9 → 100-900µs；
        其余是保留值，按标准应当忽略，这里保守地当成最大的 127ms 处理，
        宁可发慢一点也不要因为误解保留值而超速刷屏。
        """
        if raw <= 0x7F:
            return raw / 1000.0
        if 0xF1 <= raw <= 0xF9:
            return (raw - 0xF0) * 0.0001
        return 0.127

    @property
    def st_min_seconds(self) -> float:
        """对端最近一次流控要求的帧间隔（秒），发 CF 时应当遵守"""
        return self.st_min_to_seconds(self._tx_st_min_raw)

    @property
    def stats(self) -> dict[str, int]:
        return dict(self._stats)

    def reset(self) -> None:
        """清空收发状态，开始一次全新的交换

        上一轮超时残留的半截报文如果不清掉，会污染下一轮的重组长度和序号。
        """
        self._tx_payload = b""
        self._tx_offset = 0
        self._tx_sn = 0
        self._tx_active = False
        self._tx_awaiting_fc = False
        self._tx_bs_remaining = 0
        self._tx_st_min_raw = 0
        self._rx_buffer = bytearray()
        self._rx_total = 0
        self._rx_sn = 0
        self._rx_active = False
        self._rx_fc_pending = None
        self._rx_cf_in_block = 0

    # ------------------------------------------------------------------
    # 发送侧
    # ------------------------------------------------------------------

    @property
    def send_complete(self) -> bool:
        """当前（若有）发送是否已全部交出去"""
        return not self._tx_active

    @property
    def awaiting_flow_control(self) -> bool:
        """是否卡在等对端 FC 的状态"""
        return self._tx_awaiting_fc

    def _pad(self, data: bytes) -> bytes:
        """按配置把帧补齐到 max_frame_len"""
        pad = self.config.padding
        width = self.config.max_frame_len
        if pad is None or len(data) >= width:
            return data
        return data + bytes([pad]) * (width - len(data))

    def start_send(self, payload: bytes) -> bytes:
        """开始一次发送，返回**第一帧**的数据域（SF 或 FF）

        Args:
            payload: 完整的 UDS 报文字节

        Returns:
            第一帧的数据域，调用方负责发到 config.tx_id 上

        Raises:
            IsoTpProtocolError: payload 为空，或超过 12 位长度字段能表达的上限
        """
        if not payload:
            raise IsoTpProtocolError("ISO-TP 载荷不能为空")
        total = len(payload)

        sf_cap = self.config.single_frame_capacity
        if total <= sf_cap:
            self._tx_active = False
            self._tx_awaiting_fc = False
            self._stats["sf_sent"] += 1
            if total <= SF_DL_ESCAPE_LIMIT:
                # 常规单帧：PCI 低 4 位就是长度
                return self._pad(bytes([total]) + payload)
            # CAN-FD 转义单帧：首字节 0x00 表示「长度在下一字节」
            return self._pad(bytes([0x00, total]) + payload)

        if total > MAX_12BIT_PAYLOAD:
            self._stats["aborted"] += 1
            raise IsoTpProtocolError(
                f"载荷 {total} 字节超过 ISO-TP 12 位长度字段上限 {MAX_12BIT_PAYLOAD}；"
                f"更长报文需要 ISO 15765-2:2016 的 32 位转义长度，本项目未实现"
            )

        ff_cap = self.config.first_frame_capacity
        self._tx_payload = payload
        self._tx_offset = ff_cap
        self._tx_sn = 1
        self._tx_active = True
        self._tx_awaiting_fc = True
        self._tx_bs_remaining = 0
        self._stats["ff_sent"] += 1
        pci = bytes([0x10 | ((total >> 8) & 0x0F), total & 0xFF])
        return self._pad(pci + payload[:ff_cap])

    def handle_flow_control(self, frame: bytes) -> bool:
        """处理收到的 FC 帧

        Args:
            frame: FC 帧的数据域（首字节应为 0x3S）

        Returns:
            True 表示可以继续发（CTS）；False 表示对端要求等待（WAIT），
            调用方应当重启 N_Bs 计时并继续等下一个 FC

        Raises:
            IsoTpProtocolError: 帧型不是 FC，或对端报了 OVERFLOW
        """
        if self.frame_type(frame) is not IsoTpFrameType.FLOW_CONTROL:
            raise IsoTpProtocolError(
                f"期望流控帧(FC)，实际收到帧型 0x{frame[0] >> 4:X}"
            )
        self._stats["fc_received"] += 1

        status = frame[0] & 0x0F
        if status == FLOW_STATUS_OVERFLOW:
            self._tx_active = False
            self._tx_awaiting_fc = False
            self._stats["aborted"] += 1
            raise IsoTpProtocolError(
                "对端流控报 Overflow：接收缓冲区装不下这条报文，本次传输中止"
            )
        if status == FLOW_STATUS_WAIT:
            self._stats["fc_wait"] += 1
            # 保持 awaiting_fc，等下一个 FC；N_Bs 计时由调用方重启
            return False
        if status != FLOW_STATUS_CTS:
            raise IsoTpProtocolError(f"未知的流控状态 0x{status:X}（保留值）")

        if len(frame) < 3:
            raise IsoTpProtocolError(
                f"流控帧太短（{len(frame)} 字节），应至少含 PCI/BS/STmin 三字节"
            )

        block_size = frame[1]
        self._tx_st_min_raw = frame[2]
        self._tx_awaiting_fc = False
        # BS=0 表示「不用再等我，把剩下的全发完」；否则每发 BS 帧要再等一次 FC
        remaining_frames = self._remaining_frame_count()
        self._tx_bs_remaining = (
            remaining_frames if block_size == 0 else min(block_size, remaining_frames)
        )
        return True

    def _remaining_frame_count(self) -> int:
        """还剩几帧 CF 没发"""
        if not self._tx_active:
            return 0
        left = len(self._tx_payload) - self._tx_offset
        cap = self.config.consecutive_frame_capacity
        return (left + cap - 1) // cap

    def pending_consecutive_frames(self) -> list[bytes]:
        """返回当前流控窗口内可以立刻发出的 CF 数据域列表

        返回空列表有两种含义，用 awaiting_flow_control 区分：
          - 还在等 FC（不能发）
          - 已经发完了（send_complete 为 True）
        """
        if not self._tx_active or self._tx_awaiting_fc:
            return []

        out: list[bytes] = []
        cap = self.config.consecutive_frame_capacity
        payload = self._tx_payload

        while (
            self._tx_offset < len(payload)
            and self._tx_bs_remaining > 0
        ):
            chunk = payload[self._tx_offset : self._tx_offset + cap]
            pci = bytes([0x20 | (self._tx_sn & 0x0F)])
            out.append(self._pad(pci + chunk))
            self._tx_offset += len(chunk)
            self._tx_sn = (self._tx_sn + 1) & 0x0F  # 序号 15 之后回绕到 0
            self._tx_bs_remaining -= 1
            self._stats["cf_sent"] += 1

        if self._tx_offset >= len(payload):
            self._tx_active = False
            self._tx_awaiting_fc = False
        elif self._tx_bs_remaining <= 0:
            # 窗口用尽但还有数据，必须再等一个 FC
            self._tx_awaiting_fc = True

        return out

    # ------------------------------------------------------------------
    # 接收侧
    # ------------------------------------------------------------------

    @property
    def receive_in_progress(self) -> bool:
        """是否正处于多帧接收中"""
        return self._rx_active

    def feed(self, frame: bytes) -> bytes | None:
        """喂进一帧收到的数据域

        Args:
            frame: CAN 帧的数据域（调用方需自行确认仲裁ID是 config.rx_id）

        Returns:
            重组完成的完整载荷；还没收全时返回 None

        Raises:
            IsoTpProtocolError: 帧型非法、长度自相矛盾、CF 序号错乱，
                或收到 FC（FC 属于发送侧流程，应由 handle_flow_control 处理）
        """
        ftype = self.frame_type(frame)

        if ftype is IsoTpFrameType.SINGLE:
            return self._feed_single(frame)
        if ftype is IsoTpFrameType.FIRST:
            return self._feed_first(frame)
        if ftype is IsoTpFrameType.CONSECUTIVE:
            return self._feed_consecutive(frame)
        raise IsoTpProtocolError(
            "接收侧收到了流控帧(FC)；FC 属于发送流程，应交给 handle_flow_control()"
        )

    def _feed_single(self, frame: bytes) -> bytes | None:
        length = frame[0] & 0x0F
        pci_len = 1
        if length == 0:
            # CAN-FD 转义形态：首字节 0x00，真实长度放在第二字节
            if len(frame) < 2:
                raise IsoTpProtocolError(
                    "单帧首字节为 0x00（转义形态）但缺少第二字节的长度"
                )
            length = frame[1]
            pci_len = 2
            if length == 0:
                # UDS 报文不会为空，收到就当对端出错，比静默返回空字节安全
                raise IsoTpProtocolError("单帧长度为 0，UDS 报文不应为空")
            if length <= SF_DL_ESCAPE_LIMIT:
                raise IsoTpProtocolError(
                    f"单帧用转义形态却只声明 {length} 字节，"
                    f"≤{SF_DL_ESCAPE_LIMIT} 应当用 1 字节 PCI"
                )
        if length > self.config.single_frame_capacity:
            raise IsoTpProtocolError(
                f"单帧声明长度 {length} 超过本链路上限 "
                f"{self.config.single_frame_capacity}"
            )
        if len(frame) < pci_len + length:
            raise IsoTpProtocolError(
                f"单帧实际只有 {len(frame)} 字节，装不下声明的 {length} 字节载荷"
            )
        if self._rx_active:
            # 多帧收到一半插进来一个 SF，说明对端状态机乱了；丢掉半截重新开始
            self._rx_active = False
            self._rx_buffer = bytearray()
            self._rx_cf_in_block = 0
            self._stats["aborted"] += 1
        self._stats["sf_received"] += 1
        return bytes(frame[pci_len : pci_len + length])

    def _feed_first(self, frame: bytes) -> bytes | None:
        if len(frame) < 2:
            raise IsoTpProtocolError(f"首帧太短（{len(frame)} 字节），缺少长度低字节")
        total = ((frame[0] & 0x0F) << 8) | frame[1]
        sf_cap = self.config.single_frame_capacity
        if total <= sf_cap:
            raise IsoTpProtocolError(
                f"首帧声明总长 {total}，但这个长度本该用单帧发送"
            )
        if total > MAX_12BIT_PAYLOAD:
            raise IsoTpProtocolError(f"首帧长度字段异常：{total}")

        ff_cap = self.config.first_frame_capacity
        available = len(frame) - 2
        if available < ff_cap and available < total:
            raise IsoTpProtocolError(
                f"首帧只带了 {available} 字节载荷，少于本链路应有的 {ff_cap} 字节"
            )

        self._rx_buffer = bytearray(frame[2 : 2 + ff_cap])
        self._rx_total = total
        self._rx_sn = 1
        self._rx_active = True
        self._rx_cf_in_block = 0
        # 立刻准备一个 CTS 流控帧，让对端知道可以发后续帧了
        self._rx_fc_pending = self._build_flow_control(FLOW_STATUS_CTS)
        return None

    def _feed_consecutive(self, frame: bytes) -> bytes | None:
        if not self._rx_active:
            # 没收到 FF 就来 CF，通常是上一轮超时后的迟到帧，忽略比报错更稳
            self._stats["aborted"] += 1
            return None

        sn = frame[0] & 0x0F
        if sn != self._rx_sn:
            self._rx_active = False
            self._rx_buffer = bytearray()
            self._stats["aborted"] += 1
            raise IsoTpProtocolError(
                f"CF 序号错乱：期望 {self._rx_sn}，实际收到 {sn}（丢帧或对端故障）"
            )

        need = self._rx_total - len(self._rx_buffer)
        cap = self.config.consecutive_frame_capacity
        chunk = frame[1 : 1 + min(cap, need)]
        self._rx_buffer.extend(chunk)
        self._rx_sn = (self._rx_sn + 1) & 0x0F
        self._stats["cf_received"] += 1

        if len(self._rx_buffer) >= self._rx_total:
            payload = bytes(self._rx_buffer[: self._rx_total])
            self._rx_active = False
            self._rx_buffer = bytearray()
            return payload

        # 还没收全。若 block_size > 0，每收满一个块就要再回一个 CTS 流控帧
        if self.config.block_size > 0:
            self._rx_cf_in_block += 1
            if self._rx_cf_in_block >= self.config.block_size:
                self._rx_cf_in_block = 0
                self._rx_fc_pending = self._build_flow_control(FLOW_STATUS_CTS)
        return None

    def _build_flow_control(self, status: int) -> bytes:
        return self._pad(
            bytes([0x30 | (status & 0x0F), self.config.block_size & 0xFF,
                   self.config.st_min_raw & 0xFF])
        )

    def take_flow_control(self) -> bytes | None:
        """取出待发送的 FC 数据域（没有则返回 None）

        feed() 收到 FF 后会挂起一个 CTS 流控帧，调用方取出并发到 tx_id 上。
        单独用 take 而不是让 feed 直接返回，是因为一次 feed 只可能产出
        「重组完成的载荷」或「一个待发的流控帧」其中之一，混在一个返回值里
        会让调用方分不清 None 到底是哪种意思。
        """
        fc = self._rx_fc_pending
        self._rx_fc_pending = None
        if fc is not None:
            self._stats["fc_sent"] += 1
        return fc

    def abort_receive(self) -> None:
        """主动放弃当前半截的接收（例如上层超时）"""
        if self._rx_active:
            self._stats["aborted"] += 1
        self._rx_active = False
        self._rx_buffer = bytearray()
        self._rx_total = 0
        self._rx_sn = 0
        self._rx_fc_pending = None
        self._rx_cf_in_block = 0

    def __repr__(self) -> str:
        cfg = self.config
        state = "idle"
        if self._tx_active:
            state = "awaiting-fc" if self._tx_awaiting_fc else "sending"
        elif self._rx_active:
            state = "receiving"
        return (
            f"IsoTp(tx=0x{cfg.tx_id:X}, rx=0x{cfg.rx_id:X}, "
            f"dlc={cfg.max_frame_len}, state={state})"
        )


def segment_payload(payload: bytes, config: IsoTpConfig | None = None) -> list[bytes]:
    """一次性把载荷切成全部帧（**忽略流控**，仅用于测试与文档演示）

    真实发送必须等 FC，不能这么用——这里只是把「20 字节会变成哪几帧」
    摊开给人看/给断言用。

    Returns:
        帧数据域列表；单帧时长度为 1，多帧时为 [FF, CF...]（不含对端的 FC）
    """
    tp = IsoTp(config)
    frames = [tp.start_send(payload)]
    if tp.send_complete:
        return frames
    # 伪装一个 BS=0 的 CTS，让状态机把剩下的 CF 全吐出来
    tp.handle_flow_control(bytes([0x30, 0x00, 0x00]))
    frames.extend(tp.pending_consecutive_frames())
    return frames


def reassemble_frames(frames: list[bytes], config: IsoTpConfig | None = None) -> bytes:
    """segment_payload 的逆操作：把一串帧拼回载荷（仅用于测试与演示）"""
    tp = IsoTp(config)
    for frame in frames:
        payload = tp.feed(frame)
        if payload is not None:
            return payload
    raise IsoTpProtocolError("帧序列不完整，未能重组出载荷")


def describe_frame(frame: bytes) -> dict[str, Any]:
    """把一帧拆解成可读的字典，供 demo 脚本打印与测试断言"""
    ftype = IsoTp.frame_type(frame)
    info: dict[str, Any] = {
        "type": ftype.name,
        "raw": frame.hex(" ").upper(),
        "len": len(frame),
    }
    if ftype is IsoTpFrameType.SINGLE:
        length = frame[0] & 0x0F
        pci_len = 1
        if length == 0 and len(frame) >= 2:
            length = frame[1]  # CAN-FD 转义形态
            pci_len = 2
        info["payload_len"] = length
        info["escaped_pci"] = pci_len == 2
        info["payload"] = frame[pci_len : pci_len + length].hex(" ").upper()
    elif ftype is IsoTpFrameType.FIRST:
        info["total_len"] = ((frame[0] & 0x0F) << 8) | (frame[1] if len(frame) > 1 else 0)
    elif ftype is IsoTpFrameType.CONSECUTIVE:
        info["sequence_number"] = frame[0] & 0x0F
    else:
        status = frame[0] & 0x0F
        info["flow_status"] = {
            FLOW_STATUS_CTS: "CTS",
            FLOW_STATUS_WAIT: "WAIT",
            FLOW_STATUS_OVERFLOW: "OVERFLOW",
        }.get(status, f"RESERVED_0x{status:X}")
        if len(frame) >= 3:
            info["block_size"] = frame[1]
            info["st_min"] = frame[2]
            info["st_min_seconds"] = IsoTp.st_min_to_seconds(frame[2])
    return info
