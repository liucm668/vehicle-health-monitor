"""P5 UDS诊断协议测试

覆盖:
- 消息序列化/反序列化
- 会话管理(切换/超时/复位)
- DTC存储(添加/查询/清除/状态过滤)
- 各UDS服务处理
- ECU模拟器端到端
- UDS Client高层API
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from uds_protocol.constants import DTC_SUBFUNCTION, NRC, RESET_TYPE, SESSION_TYPE, SID
from uds_protocol.dtc_store import DTCEntry, DTCStatus, DTCStore
from uds_protocol.ecu_simulator import EcuSimulator
from uds_protocol.message import NegativeResponse, UdsRequest, UdsResponse, parse_response
from uds_protocol.session_manager import SessionManager
from uds_protocol.uds_client import UdsClient


class TestUdsMessage(unittest.TestCase):
    """UDS消息序列化测试"""

    def test_request_roundtrip(self):
        req = UdsRequest(service_id=0x10, sub_function=0x03, data=b"\xAB\xCD")
        raw = req.to_bytes()
        parsed = UdsRequest.from_bytes(raw)
        self.assertEqual(parsed.service_id, 0x10)
        self.assertEqual(parsed.sub_function, 0x03)
        self.assertEqual(parsed.data, b"\xAB\xCD")

    def test_positive_response_roundtrip(self):
        resp = UdsResponse(service_id=0x10, sub_function=0x03, data=b"\x00\x19")
        raw = resp.to_bytes()
        self.assertEqual(raw[0], 0x50)  # 0x10 + 0x40
        parsed = UdsResponse.from_bytes(raw)
        self.assertEqual(parsed.service_id, 0x10)
        self.assertTrue(parsed.is_positive)

    def test_negative_response_roundtrip(self):
        nrc = NegativeResponse(rejected_service_id=0x22, nrc=NRC.CONDITIONS_NOT_CORRECT.value)
        raw = nrc.to_bytes()
        self.assertEqual(raw[0], 0x7F)
        parsed = NegativeResponse.from_bytes(raw)
        self.assertEqual(parsed.rejected_service_id, 0x22)
        self.assertEqual(parsed.nrc, NRC.CONDITIONS_NOT_CORRECT.value)
        self.assertFalse(parsed.is_positive)

    def test_parse_response_auto_detect(self):
        pos_raw = bytes([0x50, 0x01, 0x00, 0x19])
        neg_raw = bytes([0x7F, 0x22, 0x22])
        self.assertIsInstance(parse_response(pos_raw), UdsResponse)
        self.assertIsInstance(parse_response(neg_raw), NegativeResponse)

    def test_request_too_short_raises(self):
        with self.assertRaises(ValueError):
            UdsRequest.from_bytes(b"\x10")


class TestSessionManager(unittest.TestCase):
    """会话管理器测试"""

    def test_default_session_on_init(self):
        sm = SessionManager()
        self.assertEqual(sm.current_session, SESSION_TYPE.DEFAULT)

    def test_switch_to_extended(self):
        sm = SessionManager()
        self.assertTrue(sm.switch_session(SESSION_TYPE.EXTENDED))
        self.assertEqual(sm.current_session, SESSION_TYPE.EXTENDED)

    def test_invalid_session_rejected(self):
        sm = SessionManager()
        self.assertFalse(sm.switch_session(0xFF))
        self.assertEqual(sm.current_session, SESSION_TYPE.DEFAULT)

    def test_reset_returns_default(self):
        sm = SessionManager()
        sm.switch_session(SESSION_TYPE.EXTENDED)
        sm.reset()
        self.assertEqual(sm.current_session, SESSION_TYPE.DEFAULT)

    def test_is_in_extended_session(self):
        sm = SessionManager()
        self.assertFalse(sm.is_in_extended_session())
        sm.switch_session(SESSION_TYPE.EXTENDED)
        self.assertTrue(sm.is_in_extended_session())


class TestDTCStore(unittest.TestCase):
    """DTC存储测试"""

    def test_add_and_get_dtc(self):
        store = DTCStore()
        entry = DTCEntry(dtc_code=0x0A0800, status_mask=DTCStatus.CONFIRMED)
        store.add_dtc(entry)
        self.assertEqual(store.count, 1)
        retrieved = store.get_dtc(0x0A0800)
        self.assertIsNotNone(retrieved)
        self.assertEqual(retrieved.dtc_code, 0x0A0800)

    def test_filter_by_status(self):
        store = DTCStore()
        store.add_dtc(DTCEntry(dtc_code=0x0A0800, status_mask=DTCStatus.CONFIRMED))
        store.add_dtc(DTCEntry(dtc_code=0x0A1F00, status_mask=DTCStatus.PENDING))
        confirmed = store.get_dtcs_by_status(DTCStatus.CONFIRMED)
        self.assertEqual(len(confirmed), 1)
        pending = store.get_dtcs_by_status(DTCStatus.PENDING)
        self.assertEqual(len(pending), 1)

    def test_clear_all(self):
        store = DTCStore()
        store.add_sample_dtcs()
        count_before = store.count
        self.assertGreater(count_before, 0)
        cleared = store.clear_all()
        self.assertEqual(cleared, count_before)  # Returns pre-clear count
        self.assertEqual(store.count, 0)  # Store is now empty

    def test_dtc_occurrence_count(self):
        store = DTCStore()
        entry = DTCEntry(dtc_code=0x0A0800)
        store.add_dtc(entry)
        store.add_dtc(DTCEntry(dtc_code=0x0A0800))  # Same DTC again
        retrieved = store.get_dtc(0x0A0800)
        self.assertEqual(retrieved.occurrence_count, 2)

    def test_dtc_bytes_encoding(self):
        entry = DTCEntry(dtc_code=0x0A0800)
        self.assertEqual(entry.dtc_bytes, b"\x0A\x08\x00")


class TestEcuSimulator(unittest.TestCase):
    """ECU模拟器测试"""

    def setUp(self):
        self.ecu = EcuSimulator(load_sample_dtcs=True)

    def test_unsupported_service(self):
        resp = self.ecu.handle_request(UdsRequest(service_id=0xFF, sub_function=0x00))
        self.assertIsInstance(resp, NegativeResponse)
        self.assertEqual(resp.nrc, NRC.SERVICE_NOT_SUPPORTED.value)

    def test_diagnostic_session_control(self):
        req = UdsRequest(
            service_id=SID.DIAGNOSTIC_SESSION_CONTROL, sub_function=SESSION_TYPE.EXTENDED
        )
        resp = self.ecu.handle_request(req)
        self.assertIsInstance(resp, UdsResponse)
        self.assertEqual(self.ecu.session.current_session, SESSION_TYPE.EXTENDED)

    def test_read_vin(self):
        import struct
        data = struct.pack(">H", 0xF190)
        req = UdsRequest(service_id=SID.READ_DATA_BY_IDENTIFIER, sub_function=0x00, data=data)
        resp = self.ecu.handle_request(req)
        self.assertIsInstance(resp, UdsResponse)
        vin = resp.data[2:].decode("ascii")
        self.assertIn("LSV", vin)

    def test_read_did_not_found(self):
        import struct
        data = struct.pack(">H", 0xFFFF)
        req = UdsRequest(service_id=SID.READ_DATA_BY_IDENTIFIER, sub_function=0x00, data=data)
        resp = self.ecu.handle_request(req)
        self.assertIsInstance(resp, NegativeResponse)

    def test_read_number_of_dtcs(self):
        req = UdsRequest(
            service_id=SID.READ_DTC_INFORMATION,
            sub_function=DTC_SUBFUNCTION.REPORT_NUMBER_OF_DTC,
            data=bytes([0xFF]),
        )
        resp = self.ecu.handle_request(req)
        self.assertIsInstance(resp, UdsResponse)
        import struct
        count = struct.unpack(">H", resp.data[2:4])[0]
        self.assertEqual(count, 4)  # Sample DTCs

    def test_ecu_reset_requires_extended_session(self):
        req = UdsRequest(service_id=SID.ECU_RESET, sub_function=RESET_TYPE.HARD_RESET)
        resp = self.ecu.handle_request(req)
        self.assertIsInstance(resp, NegativeResponse)
        self.assertEqual(resp.nrc, NRC.CONDITIONS_NOT_CORRECT.value)

    def test_ecu_reset_in_extended_session(self):
        # Switch to extended first
        self.ecu.handle_request(
            UdsRequest(
                service_id=SID.DIAGNOSTIC_SESSION_CONTROL, sub_function=SESSION_TYPE.EXTENDED
            )
        )
        req = UdsRequest(service_id=SID.ECU_RESET, sub_function=RESET_TYPE.HARD_RESET)
        resp = self.ecu.handle_request(req)
        self.assertIsInstance(resp, UdsResponse)

    def test_clear_dtc_requires_extended_session(self):
        req = UdsRequest(
            service_id=SID.CLEAR_DIAGNOSTIC_INFORMATION, sub_function=0x00, data=b"\xFF\xFF\xFF"
        )
        resp = self.ecu.handle_request(req)
        self.assertIsInstance(resp, NegativeResponse)

    def test_tester_present(self):
        req = UdsRequest(service_id=SID.TESTER_PRESENT, sub_function=0x00)
        resp = self.ecu.handle_request(req)
        self.assertIsInstance(resp, UdsResponse)

    def test_process_request_bytes_interface(self):
        """Test raw bytes interface"""
        raw = bytes([0x10, 0x03])  # DiagnosticSessionControl Extended
        resp_bytes = self.ecu.process_request(raw)
        self.assertEqual(resp_bytes[0], 0x50)  # Positive response


class TestUdsClient(unittest.TestCase):
    """UDS客户端高层API测试"""

    def setUp(self):
        self.ecu = EcuSimulator(load_sample_dtcs=True)
        self.client = UdsClient(self.ecu)

    def test_switch_session(self):
        self.assertTrue(self.client.switch_session(SESSION_TYPE.EXTENDED))
        self.assertEqual(self.ecu.session.current_session, SESSION_TYPE.EXTENDED)

    def test_read_vin(self):
        vin = self.client.read_vin()
        self.assertIsNotNone(vin)
        self.assertIn("LSV", vin)

    def test_read_number_of_dtcs(self):
        count = self.client.read_number_of_dtcs(0xFF)
        self.assertEqual(count, 4)

    def test_read_dtcs_by_status(self):
        dtcs = self.client.read_dtcs_by_status(0xFF)
        self.assertEqual(len(dtcs), 4)
        for dtc in dtcs:
            self.assertIn("dtc_code", dtc)
            self.assertIn("dtc_hex", dtc)

    def test_clear_all_dtcs(self):
        self.client.switch_session(SESSION_TYPE.EXTENDED)
        self.assertTrue(self.client.clear_all_dtcs())
        self.assertEqual(self.ecu.dtc_store.count, 0)

    def test_tester_present(self):
        self.assertTrue(self.client.tester_present())

    def test_security_access_flow(self):
        seed = self.client.security_access_request_seed()
        self.assertIsNotNone(seed)
        key = seed ^ 0xA5A5A5A5
        self.assertTrue(self.client.security_access_send_key(key))

    def test_security_access_wrong_key(self):
        self.client.security_access_request_seed()
        self.assertFalse(self.client.security_access_send_key(0xDEADBEEF))

    def test_last_exchange_tracking(self):
        self.client.read_vin()
        exchange = self.client.last_exchange
        self.assertIn("request", exchange)
        self.assertIn("response", exchange)
        self.assertTrue(exchange["is_positive"])


if __name__ == "__main__":
    unittest.main()
