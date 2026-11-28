"""ECU模拟器 - UDS服务端

模拟一个真实的BMS ECU，处理来自Tester的UDS请求。

用法:
    ecu = EcuSimulator()
    response = ecu.process_request(raw_bytes)

支持的完整服务链:
    Tester → DiagnosticSessionControl(Extended) → ReadDTCInformation → ClearDTC
    Tester → SecurityAccess(seed→key) → WriteDataByIdentifier
"""

from __future__ import annotations

from typing import Optional

from .constants import SID, NRC
from .message import UdsRequest, UdsResponse, NegativeResponse, parse_response
from .session_manager import SessionManager
from .dtc_store import DTCStore
from .services import (
    BaseService,
    DiagnosticSessionControlService,
    ECUResetService,
    ReadDataByIdentifierService,
    ReadDTCInformationService,
    ClearDiagnosticInformationService,
    TesterPresentService,
    SecurityAccessService,
)


class EcuSimulator:
    """BMS ECU模拟器

    Attributes:
        session: 会话管理器
        dtc_store: DTC存储
        context: 共享上下文(DID数据库、安全状态等)
    """

    def __init__(self, load_sample_dtcs: bool = True):
        self.session = SessionManager()
        self.dtc_store = DTCStore()
        self.context: dict = {
            "did_database": {},
            "security_unlocked": False,
            "last_reset_time": None,
            "last_reset_type": None,
        }

        # Register service handlers
        self._services: dict[int, BaseService] = {}
        self._register_default_services()

        if load_sample_dtcs:
            self.dtc_store.add_sample_dtcs()

    def _register_default_services(self) -> None:
        services = [
            DiagnosticSessionControlService(),
            ECUResetService(),
            ReadDataByIdentifierService(),
            ReadDTCInformationService(),
            ClearDiagnosticInformationService(),
            TesterPresentService(),
            SecurityAccessService(),
        ]
        for svc in services:
            self._services[svc.service_id] = svc

    def register_service(self, service: BaseService) -> None:
        """注册自定义服务处理器"""
        self._services[service.service_id] = service

    def process_request(self, raw: bytes) -> bytes:
        """处理原始UDS请求字节，返回响应字节

        这是ECU的主入口点，对应真实ECU中CAN TP接收后的处理流程。
        """
        try:
            request = UdsRequest.from_bytes(raw)
        except ValueError as e:
            # Malformed request → General Reject
            nrc = NegativeResponse(rejected_service_id=raw[0] if raw else 0x00, nrc=NRC.GENERAL_REJECT.value)
            return nrc.to_bytes()

        return self.handle_request(request).to_bytes()

    def handle_request(self, request: UdsRequest) -> UdsResponse | NegativeResponse:
        """处理解析后的UDS请求"""
        sid = request.service_id

        # Check if service is supported
        if sid not in self._services:
            return NegativeResponse(
                rejected_service_id=sid,
                nrc=NRC.SERVICE_NOT_SUPPORTED.value,
                description=NRC.SERVICE_NOT_SUPPORTED.name,
            )

        # Update session activity (except for DiagnosticSessionControl itself)
        if sid != SID.DIAGNOSTIC_SESSION_CONTROL:
            self.session.update_activity()

        # Dispatch to handler
        handler = self._services[sid]
        result = handler.handle(request, self.session, self.dtc_store, self.context)

        # TesterPresent with suppressPosRspMsgIndicationBit returns None
        if result is None:
            # Return a dummy positive response (caller should check)
            return UdsResponse(service_id=sid, sub_function=0x00)

        return result

    @property
    def supported_services(self) -> list[int]:
        return sorted(self._services.keys())

    @property
    def status(self) -> dict:
        return {
            "session": self.session.session_name,
            "session_duration": round(self.session.session_duration, 1),
            "dtc_count": self.dtc_store.count,
            "confirmed_dtcs": self.dtc_store.confirmed_count,
            "security_unlocked": self.context.get("security_unlocked", False),
            "supported_services": len(self._services),
        }
