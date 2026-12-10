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
    frame_id: int           # CAN arbitration ID (已剥离扩展帧标志位的裸ID)
    name: str
    dlc: int                # Data Length Code (bytes)
    transmitter: str
    signals: dict[str, SignalDef] = field(default_factory=dict)
    comment: str = ""
    is_extended: bool = False   # True = 29位扩展帧, False = 11位标准帧


class DBCParser:
    """手写DBC文件解析器

    Usage:
        parser = DBCParser("path/to/file.dbc")
        msg = parser.get_message(0x18FEF100)   # by ID
        sig = parser.get_signal("EngineSpeed")  # by name
        all_msgs = parser.messages

    扩展帧ID约定：
        Vector DBC 把 29 位扩展帧 ID 的最高位置 1（即 `ID | 0x80000000`）作为标记，
        标准帧不加。而 python-can 的 `msg.arbitration_id` 给的是**不带**标记的裸ID，
        所以本解析器在入库前就把标记位剥掉，`self.messages` 一律以裸ID为键——
        这样从 CAN 帧拿到的 arbitration_id 可以直接查表，无需关心DBC用的是哪种写法。
    """

    #: 29位扩展帧在DBC里的ID标记位
    EXTENDED_ID_FLAG = 0x80000000

    @classmethod
    def _strip_extended_flag(cls, raw_id: int) -> tuple[int, bool]:
        """把DBC里的ID拆成 (裸仲裁ID, 是否扩展帧)

        同时兼容两种写法：带 0x80000000 标记的标准 Vector 格式，
        以及本仓库旧样例 sample_powertrain.dbc 那种直接写裸ID的简化格式。
        """
        is_extended = bool(raw_id & cls.EXTENDED_ID_FLAG)
        return raw_id & ~cls.EXTENDED_ID_FLAG, is_extended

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
    # 报文级注释 CM_ BO_ <id> "text";
    # 此前只有 CM_ SG_ 分支，MessageDef.comment 因此永远是空串
    _RE_CM_BO = re.compile(
        r'^CM_\s+BO_\s+(\d+)\s+"((?:[^"\\]|\\.)*)"\s*;'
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

        current_msg: MessageDef | None = None

        for line in lines:
            stripped = line.strip()

            # Parse BO_ (Message definition)
            bo_match = self._RE_BO.match(stripped)
            if bo_match:
                frame_id, is_extended = self._strip_extended_flag(
                    int(bo_match.group(1))
                )
                name = bo_match.group(2)
                dlc = int(bo_match.group(3))
                transmitter = bo_match.group(4)
                current_msg = MessageDef(
                    frame_id=frame_id,
                    name=name,
                    dlc=dlc,
                    transmitter=transmitter,
                    is_extended=is_extended,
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

            # Parse CM_ BO_ (Message comment)
            cm_bo_match = self._RE_CM_BO.match(stripped)
            if cm_bo_match:
                # CM_ 里的消息ID同样带扩展帧标记位，剥掉才查得到 messages
                msg_id, _ = self._strip_extended_flag(int(cm_bo_match.group(1)))
                comment = cm_bo_match.group(2).replace('\\"', '"').replace("\\n", "\n")
                if msg_id in self.messages:
                    self.messages[msg_id].comment = comment
                continue

            # Parse CM_ SG_ (Signal comment)
            cm_match = self._RE_CM_SG.match(stripped)
            if cm_match:
                # CM_/VAL_ 里的消息ID同样可能带扩展帧标记，剥掉才能查到表
                msg_id, _ = self._strip_extended_flag(int(cm_match.group(1)))
                sig_name = cm_match.group(2)
                comment = cm_match.group(3).replace('\\"', '"').replace("\\n", "\n")
                if msg_id in self.messages and sig_name in self.messages[msg_id].signals:
                    self.messages[msg_id].signals[sig_name].comment = comment
                continue

            # Parse VAL_ (Value descriptions)
            val_match = self._RE_VAL.match(stripped)
            if val_match:
                # 与 CM_ 同理：VAL_ 里的消息ID也带扩展帧标记位，不剥就查不到表
                msg_id, _ = self._strip_extended_flag(int(val_match.group(1)))
                sig_name = val_match.group(2)
                val_pairs_str = val_match.group(3)
                pairs = re.findall(r'(\d+)\s+"([^"]*)"', val_pairs_str)
                val_desc = {int(k): v for k, v in pairs}
                if msg_id in self.messages and sig_name in self.messages[msg_id].signals:
                    self.messages[msg_id].signals[sig_name].value_descriptions = val_desc
                continue

    def get_message(self, frame_id: int) -> MessageDef | None:
        """按CAN ID获取消息定义"""
        return self.messages.get(frame_id)

    def get_signal(self, signal_name: str) -> SignalDef | None:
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
