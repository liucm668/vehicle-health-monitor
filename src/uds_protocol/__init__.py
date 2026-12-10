"""UDS诊断协议模块 (P5) - ISO 14229

实现车辆统一诊断服务(Unified Diagnostic Services)的核心功能。

架构:
  ┌─────────────────────────────────────────────┐
  │              UDS Client (Tester)             │
  │  send_request() → receive_response()         │
  └──────────────────┬──────────────────────────┘
                     │ UdsCanTransport (can_transport.py)
                     │   ISO-TP 分段/重组 (isotp.py, ISO 15765-2)
                     │ CAN Link: 实车 CANBusReader / 测试用假 Link
  ┌──────────────────▼──────────────────────────┐
  │           UDS Server (ECU Simulator)         │
  │  SessionManager + ServiceHandlers + DTCStore │
  │  总线侧由 UdsEcuCanNode 驱动                  │
  └─────────────────────────────────────────────┘

传输层可替换（P6）：
  UdsClient 只认 `process_request(raw: bytes) -> bytes` 这一个契约，
  EcuSimulator（进程内直连）与 UdsCanTransport（真 CAN + ISO-TP）都满足它，
  所以从单测切到实车不用改任何上层代码。isotp / can_transport 两个模块
  都不 import python-can，缺硬件也能完整测试。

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

from .can_transport import CanBusReaderLink, CanLink, UdsCanTransport, UdsEcuCanNode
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
from .isotp import (
    CAN_CLASSIC_DLC,
    CANFD_MAX_DLC,
    IsoTp,
    IsoTpConfig,
    IsoTpError,
    IsoTpFrameType,
    IsoTpProtocolError,
    IsoTpTimeoutError,
    describe_frame,
    reassemble_frames,
    segment_payload,
)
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
from .uds_client import UdsClient, UdsTransport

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
    "UdsClient", "UdsTransport",
    # ISO-TP 传输层 (P6)
    "IsoTp", "IsoTpConfig", "IsoTpFrameType",
    "IsoTpError", "IsoTpProtocolError", "IsoTpTimeoutError",
    "CAN_CLASSIC_DLC", "CANFD_MAX_DLC",
    "segment_payload", "reassemble_frames", "describe_frame",
    "CanLink", "CanBusReaderLink", "UdsCanTransport", "UdsEcuCanNode",
]
