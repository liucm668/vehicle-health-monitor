"""UDS服务处理器集合 (ISO 14229)

每个服务对应一个处理函数，接收UdsRequest，返回UdsResponse或NegativeResponse。

设计模式: 策略模式 — 每个服务独立实现，通过SID分发。
"""

from __future__ import annotations

import struct
import time
from abc import ABC, abstractmethod

from .constants import (
    DTC_SUBFUNCTION,
    NRC,
    RESET_TYPE,
    SECURITY_LEVEL,
    SESSION_TYPE,
    SID,
)
from .dtc_store import DTCStore
from .message import NegativeResponse, UdsRequest, UdsResponse
from .session_manager import SessionManager


class BaseService(ABC):
    """UDS服务基类"""

    @property
    @abstractmethod
    def service_id(self) -> int: ...

    @abstractmethod
    def handle(
        self,
        request: UdsRequest,
        session: SessionManager,
        dtc_store: DTCStore,
        context: dict,
    ) -> UdsResponse | NegativeResponse:
        """处理UDS请求

        Args:
            request: UDS请求
            session: 会话管理器
            dtc_store: DTC存储
            context: 共享上下文(安全状态、数据标识符等)
        """
        ...

    def _nrc(self, nrc: NRC) -> NegativeResponse:
        return NegativeResponse(
            rejected_service_id=self.service_id, nrc=nrc.value, description=nrc.name
        )


class DiagnosticSessionControlService(BaseService):
    """0x10 DiagnosticSessionControl

    切换诊断会话。所有会话均可用，无需扩展会话前提。
    """

    @property
    def service_id(self) -> int:
        return SID.DIAGNOSTIC_SESSION_CONTROL

    def handle(self, request, session, dtc_store, context):
        target = request.sub_function & 0x7F  # Bit7 = suppressPosRspMsgIndicationBit

        if target not in (s.value for s in SESSION_TYPE):
            return self._nrc(NRC.SUBFUNCTION_NOT_SUPPORTED)

        success = session.switch_session(target)
        if not success:
            return self._nrc(NRC.CONDITIONS_NOT_CORRECT)

        # Response data: P2 high byte + P2 low byte (server timing)
        # Simplified: return 0x0019 (25ms) as P2
        p2_server_max = struct.pack(">H", 25)
        return UdsResponse(service_id=self.service_id, sub_function=target, data=p2_server_max)


class ECUResetService(BaseService):
    """0x11 ECUReset

    执行ECU复位。仅在Extended/Programming会话中可用。
    """

    @property
    def service_id(self) -> int:
        return SID.ECU_RESET

    def handle(self, request, session, dtc_store, context):
        if not session.is_in_extended_session():
            return self._nrc(NRC.CONDITIONS_NOT_CORRECT)

        reset_type = request.sub_function & 0x7F

        if reset_type not in (r.value for r in RESET_TYPE):
            return self._nrc(NRC.SUBFUNCTION_NOT_SUPPORTED)

        # Simulate reset: go back to default session
        session.reset()
        context["last_reset_time"] = time.time()
        context["last_reset_type"] = reset_type

        # Power-down time (0xFF = not available)
        return UdsResponse(service_id=self.service_id, sub_function=reset_type, data=b"\xFF")


class ReadDataByIdentifierService(BaseService):
    """0x22 ReadDataByIdentifier

    读取ECU内部数据(如VIN、软件版本、传感器值)。
    DID(Data Identifier)为2字节。
    """

    # Built-in DID database
    DEFAULT_DIDS = {
        0xF190: b"LSVAU2180N2123456",   # VIN
        0xF189: b"V1.0.0",              # Software version
        0xF187: b"BMS-HW-V2.1",         # Hardware version
        0xF191: b"HZ-EV-2024",          # Manufacturer code
        0xF1A0: b"HDU-BMS-SIM",         # ECU name
    }

    @property
    def service_id(self) -> int:
        return SID.READ_DATA_BY_IDENTIFIER

    def handle(self, request, session, dtc_store, context):
        if len(request.data) < 2:
            return self._nrc(NRC.INCORRECT_LENGTH)

        did = struct.unpack(">H", request.data[:2])[0]

        # Check custom DIDs from context first
        did_db = context.get("did_database", {})
        merged = {**self.DEFAULT_DIDS, **did_db}

        if did not in merged:
            return self._nrc(NRC.CONDITIONS_NOT_CORRECT)

        value = merged[did]
        if isinstance(value, str):
            value = value.encode("ascii")

        # Response: DID(2B) + Data
        resp_data = struct.pack(">H", did) + value
        return UdsResponse(service_id=self.service_id, sub_function=0x00, data=resp_data)


