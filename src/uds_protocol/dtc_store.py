"""DTC(诊断故障码)存储管理 (ISO 14229 §9.5)

DTC格式: 3字节 = [高字节][中字节][低字节]
  例: P0A08 → 0x0A 0x08 (仅后2字节在UDS中使用, 首字母由高位决定)

DTC状态掩码 (StatusMask, 1字节):
  Bit 0: testFailed (TF)
  Bit 1: testFailedThisOperationCycle (TFTOC)
  Bit 2: pendingDTC (PDTC)
  Bit 3: confirmedDTC (CDTC)
  Bit 4: testNotCompletedSinceLastClear (TNCLC)
  Bit 5: testFailedSinceLastClear (TFSLC)
  Bit 6: testNotCompletedThisOperationCycle (TNCOC)
  Bit 7: warningIndicatorRequested (WIR)

面试考点: DTC状态位含义、确认DTC vs 待定DTC的区别
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from enum import IntFlag


class DTCStatus(IntFlag):
    """DTC状态标志位"""
    TEST_FAILED = 0x01
    TEST_FAILED_THIS_CYCLE = 0x02
    PENDING = 0x04
    CONFIRMED = 0x08
    NOT_COMPLETED_SINCE_CLEAR = 0x10
    FAILED_SINCE_CLEAR = 0x20
    NOT_COMPLETED_THIS_CYCLE = 0x40
    WARNING_INDICATOR = 0x80


@dataclass
class DTCEntry:
    """单条DTC记录"""
    dtc_code: int  # 3-byte DTC code (e.g., 0x0A0800)
    status_mask: int = DTCStatus.CONFIRMED
    occurrence_count: int = 1
    first_occurrence: float = 0.0
    last_occurrence: float = 0.0
    extended_data: bytes = b""

    def __post_init__(self):
        if self.first_occurrence == 0.0:
            self.first_occurrence = time.time()
        if self.last_occurrence == 0.0:
            self.last_occurrence = time.time()

    @property
    def dtc_bytes(self) -> bytes:
        """DTC编码为3字节"""
        return self.dtc_code.to_bytes(3, byteorder="big")

    @classmethod
    def from_dtc_bytes(cls, dtc_bytes: bytes, status_mask: int = 0x08) -> DTCEntry:
        """从3字节DTC创建"""
        if len(dtc_bytes) < 3:
            raise ValueError(f"DTC must be 3 bytes, got {len(dtc_bytes)}")
        code = int.from_bytes(dtc_bytes[:3], byteorder="big")
        return cls(dtc_code=code, status_mask=status_mask)

    @property
    def is_confirmed(self) -> bool:
        return bool(self.status_mask & DTCStatus.CONFIRMED)

    @property
    def is_pending(self) -> bool:
        return bool(self.status_mask & DTCStatus.PENDING)

    def record_occurrence(self) -> None:
        """记录一次新的故障发生"""
        self.occurrence_count += 1
        self.last_occurrence = time.time()
        self.status_mask |= DTCStatus.TEST_FAILED | DTCStatus.FAILED_SINCE_CLEAR


class DTCStore:
    """DTC存储管理器

    模拟ECU中的DTC存储(NVM)。
    支持: 添加/查询/清除/按状态过滤
    """

    def __init__(self):
        self._dtcs: dict[int, DTCEntry] = {}  # dtc_code → DTCEntry

    def add_dtc(self, entry: DTCEntry) -> None:
        """添加或更新DTC"""
        if entry.dtc_code in self._dtcs:
            existing = self._dtcs[entry.dtc_code]
            existing.record_occurrence()
            existing.status_mask = entry.status_mask
        else:
            self._dtcs[entry.dtc_code] = entry

    def remove_dtc(self, dtc_code: int) -> bool:
        """移除指定DTC"""
        return self._dtcs.pop(dtc_code, None) is not None

    def get_dtc(self, dtc_code: int) -> DTCEntry | None:
        return self._dtcs.get(dtc_code)

    def get_all_dtcs(self) -> list[DTCEntry]:
        return list(self._dtcs.values())

    def get_dtcs_by_status(self, status_mask: int) -> list[DTCEntry]:
        """按状态掩码过滤DTC

        返回所有 (dtc.status_mask & status_mask) != 0 的DTC
        """
        return [
            entry for entry in self._dtcs.values()
            if entry.status_mask & status_mask
        ]

    def clear_all(self) -> int:
        """清除所有DTC，返回清除数量"""
        count = len(self._dtcs)
        self._dtcs.clear()
        return count

    def clear_by_group(self, group_id: int) -> int:
        """按组清除DTC (group_id=0xFFFFFF清除全部)"""
        if group_id == 0xFFFFFF:
            return self.clear_all()
        # Group filtering: match high byte
        to_remove = [
            code for code in self._dtcs
            if (code >> 16) == (group_id >> 16)
        ]
        for code in to_remove:
            del self._dtcs[code]
        return len(to_remove)

    @property
    def count(self) -> int:
        return len(self._dtcs)

    @property
    def confirmed_count(self) -> int:
        return len(self.get_dtcs_by_status(DTCStatus.CONFIRMED))

    def add_sample_dtcs(self) -> None:
        """添加示例DTC用于演示/测试

        常见BMS/EV相关DTC:
        - P0A08: DC/DC转换器性能
        - P0A1F: 电池能量控制模块性能
        - P0AFA: 混合动力电池组电压过低
        - P0B00: 辅助电池传感器电路
        """
        samples = [
            DTCEntry(
                dtc_code=0x0A0800,
                status_mask=DTCStatus.CONFIRMED | DTCStatus.FAILED_SINCE_CLEAR,
            ),
            DTCEntry(dtc_code=0x0A1F00, status_mask=DTCStatus.CONFIRMED),
            DTCEntry(dtc_code=0x0AFA00, status_mask=DTCStatus.PENDING | DTCStatus.TEST_FAILED),
            DTCEntry(
                dtc_code=0x0B0000,
                status_mask=DTCStatus.CONFIRMED | DTCStatus.WARNING_INDICATOR,
            ),
        ]
        for entry in samples:
            self.add_dtc(entry)
