"""CAN报文解码器

将原始CAN帧（bytes）根据DBC定义解码为物理值。
支持 Intel(小端 @1) / Motorola(大端 @0) 两种字节序、有符号/无符号信号提取。

这是整个系统的核心数据转换层：
  Raw CAN Frame → Bit Extraction → Signal Raw Value → Physical Value
"""

from __future__ import annotations

from dataclasses import dataclass

from .dbc_parser import DBCParser, SignalDef


@dataclass
class DecodedSignal:
    """单个信号的解码结果"""
    name: str
    raw_value: int
    physical_value: float
    unit: str
    timestamp: float


@dataclass
class DecodedFrame:
    """一帧CAN报文的完整解码结果"""
    frame_id: int
    message_name: str
    timestamp: float
    signals: dict[str, DecodedSignal]


class CANDecoder:
    """CAN报文实时解码器

    Usage:
        parser = DBCParser("j1939_powertrain.dbc")
        decoder = CANDecoder(parser)
        result = decoder.decode(frame_id=0x0CF00400, data=bytes([0x00, ...]), timestamp=1.234)
        print(result.signals["EngineSpeed"].physical_value)
    """

    def __init__(self, dbc_parser: DBCParser):
        self.parser = dbc_parser

    def decode(
        self,
        frame_id: int,
        data: bytes,
        timestamp: float = 0.0,
    ) -> DecodedFrame | None:
        """解码单帧CAN报文

        Args:
            frame_id: CAN仲裁ID (如 0x0CF00400)
            data: 报文数据域 (最多8字节 for classic CAN)
            timestamp: 接收时间戳 (秒)

        Returns:
            DecodedFrame if message defined in DBC, else None
        """
        msg_def = self.parser.get_message(frame_id)
        if msg_def is None:
            return None

        decoded_signals: dict[str, DecodedSignal] = {}

        for sig_name, sig_def in msg_def.signals.items():
            raw = self._extract_signal(data, sig_def)
            physical = sig_def.raw_to_physical(raw)
            decoded_signals[sig_name] = DecodedSignal(
                name=sig_name,
                raw_value=raw,
                physical_value=physical,
                unit=sig_def.unit,
                timestamp=timestamp,
            )

        return DecodedFrame(
            frame_id=frame_id,
            message_name=msg_def.name,
            timestamp=timestamp,
            signals=decoded_signals,
        )

    @staticmethod
    def _motorola_bit_positions(start_bit: int, bit_length: int) -> list[int]:
        """把 Motorola(大端) 信号的位序按 MSB→LSB 展开成 little-endian 位编号

        Vector DBC 约定：Motorola 信号的 start_bit 是 **MSB** 的位置。同一字节内
        位编号递减，走到该字节的 bit0 之后要跳到**下一字节**的 bit7（LE 编号 +15）。
        这个"锯齿"走向正是大端与 Intel 字节序的本质区别——多字节 Motorola 信号的
        位在 LE 编号下**不是一段连续区间**，所以不能用 `lsb = msb - length + 1`
        这种线性算法。

        Returns:
            长度为 bit_length 的位编号列表，索引 0 是 MSB、末尾是 LSB
        """
        positions = []
        pos = start_bit
        for _ in range(bit_length):
            positions.append(pos)
            pos = pos + 15 if pos % 8 == 0 else pos - 1
        return positions

    @staticmethod
    def _extract_signal(data: bytes, signal: SignalDef) -> int:
        """从报文字节中提取信号的原始值

        DBC中的start_bit采用SAE J1939/Vector约定:
        - Intel (little-endian, @1): start_bit是LSB在报文中的位编号，信号向高位连续延伸
          位编号规则: byte[0]的bit0=0, bit1=1, ..., bit7=7; byte[1]的bit0=8, ...
        - Motorola (big-endian, @0): start_bit是MSB在报文中的位编号，位序按字节"锯齿"下降
          位编号规则同上，但多字节信号会跨字节折返，见 _motorola_bit_positions

        本实现将数据转为little-endian整数后按位提取。
        """
        if len(data) == 0 or signal.bit_length <= 0:
            return 0

        # Convert data to little-endian integer (byte[0] is least significant)
        # This matches the DBC bit numbering convention directly
        data_int = int.from_bytes(data, byteorder="little")

        if signal.byte_order == "little_endian":
            # Intel: start_bit is the LSB position in LE bit numbering
            lsb = signal.start_bit
            mask = (1 << signal.bit_length) - 1
            raw = (data_int >> lsb) & mask
        else:
            # Motorola: 逐位按 MSB→LSB 累积。跨字节的信号在 LE 编号下不连续，
            # 线性算法会算出负的移位量（ValueError: negative shift count）或读错值。
            raw = 0
            for bit_pos in CANDecoder._motorola_bit_positions(
                signal.start_bit, signal.bit_length
            ):
                raw = (raw << 1) | ((data_int >> bit_pos) & 1)

        # Sign extension for signed signals
        if signal.value_type == "-" and signal.bit_length > 0:
            sign_bit = 1 << (signal.bit_length - 1)
            if raw & sign_bit:
                raw -= 1 << signal.bit_length

        return raw

    def decode_batch(
        self,
        frames: list[tuple[int, bytes, float]],
    ) -> list[DecodedFrame]:
        """批量解码多帧CAN报文

        Args:
            frames: [(frame_id, data, timestamp), ...]

        Returns:
            List of successfully decoded frames (unknown IDs are skipped)
        """
        results = []
        for frame_id, data, ts in frames:
            decoded = self.decode(frame_id, data, ts)
            if decoded is not None:
                results.append(decoded)
        return results