class ReadDTCInformationService(BaseService):
    """0x19 ReadDTCInformation

    读取故障码信息。支持多种子功能。
    """

    @property
    def service_id(self) -> int:
        return SID.READ_DTC_INFORMATION

    def handle(self, request, session, dtc_store, context):
        sub_func = request.sub_function & 0x7F

        if sub_func == DTC_SUBFUNCTION.REPORT_NUMBER_OF_DTC:
            return self._report_number_of_dtc(dtc_store, request.data)

        elif sub_func == DTC_SUBFUNCTION.REPORT_DTC_BY_STATUS_MASK:
            return self._report_by_status_mask(dtc_store, request.data)

        elif sub_func == DTC_SUBFUNCTION.REPORT_SUPPORTED_DTC:
            return self._report_supported_dtcs(dtc_store)

        else:
            return self._nrc(NRC.SUBFUNCTION_NOT_SUPPORTED)

    def _report_number_of_dtc(self, dtc_store, data) -> UdsResponse | NegativeResponse:
        """子功能0x01: 报告DTC数量"""
        if len(data) < 1:
            return self._nrc(NRC.INCORRECT_LENGTH)

        status_mask = data[0]
        matching = dtc_store.get_dtcs_by_status(status_mask)
        count = len(matching)

        # Response: statusMaskOfDTC(1B) + DTCFormatIdentifier(1B) + DTCCount(2B)
        resp_data = bytes([status_mask, 0x00]) + struct.pack(">H", count)
        return UdsResponse(
            service_id=self.service_id,
            sub_function=DTC_SUBFUNCTION.REPORT_NUMBER_OF_DTC,
            data=resp_data,
        )

    def _report_by_status_mask(self, dtc_store, data) -> UdsResponse | NegativeResponse:
        """子功能0x02: 按状态掩码报告DTC列表"""
        if len(data) < 1:
            return self._nrc(NRC.INCORRECT_LENGTH)

        status_mask = data[0]
        matching = dtc_store.get_dtcs_by_status(status_mask)

        # Response: statusMaskOfDTC(1B) + [DTC(3B) + statusOfDTC(1B)]...
        resp_data = bytes([status_mask])
        for entry in matching:
            resp_data += entry.dtc_bytes + bytes([entry.status_mask])

        return UdsResponse(
            service_id=self.service_id,
            sub_function=DTC_SUBFUNCTION.REPORT_DTC_BY_STATUS_MASK,
            data=resp_data,
        )

    def _report_supported_dtcs(self, dtc_store) -> UdsResponse:
        """子功能0x0A: 报告所有支持的DTC"""
        all_dtcs = dtc_store.get_all_dtcs()
        resp_data = bytes([0xFF])  # statusAvailabilityMask
        for entry in all_dtcs:
            resp_data += entry.dtc_bytes + bytes([entry.status_mask])

        return UdsResponse(
            service_id=self.service_id,
            sub_function=DTC_SUBFUNCTION.REPORT_SUPPORTED_DTC,
            data=resp_data,
        )


class ClearDiagnosticInformationService(BaseService):
    """0x14 ClearDiagnosticInformation

    清除DTC。需要Extended会话。
    """

    @property
    def service_id(self) -> int:
        return SID.CLEAR_DIAGNOSTIC_INFORMATION

    def handle(self, request, session, dtc_store, context):
        if not session.is_in_extended_session():
            return self._nrc(NRC.CONDITIONS_NOT_CORRECT)

        if len(request.data) < 3:
            return self._nrc(NRC.INCORRECT_LENGTH)

        group_id = int.from_bytes(request.data[:3], byteorder="big")
        dtc_store.clear_by_group(group_id)

        # Positive response has no additional data
        return UdsResponse(service_id=self.service_id, sub_function=0x00)


class TesterPresentService(BaseService):
    """0x3E TesterPresent

    保持非默认会话活跃。SubFunction=0x00(正响应)/0x80(抑制正响应)。
    """

    @property
    def service_id(self) -> int:
        return SID.TESTER_PRESENT

    def handle(self, request, session, dtc_store, context):
        sub_func = request.sub_function

        if sub_func not in (0x00, 0x80):
            return self._nrc(NRC.SUBFUNCTION_NOT_SUPPORTED)

        session.update_activity()

        if sub_func == 0x80:
            # Suppress positive response
            return None  # Signal to skip response

        return UdsResponse(service_id=self.service_id, sub_function=0x00)


class SecurityAccessService(BaseService):
    """0x27 SecurityAccess

    种子/密钥认证机制:
    1. Tester发送 requestSeed(level=odd)
    2. ECU返回 seed
    3. Tester计算 key = f(seed) 并发送 sendKey(level=even)
    4. ECU验证key，成功则解锁

    简化实现: key = seed XOR 0xA5A5A5A5
    """

    @property
    def service_id(self) -> int:
        return SID.SECURITY_ACCESS

    def handle(self, request, session, dtc_store, context):
        level = request.sub_function

        if level == SECURITY_LEVEL.LEVEL_1_REQUEST_SEED:
            return self._request_seed(context)
        elif level == SECURITY_LEVEL.LEVEL_1_SEND_KEY:
            return self._send_key(request, context)
        else:
            return self._nrc(NRC.SUBFUNCTION_NOT_SUPPORTED)

    def _request_seed(self, context) -> UdsResponse:
        """生成伪随机种子"""
        import random
        seed = random.randint(0x00010000, 0xFFFFFFFE)
        context["security_seed"] = seed
        context["security_attempts"] = 0

        seed_bytes = struct.pack(">I", seed)
        return UdsResponse(
            service_id=self.service_id,
            sub_function=SECURITY_LEVEL.LEVEL_1_REQUEST_SEED,
            data=seed_bytes,
        )

    def _send_key(self, request, context) -> UdsResponse | NegativeResponse:
        """验证密钥"""
        if "security_seed" not in context:
            return self._nrc(NRC.REQUEST_SEQUENCE_ERROR)

        if len(request.data) < 4:
            return self._nrc(NRC.INCORRECT_LENGTH)

        submitted_key = struct.unpack(">I", request.data[:4])[0]
        expected_key = context["security_seed"] ^ 0xA5A5A5A5

        context["security_attempts"] = context.get("security_attempts", 0) + 1

        if submitted_key != expected_key:
            if context["security_attempts"] >= 3:
                return self._nrc(NRC.EXCEEDED_ATTEMPTS)
            return self._nrc(NRC.INVALID_KEY)

        # Success: unlock security
        context["security_unlocked"] = True
        context.pop("security_seed", None)
        return UdsResponse(service_id=self.service_id, sub_function=SECURITY_LEVEL.LEVEL_1_SEND_KEY)
