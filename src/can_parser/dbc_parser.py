"""DBC文件解析器

手写DBC解析引擎，支持：
- BO_ (Message定义): ID、名称、长度、发送节点
- SG_ (Signal定义): 起始位、长度、字节序、缩放/偏移、单位、值范围
- CM_ (Comment): 信号/消息注释
- VAL_ (Value Description): 枚举值映射

不依赖cantools进行解析（仅用cantools做交叉验证），面试时可讲解析原理。

参考标准: SAE J1939-71, Vector DBC File Format Specification
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


@dataclass
class SignalDef:
    """CAN信号定义 (对应DBC中SG_行)"""
    name: str
    message_id: int
    start_bit: int          # LSB-based bit position (Intel byte order convention)
    bit_length: int
    byte_order: str         # "little_endian" or "big_endian"
    value_type: str         # "+" unsigned, "-" signed
    factor: float = 1.0
    offset: float = 0.0
    minimum: float = 0.0
    maximum: float = 0.0
    unit: str = ""
    receivers: list[str] = field(default_factory=list)
    comment: str = ""
    value_descriptions: dict[int, str] = field(default_factory=dict)

    def raw_to_physical(self, raw_value: int) -> float:
        """原始值 → 物理值: physical = raw * factor + offset"""
        return raw_value * self.factor + self.offset

    def physical_to_raw(self, physical_value: float) -> int:
        """物理值 → 原始值: raw = (physical - offset) / factor"""
        if self.factor == 0:
            raise ValueError(f"Signal '{self.name}' has zero factor")
        return int((physical_value - self.offset) / self.factor)


@dataclass
class MessageDef:
    """CAN消息定义 (对应DBC中BO_行)"""
    frame_id: int           # CAN arbitration ID
    name: str
    dlc: int                # Data Length Code (bytes)
    transmitter: str
    signals: dict[str, SignalDef] = field(default_factory=dict)
    comment: str = ""


class DBCParser:
    """手写DBC文件解析器

    Usage:
        parser = DBCParser("path/to/file.dbc")
        msg = parser.get_message(0x18FEF100)   # by ID
        sig = parser.get_signal("EngineSpeed")  # by name
        all_msgs = parser.messages
    """

    # Regex patterns for DBC sections
    _RE_BO = re.compile(
        r"^BO_\s+(\d+)\s+(\w+)\s*:\s*(\d+)\s+(\w+)"
    )
    _RE_SG = re.compile(
        r"^\s+SG_\s+(\w+)\s*:?\s*(\d+)\|(\d+)@([01])([+-])\s+"
        r"\(([^,]+),([^)]+)\)\s+\[([^|]+)\|([^\]]+)\]\s+\"([^\"]*)\"\s+(.*)"
    )
    _RE_CM_SG = re.compile(
        r'^CM_\s+SG_\s+(\d+)\s+(\w+)\s+"((?:[^"\\]|\\.)*)"\s*;'
    )
    _RE_VAL = re.compile(
        r"^VAL_\s+(\d+)\s+(\w+)\s+((?:\d+\s+\"[^\"]*\"\s*)+)\s*;"
    )

    def __init__(self, dbc_path: str | Path):
        self.dbc_path = Path(dbc_path)
        self.messages: dict[int, MessageDef] = {}
        self._signal_index: dict[str, SignalDef] = {}  # name → signal for fast lookup
        self._parse()

    def _parse(self) -> None:
        """解析整个DBC文件"""
        if not self.dbc_path.exists():
            raise FileNotFoundError(f"DBC file not found: {self.dbc_path}")

        text = self.dbc_path.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()

        current_msg: Optional[MessageDef] = None

        for line in lines:
            stripped = line.strip()

            # Parse BO_ (Message definition)
            bo_match = self._RE_BO.match(stripped)
            if bo_match:
                frame_id = int(bo_match.group(1))
                name = bo_match.group(2)
                dlc = int(bo_match.group(3))
                transmitter = bo_match.group(4)
                current_msg = MessageDef(
                    frame_id=frame_id,
                    name=name,
                    dlc=dlc,
                    transmitter=transmitter,
                )
                self.messages[frame_id] = current_msg
                continue

            # Parse SG_ (Signal definition)
            sg_match = self._RE_SG.match(line)  # Don't strip — indentation matters
            if sg_match and current_msg is not None:
                signal = SignalDef(
                    name=sg_match.group(1),
                    message_id=current_msg.frame_id,
                    start_bit=int(sg_match.group(2)),
                    bit_length=int(sg_match.group(3)),
                    byte_order="little_endian" if sg_match.group(4) == "1" else "big_endian",
                    value_type=sg_match.group(5),
                    factor=float(sg_match.group(6)),
                    offset=float(sg_match.group(7)),
                    minimum=float(sg_match.group(8)),
                    maximum=float(sg_match.group(9)),
                    unit=sg_match.group(10),
                    receivers=[r.strip() for r in sg_match.group(11).split(",") if r.strip()],
                )
                current_msg.signals[signal.name] = signal
                self._signal_index[signal.name] = signal
                continue

            # Parse CM_ SG_ (Signal comment)
            cm_match = self._RE_CM_SG.match(stripped)
            if cm_match:
                msg_id = int(cm_match.group(1))
                sig_name = cm_match.group(2)
                comment = cm_match.group(3).replace('\\"', '"').replace("\\n", "\n")
                if msg_id in self.messages and sig_name in self.messages[msg_id].signals:
                    self.messages[msg_id].signals[sig_name].comment = comment
                continue

            # Parse VAL_ (Value descriptions)
            val_match = self._RE_VAL.match(stripped)
            if val_match:
                msg_id = int(val_match.group(1))
                sig_name = val_match.group(2)
                val_pairs_str = val_match.group(3)
                pairs = re.findall(r'(\d+)\s+"([^"]*)"', val_pairs_str)
                val_desc = {int(k): v for k, v in pairs}
                if msg_id in self.messages and sig_name in self.messages[msg_id].signals:
                    self.messages[msg_id].signals[sig_name].value_descriptions = val_desc
                continue

    def get_message(self, frame_id: int) -> Optional[MessageDef]:
        """按CAN ID获取消息定义"""
        return self.messages.get(frame_id)

    def get_signal(self, signal_name: str) -> Optional[SignalDef]:
        """按信号名获取信号定义（跨消息全局查找）"""
        return self._signal_index.get(signal_name)

    def list_signals(self, frame_id: int) -> list[str]:
        """列出某消息下所有信号名"""
        msg = self.messages.get(frame_id)
        return list(msg.signals.keys()) if msg else []

    @property
    def message_count(self) -> int:
        return len(self.messages)

    @property
    def signal_count(self) -> int:
        return len(self._signal_index)

    def summary(self) -> str:
        """返回DBC文件摘要信息"""
        lines = [f"DBC: {self.dbc_path.name}"]
        lines.append(f"Messages: {self.message_count}, Signals: {self.signal_count}")
        for msg_id, msg in sorted(self.messages.items()):
            lines.append(f"  0x{msg_id:08X} {msg.name} (DLC={msg.dlc}, TX={msg.transmitter})")
            for sig_name, sig in msg.signals.items():
                lines.append(
                    f"    {sig_name}: [{sig.start_bit}|{sig.bit_length}] "
                    f"{sig.unit} ({sig.factor}*x+{sig.offset})"
                )
        return "\n".join(lines)
