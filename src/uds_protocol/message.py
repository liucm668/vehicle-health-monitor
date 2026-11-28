"""UDS消息结构

UDS消息格式 (ISO 14229):
  请求: [SID] [SubFunction] [Data...]
  正响应: [SID+0x40] [SubFunction] [Data...]
  负响应: [0x7F] [RequestSID] [NRC]
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .constants import SID, NRC, POSITIVE_RESPONSE_OFFSET


@dataclass
class UdsRequest:
    """UDS请求消息"""
    service_id: int
    sub_function: int = 0x00
    data: bytes = b""

    def to_bytes(self) -> bytes:
        """序列化为字节流"""
        return bytes([self.service_id, self.sub_function]) + self.data

    @classmethod
    def from_bytes(cls, raw: bytes) -> "UdsRequest":
        """从字节流解析"""
        if len(raw) < 2:
            raise ValueError(f"UDS request too short: {len(raw)} bytes")
        return cls(
            service_id=raw[0],
            sub_function=raw[1],
            data=raw[2:] if len(raw) > 2 else b"",
        )

    @property
    def service_name(self) -> str:
        try:
            return SID(self.service_id).name
        except ValueError:
            return f"UNKNOWN_0x{self.service_id:02X}"


@dataclass
class UdsResponse:
    """UDS正响应消息"""
    service_id: int  # Original request SID (not +0x40)
    sub_function: int = 0x00
    data: bytes = b""

    def to_bytes(self) -> bytes:
        response_sid = self.service_id + POSITIVE_RESPONSE_OFFSET
        return bytes([response_sid, self.sub_function]) + self.data

    @classmethod
    def from_bytes(cls, raw: bytes) -> "UdsResponse":
        if len(raw) < 2:
            raise ValueError(f"UDS response too short: {len(raw)} bytes")
        response_sid = raw[0]
        if response_sid < POSITIVE_RESPONSE_OFFSET:
            raise ValueError(f"Not a positive response: 0x{response_sid:02X}")
        return cls(
            service_id=response_sid - POSITIVE_RESPONSE_OFFSET,
            sub_function=raw[1],
            data=raw[2:] if len(raw) > 2 else b"",
        )

    @property
    def is_positive(self) -> bool:
        return True


@dataclass
class NegativeResponse:
    """UDS负响应消息

    Format: [0x7F] [RequestSID] [NRC]
    """
    rejected_service_id: int
    nrc: int
    description: str = ""

    def to_bytes(self) -> bytes:
        return bytes([0x7F, self.rejected_service_id, self.nrc])

    @classmethod
    def from_bytes(cls, raw: bytes) -> "NegativeResponse":
        if len(raw) < 3 or raw[0] != 0x7F:
            raise ValueError(f"Invalid negative response: {raw.hex()}")
        nrc_val = raw[2]
        desc = ""
        try:
            desc = NRC(nrc_val).name
        except ValueError:
            desc = f"UNKNOWN_NRC_0x{nrc_val:02X}"
        return cls(
            rejected_service_id=raw[1],
            nrc=nrc_val,
            description=desc,
        )

    @property
    def is_positive(self) -> bool:
        return False

    @property
    def nrc_name(self) -> str:
        try:
            return NRC(self.nrc).name
        except ValueError:
            return f"UNKNOWN_0x{self.nrc:02X}"

    def __str__(self) -> str:
        sid_name = ""
        try:
            sid_name = SID(self.rejected_service_id).name
        except ValueError:
            sid_name = f"0x{self.rejected_service_id:02X}"
        return f"NRC: {self.nrc_name} (rejected {sid_name})"


def parse_response(raw: bytes) -> UdsResponse | NegativeResponse:
    """自动解析UDS响应（正/负）"""
    if not raw:
        raise ValueError("Empty response")
    if raw[0] == 0x7F:
        return NegativeResponse.from_bytes(raw)
    return UdsResponse.from_bytes(raw)
