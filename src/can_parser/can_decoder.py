"""CAN报文解码器

将原始CAN帧（bytes）根据DBC定义解码为物理值。
支持Intel(Motorola)字节序、有符号/无符号信号提取。

这是整个系统的核心数据转换层：
  Raw CAN Frame → Bit Extraction → Signal Raw Value → Physical Value
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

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
    ) -> Optional[DecodedFrame]:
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
    def _extract_signal(data: bytes, signal: SignalDef) -> int:
        """从报文字节中提取信号的原始值

        DBC中的start_bit采用SAE J1939/Vector约定:
        - Intel (little-endian): start_bit是LSB在报文中的位编号
          位编号规则: byte[0]的bit0=0, bit1=1, ..., bit7=7; byte[1]的bit0=8, ...
        - Motorola (big-endian): start_bit是MSB在报文中的位编号
          位编号规则: byte[0]的bit7=7, bit6=6, ..., bit0=0; byte[1]的bit7=15, ...

        本实现将数据转为little-endian整数后按位提取。
        """
        if len(data) == 0:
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
            # Motorola: start_bit is MSB position in BE-style numbering
            # Convert to LE bit position of LSB
            msb_be = signal.start_bit
            byte_idx = msb_be // 8
            bit_in_byte = msb_be % 8
            # In BE numbering: byte N, bit B → LE bit position = N*8 + B
            # MSB in LE = byte_idx * 8 + bit_in_byte
            # LSB in LE = MSB_le - bit_length + 1
            msb_le = byte_idx * 8 + bit_in_byte
            lsb = msb_le - signal.bit_length + 1
            mask = (1 << signal.bit_length) - 1
            raw = (data_int >> lsb) & mask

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
