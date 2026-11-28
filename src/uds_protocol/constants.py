"""UDS协议常量定义 (ISO 14229-1)

所有常量均对应标准中的定义值。
面试时可引用具体章节号展示专业度。
"""

from enum import IntEnum


class SID(IntEnum):
    """Service Identifier (服务标识符)"""
    DIAGNOSTIC_SESSION_CONTROL = 0x10  # §9.2
    ECU_RESET = 0x11                   # §9.3
    SECURITY_ACCESS = 0x27             # §9.11
    COMMUNICATION_CONTROL = 0x28       # §9.12
    TESTER_PRESENT = 0x3E              # §9.28
    READ_DATA_BY_IDENTIFIER = 0x22     # §9.18
    WRITE_DATA_BY_IDENTIFIER = 0x2E    # §9.23
    READ_DTC_INFORMATION = 0x19        # §9.5
    CLEAR_DIAGNOSTIC_INFORMATION = 0x14  # §9.4
    INPUT_OUTPUT_CONTROL = 0x2F        # §9.24
    ROUTINE_CONTROL = 0x31             # §9.26


class NRC(IntEnum):
    """Negative Response Code (否定响应码)"""
    POSITIVE_RESPONSE = 0x00           # 正响应(非NRC)
    GENERAL_REJECT = 0x10              # 一般拒绝
    SERVICE_NOT_SUPPORTED = 0x11       # 服务不支持
    SUBFUNCTION_NOT_SUPPORTED = 0x12   # 子功能不支持
    INCORRECT_LENGTH = 0x13            # 消息长度不正确
    CONDITIONS_NOT_CORRECT = 0x22      # 条件不满足
    REQUEST_SEQUENCE_ERROR = 0x24      # 请求序列错误
    NO_RESPONSE_FROM_SUBNET = 0x37     # 子网无响应
    RESPONSE_PENDING = 0x78            # 响应挂起
    BUSY_REPEAT_REQUEST = 0x21         # 忙，请重试
    SECURITY_ACCESS_DENIED = 0x33      # 安全访问被拒
    INVALID_KEY = 0x35                 # 密钥无效
    EXCEEDED_ATTEMPTS = 0x36           # 超过尝试次数
    REQUIRED_TIME_DELAY_NOT_EXPIRED = 0x37  # 延时未到


class SESSION_TYPE(IntEnum):
    """Diagnostic Session Type (诊断会话类型)"""
    DEFAULT = 0x01          # 默认会话
    PROGRAMMING = 0x02      # 编程会话
    EXTENDED = 0x03         # 扩展诊断会话
    SAFETY_SYSTEM = 0x04    # 安全系统会话


class RESET_TYPE(IntEnum):
    """ECU Reset Type (复位类型)"""
    HARD_RESET = 0x01           # 硬复位
    KEY_OFF_ON_RESET = 0x02     # 钥匙关开复位
    SOFT_RESET = 0x03           # 软复位


class DTC_SUBFUNCTION(IntEnum):
    """ReadDTCInformation 子功能"""
    REPORT_NUMBER_OF_DTC = 0x01             # 报告DTC数量
    REPORT_DTC_BY_STATUS_MASK = 0x02        # 按状态掩码报告
    REPORT_SUPPORTED_DTC = 0x0A             # 报告支持的DTC
    REPORT_DTC_EXTENDED_DATA_RECORD = 0x06  # 报告扩展数据
    REPORT_WWHL_DTC_BY_STATUS_MASK = 0x15   # 按状态掩码报告(WWH-OBD)


class SECURITY_LEVEL(IntEnum):
    """Security Access Level (安全访问级别)"""
    LEVEL_1_REQUEST_SEED = 0x01
    LEVEL_1_SEND_KEY = 0x02
    LEVEL_2_REQUEST_SEED = 0x03
    LEVEL_2_SEND_KEY = 0x04


# Positive response SID = request SID + 0x40
POSITIVE_RESPONSE_OFFSET = 0x40

# Default session timeout (seconds)
DEFAULT_SESSION_TIMEOUT = 10.0
EXTENDED_SESSION_TIMEOUT = 30.0
