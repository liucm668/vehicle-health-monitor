"""DBC 编码器：物理值字典 → CAN 帧字节 (v1.1-⑤)。

与 `CANDecoder` 互为镜像：解码是 raw→physical（`raw*factor+offset`），
编码是 physical→raw。两个刻意的不对称设计：

1. **round() 而非 int() 截断**。`SignalDef.physical_to_raw` 用
   `int((phys-offset)/factor)`，对 4.2/0.001=4199.999… 这类浮点除法
   会截断出 4199（-1 LSB 偏差）。编码器面向仿真数据源，必须无偏，
   故用 `round()`；round-trip（encode→decode）由构造保证精确。
2. **Motorola 位序复用 `CANDecoder._motorola_bit_positions`**。
   不自己实现第二份位序算法——单一真相来源，编解码永远对称。

用法::

    from src.can_parser import DBCParser, DBCEncoder

    parser = DBCParser("data/dbc_files/sample_bms_gbt38661.dbc")
    encoder = DBCEncoder(parser)
    frame = encoder.encode("BMS_VOLTAGE_01", {
        "PackVoltage": 400.0,
        "PackCurrent": -100.0,
        "MaxCellVoltage": 4.2,
        "MinCellVoltage": 3.9,
    })
    frame.data   # → b'\\x1f@u0\\x10h\\x0f<' （与解码器夹具字节一致）
"""

from __future__ import annotations

from dataclasses import dataclass

from .can_decoder import CANDecoder
from .dbc_parser import DBCParser, MessageDef, SignalDef

__all__ = [
    "DBCEncoder",
    "EncodedFrame",
]


@dataclass(slots=True)
class EncodedFrame:
    """一条编码完成的 CAN 帧。

    Attributes:
        frame_id: 裸 29/11 位 ID（不含 0x80000000 扩展帧标记位，
            与 `MessageDef.frame_id`、`CANFrame.frame_id` 同语义）
        message_name: DBC 报文名
        data: 帧字节（长度 = MessageDef.dlc）
        is_extended: 是否 29 位扩展帧
    """

    frame_id: int
    message_name: str
    data: bytes
    is_extended: bool = False


