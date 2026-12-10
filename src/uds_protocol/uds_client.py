"""UDS客户端 (Tester/诊断仪)

封装常用UDS操作为高层API，隐藏底层字节拼接细节。

传输层是可替换的：UdsClient 只认 `process_request(raw: bytes) -> bytes` 这一个契约，
所以既能进程内直连 EcuSimulator（教学/单测，零依赖），也能挂到真实 CAN 总线上
（传 UdsCanTransport，走 ISO-TP 分段）。上层这 167 行代码一行都不用改。

用法:
    # 进程内直连
    client = UdsClient(EcuSimulator())

    # 真实总线
    link = CanBusReaderLink(CANBusReader(interface="slcan", channel="COM3"))
    client = UdsClient(UdsCanTransport(link))

    client.switch_session(SESSION_TYPE.EXTENDED)
    dtcs = client.read_dtcs_by_status(0xFF)
    client.clear_all_dtcs()
"""

from __future__ import annotations

import struct
from typing import Any, Protocol, runtime_checkable

from .constants import DTC_SUBFUNCTION, SECURITY_LEVEL, SID
from .message import NegativeResponse, UdsRequest, UdsResponse, parse_response


@runtime_checkable
class UdsTransport(Protocol):
    """UDS 传输层的最小契约：字节进，字节出。

    EcuSimulator.process_request 与 UdsCanTransport.process_request 都是这个形状，
    所以两者可以互换塞给 UdsClient。用 Protocol（结构化类型）而不是继承，
    是为了让 uds_client 不必 import can_transport —— 否则单测里想直连 ECU
    也会被迫把 python-can 拉进依赖图。
    """

    def process_request(self, raw: bytes) -> bytes:
        """发送一帧原始 UDS 请求字节，返回原始响应字节"""
        ...


class UdsClient:
    """UDS诊断客户端

    Args:
        transport: 任何实现 `process_request(raw: bytes) -> bytes` 的对象。
            教学与单测传 `EcuSimulator`（进程内直连）；
            实车/实总线传 `UdsCanTransport`（经 ISO-TP 分段收发）。
    """

    def __init__(self, transport: UdsTransport):
        self.transport = transport
        # 保留旧属性名：scripts/uds_demo.py 与教学文档里的示例都写 client.ecu，
        # 而且 "把请求交给 ECU" 这个语义本身也没错，只是 ECU 现在可能在总线另一端
        self.ecu = transport
        self._last_request: UdsRequest | None = None
        self._last_response: UdsResponse | NegativeResponse | None = None

    def send(self, request: UdsRequest) -> UdsResponse | NegativeResponse:
        """发送UDS请求并返回响应"""
        self._last_request = request
        raw_resp = self.transport.process_request(request.to_bytes())
        response = parse_response(raw_resp)
        self._last_response = response
        return response

    # ─── High-Level Operations ──────────────────────────────

    def switch_session(self, session_type: int) -> bool:
        """切换诊断会话

        Returns: True if successful
        """
        req = UdsRequest(service_id=SID.DIAGNOSTIC_SESSION_CONTROL, sub_function=session_type)
        resp = self.send(req)
        return isinstance(resp, UdsResponse)

    def read_vin(self) -> str | None:
        """读取VIN码 (DID=0xF190)"""
        return self.read_did(0xF190)

    def read_did(self, did: int) -> str | None:
        """读取数据标识符"""
        data = struct.pack(">H", did)
        req = UdsRequest(service_id=SID.READ_DATA_BY_IDENTIFIER, sub_function=0x00, data=data)
        resp = self.send(req)

        if isinstance(resp, UdsResponse) and len(resp.data) >= 2:
            # Skip DID echo (2 bytes), return rest as string
            value_bytes = resp.data[2:]
            try:
                return value_bytes.decode("ascii")
            except UnicodeDecodeError:
                return value_bytes.hex()
        return None

    def read_number_of_dtcs(self, status_mask: int = 0xFF) -> int:
        """读取DTC数量"""
        req = UdsRequest(
            service_id=SID.READ_DTC_INFORMATION,
            sub_function=DTC_SUBFUNCTION.REPORT_NUMBER_OF_DTC,
            data=bytes([status_mask]),
        )
        resp = self.send(req)

        if isinstance(resp, UdsResponse) and len(resp.data) >= 4:
            count = int(struct.unpack(">H", resp.data[2:4])[0])
            return count
        return -1

    def read_dtcs_by_status(self, status_mask: int = 0xFF) -> list[dict]:
        """按状态掩码读取DTC列表

        Returns: [{"dtc_code": int, "dtc_hex": str, "status": int}, ...]
        """
        req = UdsRequest(
            service_id=SID.READ_DTC_INFORMATION,
            sub_function=DTC_SUBFUNCTION.REPORT_DTC_BY_STATUS_MASK,
            data=bytes([status_mask]),
        )
        resp = self.send(req)

        dtcs = []
        if isinstance(resp, UdsResponse) and len(resp.data) >= 1:
            # Skip statusAvailabilityMask (1 byte)
            payload = resp.data[1:]
            while len(payload) >= 4:
                dtc_code = int.from_bytes(payload[:3], byteorder="big")
                status = payload[3]
                dtcs.append({
                    "dtc_code": dtc_code,
                    "dtc_hex": f"0x{dtc_code:06X}",
                    "status": status,
                })
                payload = payload[4:]
        return dtcs

    def clear_all_dtcs(self) -> bool:
        """清除所有DTC"""
        req = UdsRequest(
            service_id=SID.CLEAR_DIAGNOSTIC_INFORMATION,
            sub_function=0x00,
            data=b"\xFF\xFF\xFF",  # All groups
        )
        resp = self.send(req)
        return isinstance(resp, UdsResponse)

    def tester_present(self, suppress_response: bool = False) -> bool:
        """发送TesterPresent保持会话"""
        sub_func = 0x80 if suppress_response else 0x00
        req = UdsRequest(service_id=SID.TESTER_PRESENT, sub_function=sub_func)
        resp = self.send(req)
        return isinstance(resp, UdsResponse)

    def security_access_request_seed(
        self, level: int = SECURITY_LEVEL.LEVEL_1_REQUEST_SEED
    ) -> int | None:
        """请求安全访问种子"""
        req = UdsRequest(service_id=SID.SECURITY_ACCESS, sub_function=level)
        resp = self.send(req)

        if isinstance(resp, UdsResponse) and len(resp.data) >= 4:
            seed = int(struct.unpack(">I", resp.data[:4])[0])
            return seed
        return None

    def security_access_send_key(
        self, key: int, level: int = SECURITY_LEVEL.LEVEL_1_SEND_KEY
    ) -> bool:
        """发送安全访问密钥"""
        key_bytes = struct.pack(">I", key)
        req = UdsRequest(service_id=SID.SECURITY_ACCESS, sub_function=level, data=key_bytes)
        resp = self.send(req)
        return isinstance(resp, UdsResponse)

    def ecu_reset(self, reset_type: int = 0x01) -> bool:
        """ECU复位"""
        req = UdsRequest(service_id=SID.ECU_RESET, sub_function=reset_type)
        resp = self.send(req)
        return isinstance(resp, UdsResponse)

    @property
    def last_exchange(self) -> dict:
        """获取最后一次请求/响应对"""
        result: dict[str, Any] = {}
        if self._last_request:
            result["request"] = self._last_request.to_bytes().hex()
            result["service"] = self._last_request.service_name
        if self._last_response:
            result["response"] = self._last_response.to_bytes().hex()
            result["is_positive"] = self._last_response.is_positive
        return result
