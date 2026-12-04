"""UDS诊断协议模块 (P5) - ISO 14229

实现车辆统一诊断服务(Unified Diagnostic Services)的核心功能。

架构:
  ┌─────────────────────────────────────────────┐
  │              UDS Client (Tester)             │
  │  send_request() → receive_response()         │
  └──────────────────┬──────────────────────────┘
                     │ CAN Transport Layer
  ┌──────────────────▼──────────────────────────┐
  │           UDS Server (ECU Simulator)         │
  │  SessionManager + ServiceHandlers + DTCStore │
  └─────────────────────────────────────────────┘

支持的服务:
  0x10 DiagnosticSessionControl  - 会话切换
  0x11 ECUReset                 - ECU复位
  0x19 ReadDTCInformation       - 读取故障码
  0x14 ClearDiagnosticInformation - 清除故障码
  0x22 ReadDataByIdentifier     - 读取标识符数据
  0x27 SecurityAccess           - 安全访问(种子/密钥)
  0x3E TesterPresent            - 保持会话活跃

为什么学UDS?
- 所有OEM/Tier1的诊断工具都基于UDS
- 面试高频考点: 会话管理、安全访问、NRC(否定响应码)
- 与P1-P4联动: DTC可由异常检测模块自动生成
"""

from .constants import (
    DTC_SUBFUNCTION,
    NRC,
    RESET_TYPE,
    SECURITY_LEVEL,
    SESSION_TYPE,
    SID,
)
from .dtc_store import DTCEntry, DTCStatus, DTCStore
from .ecu_simulator import EcuSimulator
from .message import NegativeResponse, UdsRequest, UdsResponse
from .services import (
    ClearDiagnosticInformationService,
    DiagnosticSessionControlService,
    ECUResetService,
    ReadDataByIdentifierService,
    ReadDTCInformationService,
    SecurityAccessService,
    TesterPresentService,
)
from .session_manager import SessionManager
from .uds_client import UdsClient

__all__ = [
    "SID", "NRC", "SESSION_TYPE", "RESET_TYPE",
    "DTC_SUBFUNCTION", "SECURITY_LEVEL",
    "UdsRequest", "UdsResponse", "NegativeResponse",
    "SessionManager",
    "DTCStore", "DTCEntry", "DTCStatus",
    "DiagnosticSessionControlService",
    "ECUResetService",
    "ReadDataByIdentifierService",
    "ReadDTCInformationService",
    "ClearDiagnosticInformationService",
    "TesterPresentService",
    "SecurityAccessService",
    "EcuSimulator",
    "UdsClient",
]