class DBCEncoder:
    """按 DBC 定义把物理值编码成帧字节。

    未提供的信号一律编 raw=0（DBC 没有"缺省值"概念，0 是最中性的
    占位）；提供了 DBC 里不存在的信号名则抛 ValueError——拼写错误
    必须当场暴露，静默忽略会让仿真数据悄悄失真。
    """

    def __init__(self, parser: DBCParser) -> None:
        self._parser = parser
        self._by_name: dict[str, MessageDef] = {
            msg.name: msg for msg in parser.messages.values()
        }

    @property
    def parser(self) -> DBCParser:
        return self._parser

    @property
    def message_names(self) -> list[str]:
        """可编码的报文名列表（按 frame_id 排序，输出稳定）。"""
        return [
            msg.name
            for _, msg in sorted(self._by_name.items(), key=lambda kv: kv[1].frame_id)
        ]

    @staticmethod
    def raw_range(sig: SignalDef) -> tuple[int, int]:
        """信号 raw 值的可表示区间 [lo, hi]。"""
        if sig.value_type == "-":
            half = 1 << (sig.bit_length - 1)
            return -half, half - 1
        return 0, (1 << sig.bit_length) - 1

    def encode(
        self,
        message_name: str,
        values: dict[str, float],
        *,
        strict: bool = False,
    ) -> EncodedFrame:
        """按报文名编码物理值。

        Args:
            message_name: DBC 报文名（如 "BMS_VOLTAGE_01"）
            values: 信号名 → 物理值。未列出的信号编 raw=0
            strict: True 时物理值超出信号声明范围 [minimum, maximum]
                抛 ValueError；False（默认）时钳位到 raw 可表示区间

        Raises:
            KeyError: 报文名不存在
            ValueError: 信号名不属于该报文 / factor=0 / strict 越界 /
                raw 打包超出 dlc 字节
        """
        msg = self._by_name.get(message_name)
        if msg is None:
            raise KeyError(f"DBC 中不存在报文: {message_name}")
        return self._encode_msg(msg, values, strict=strict)

    def encode_by_id(
        self,
        frame_id: int,
        values: dict[str, float],
        *,
        strict: bool = False,
    ) -> EncodedFrame:
        """按裸 frame_id 编码（自动剥扩展帧标记位）。"""
        bare_id, _ = self._parser._strip_extended_flag(frame_id)
        msg = self._parser.get_message(bare_id)
        if msg is None:
            raise KeyError(f"DBC 中不存在 frame_id: 0x{bare_id:X}")
        return self._encode_msg(msg, values, strict=strict)

    def encode_raw(
        self,
        message_name: str,
        raw_values: dict[str, int],
    ) -> EncodedFrame:
        """直接编 raw 整数值（跳过 factor/offset，越界一律抛错）。

        测试与故障注入用：需要精确控制线上字节时不应经过浮点换算。
        """
        msg = self._by_name.get(message_name)
        if msg is None:
            raise KeyError(f"DBC 中不存在报文: {message_name}")
        unknown = set(raw_values) - set(msg.signals)
        if unknown:
            raise ValueError(
                f"报文 {message_name} 不含信号: {', '.join(sorted(unknown))}"
            )
        for name, raw in raw_values.items():
            lo, hi = self.raw_range(msg.signals[name])
            if not (lo <= raw <= hi):
                raise ValueError(
                    f"信号 {name} raw 值 {raw} 超出可表示区间 [{lo}, {hi}]"
                )
        data_int = self._pack(msg, raw_values)
        return self._to_frame(msg, data_int)

    # ------------------------------------------------------------------
    # 内部实现
    # ------------------------------------------------------------------

    def _encode_msg(
        self,
        msg: MessageDef,
        values: dict[str, float],
        *,
        strict: bool,
    ) -> EncodedFrame:
        unknown = set(values) - set(msg.signals)
        if unknown:
            raise ValueError(
                f"报文 {msg.name} 不含信号: {', '.join(sorted(unknown))}"
            )
        raw_values: dict[str, int] = {}
        for name, phys in values.items():
            sig = msg.signals[name]
            if sig.factor == 0:
                raise ValueError(f"信号 {name} 的 factor 为 0，无法编码")
            if strict and not (sig.minimum <= phys <= sig.maximum):
                raise ValueError(
                    f"信号 {name} 物理值 {phys} 超出声明范围 "
                    f"[{sig.minimum}, {sig.maximum}]"
                )
            # round() 而非 physical_to_raw 的 int() 截断（见模块 docstring）
            raw = round((phys - sig.offset) / sig.factor)
            lo, hi = self.raw_range(sig)
            raw = max(lo, min(hi, raw))
            raw_values[name] = raw
        data_int = self._pack(msg, raw_values)
        return self._to_frame(msg, data_int)

    def _pack(self, msg: MessageDef, raw_values: dict[str, int]) -> int:
        """把所有 raw 值按各自位序摆进一个 dlc 字节的大整数（LE 语义）。"""
        data_int = 0
        for name, raw in raw_values.items():
            sig = msg.signals[name]
            # 负数统一转成无符号位模式（补码表示）
            unsigned = raw + (1 << sig.bit_length) if raw < 0 else raw
            unsigned &= (1 << sig.bit_length) - 1
            if sig.byte_order == "little_endian":
                data_int |= unsigned << sig.start_bit
            else:
                # Motorola：复用解码器的位序算法（单一真相来源），MSB → LSB
                positions = CANDecoder._motorola_bit_positions(
                    sig.start_bit, sig.bit_length
                )
                for i, bit_pos in enumerate(positions):
                    bit = (unsigned >> (sig.bit_length - 1 - i)) & 1
                    data_int |= bit << bit_pos
        return data_int

    @staticmethod
    def _to_frame(msg: MessageDef, data_int: int) -> EncodedFrame:
        try:
            data = data_int.to_bytes(msg.dlc, "little")
        except OverflowError as exc:
            raise ValueError(
                f"报文 {msg.name} 编码结果超出 dlc={msg.dlc} 字节"
            ) from exc
        return EncodedFrame(
            frame_id=msg.frame_id,
            message_name=msg.name,
            data=data,
            is_extended=msg.is_extended,
        )
