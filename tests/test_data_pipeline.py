"""P2 数据管道集成测试

覆盖:
- InProcessBroker pub/sub + topic通配符匹配
- MqttPublisher/MqttSubscriber 消息收发
- TimeSeriesStore 批量写入 + 查询
- DataQueryAPI 多维过滤 + 统计摘要
- PipelineOrchestrator 端到端数据流
"""

import os
import sys
import time
import unittest
from pathlib import Path

# Add src to path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from data_pipeline.mqtt_bridge import InProcessBroker, MqttMessage, MqttPublisher, MqttSubscriber
from data_pipeline.pipeline_orchestrator import PipelineOrchestrator
from data_pipeline.query_api import DataQueryAPI
from data_pipeline.time_series_store import TimeSeriesStore


class TestInProcessBroker(unittest.TestCase):
    """进程内MQTT Broker测试"""

    def test_topic_exact_match(self):
        self.assertTrue(InProcessBroker._topic_matches("a/b/c", "a/b/c"))
        self.assertFalse(InProcessBroker._topic_matches("a/b/c", "a/b/d"))

    def test_topic_single_wildcard(self):
        self.assertTrue(InProcessBroker._topic_matches("a/+/c", "a/b/c"))
        self.assertTrue(InProcessBroker._topic_matches("a/+/c", "a/x/c"))
        self.assertFalse(InProcessBroker._topic_matches("a/+/c", "a/b/d"))

    def test_topic_multi_wildcard(self):
        self.assertTrue(InProcessBroker._topic_matches("a/#", "a/b/c"))
        self.assertTrue(InProcessBroker._topic_matches("a/#", "a/b"))
        self.assertTrue(InProcessBroker._topic_matches("#", "any/topic/here"))

    def test_publish_subscribe(self):
        broker = InProcessBroker()
        received = []

        broker.subscribe("test/topic", lambda msg: received.append(msg))
        broker.start()

        msg = MqttMessage(topic="test/topic", payload={"key": "value"})
        broker.publish(msg)

        time.sleep(0.3)  # Wait for dispatch thread
        broker.stop()

        self.assertEqual(len(received), 1)
        self.assertEqual(received[0].payload["key"], "value")

    def test_stats_tracking(self):
        broker = InProcessBroker()
        broker.start()

        msg = MqttMessage(topic="t", payload={})
        broker.publish(msg)
        broker.publish(msg)

        stats = broker.stats
        self.assertEqual(stats["published"], 2)
        broker.stop()


class TestMqttPublisherSubscriber(unittest.TestCase):
    """MQTT发布/订阅器测试"""

    def test_publish_decoded(self):
        broker = InProcessBroker()
        pub = MqttPublisher(broker, vehicle_id="test_car")

        signals = {"EngineSpeed": {"value": 1500.0, "unit": "rpm", "raw": 12000}}
        pub.publish_decoded("ENGINE_DATA_01", signals, timestamp=1700000000.0)

        self.assertEqual(pub.messages_published, 1)

    def test_publish_alert_is_counted_too(self):
        """回归测试：publish_alert 曾漏掉计数，messages_published 会少算所有告警

        PipelineOrchestrator 靠这个数字对外汇报发了多少条消息，少算等于把
        「告警有没有真的发出去」这件事瞒掉了。
        """
        broker = InProcessBroker()
        pub = MqttPublisher(broker, vehicle_id="test_car")

        pub.publish_decoded("ENGINE_DATA_01", {}, timestamp=1700000000.0)
        pub.publish_alert("cell_overvolt", {"MaxCellVoltage": 4.5}, severity="critical")

        self.assertEqual(pub.messages_published, 2)
        self.assertEqual(broker.stats["published"], 2)

    def test_subscriber_receives(self):
        broker = InProcessBroker()
        received = []

        sub = MqttSubscriber(broker, "vehicle/v1/can/decoded", lambda m: received.append(m))
        sub.start()
        broker.start()

        pub = MqttPublisher(broker, vehicle_id="v1")
        pub.publish_decoded("MSG", {"sig": {"value": 1.0}}, timestamp=time.time())

        time.sleep(0.3)
        broker.stop()

        self.assertEqual(sub.messages_received, 1)
        self.assertIn("signals", received[0].payload)


class TestTimeSeriesStore(unittest.TestCase):
    """时序存储测试"""

    def setUp(self):
        test_dir = Path(__file__).resolve().parent.parent / "data" / "_test_output"
        test_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = str(test_dir / f"test_ts_{id(self)}.db")
        self.store = TimeSeriesStore(db_path=self.db_path, batch_size=5)
        self.store.open()

    def tearDown(self):
        self.store.close()
        if os.path.exists(self.db_path):
            os.remove(self.db_path)

    def test_insert_and_flush(self):
        for i in range(10):
            self.store.insert_signal(
                timestamp=1700000000.0 + i,
                vehicle_id="v1",
                message_name="MSG",
                signal_name="Speed",
                value=float(i * 10),
                unit="km/h",
            )
        self.store.flush()
        self.assertEqual(self.store.total_signals, 10)
        self.assertEqual(self.store.pending_signals, 0)

    def test_batch_auto_flush(self):
        # batch_size=5, inserting 5 should trigger auto-flush
        for i in range(5):
            self.store.insert_signal(
                timestamp=1700000000.0 + i,
                vehicle_id="v1",
                message_name="MSG",
                signal_name="RPM",
                value=float(i),
            )
        # After hitting batch_size, buffer should be flushed
        self.assertEqual(self.store.pending_signals, 0)

    def test_alert_insert(self):
        self.store.insert_alert(
            timestamp=time.time(),
            vehicle_id="v1",
            alert_type="cell_overvolt",
            severity="critical",
            details={"cell_id": 3, "voltage": 4.35},
        )
        self.assertEqual(self.store.total_alerts, 1)

    def test_context_manager(self):
        test_dir = Path(__file__).resolve().parent.parent / "data" / "_test_output"
        db2 = str(test_dir / f"test_ctx_{id(self)}.db")
        with TimeSeriesStore(db_path=db2) as s:
            s.insert_signal(time.time(), "v1", "M", "S", 1.0)
            s.flush()
            self.assertEqual(s.total_signals, 1)


class TestDataQueryAPI(unittest.TestCase):
    """查询API测试"""

    def setUp(self):
        test_dir = Path(__file__).resolve().parent.parent / "data" / "_test_output"
        test_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = str(test_dir / f"test_query_{id(self)}.db")

        # Pre-populate data
        store = TimeSeriesStore(db_path=self.db_path, batch_size=2)
        store.open()
        base_ts = 1700000000.0
        for i in range(20):
            store.insert_signal(base_ts + i, "v1", "ENGINE", "Speed", float(i * 5), "km/h")
            store.insert_signal(base_ts + i, "v1", "BMS", "SOC", 80.0 - i * 0.5, "%")
        store.insert_alert(base_ts + 10, "v1", "overtemp", "warning", {"temp": 65})
        store.flush()
        store.close()

        self.api = DataQueryAPI(db_path=self.db_path)
        self.api.open()

    def tearDown(self):
        self.api.close()
        if os.path.exists(self.db_path):
            os.remove(self.db_path)

    def test_query_all(self):
        rows = self.api.query_signals()
        self.assertEqual(len(rows), 40)  # 20 Speed + 20 SOC

    def test_query_by_signal_name(self):
        rows = self.api.query_signals(signal_names=["Speed"])
        self.assertEqual(len(rows), 20)
        self.assertTrue(all(r["signal_name"] == "Speed" for r in rows))

    def test_query_by_time_range(self):
        rows = self.api.query_signals(start_time=1700000005.0, end_time=1700000010.0)
        self.assertTrue(all(1700000005.0 <= r["timestamp"] <= 1700000010.0 for r in rows))

    def test_query_with_limit(self):
        rows = self.api.query_signals(limit=5)
        self.assertEqual(len(rows), 5)

    def test_signal_summary(self):
        summary = self.api.get_signal_summary("Speed")
        self.assertEqual(summary["sample_count"], 20)
        self.assertEqual(summary["min"], 0.0)
        self.assertEqual(summary["max"], 95.0)

    def test_list_available_signals(self):
        signals = self.api.list_available_signals()
        names = {s["signal_name"] for s in signals}
        self.assertIn("Speed", names)
        self.assertIn("SOC", names)

    def test_query_alerts(self):
        alerts = self.api.query_alerts()
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["alert_type"], "overtemp")


class TestPipelineOrchestrator(unittest.TestCase):
    """端到端管道编排测试"""

    def test_full_pipeline_flow(self):
        test_dir = Path(__file__).resolve().parent.parent / "data" / "_test_output"
        test_dir.mkdir(parents=True, exist_ok=True)
        db_path = str(test_dir / f"test_pipeline_{id(self)}.db")

        broker = InProcessBroker()
        store = TimeSeriesStore(db_path=db_path, batch_size=3)

        pipeline = PipelineOrchestrator(broker=broker, store=store, vehicle_id="test_v")
        pipeline.start()

        # Simulate 10 decoded frames
        base_ts = 1700000000.0
        for i in range(10):
            pipeline.on_decoded_frame(
                message_name="ENGINE_DATA_01",
                signals={
                    "EngineSpeed": {
                        "value": float(1000 + i * 100),
                        "unit": "rpm",
                        "raw": 1000 + i * 100,
                    },
                    "EngineCoolantTemp": {"value": 80.0 + i, "unit": "degC", "raw": 80 + i},
                },
                timestamp=base_ts + i,
            )

        # Inject one alert
        pipeline.on_alert("cell_overvolt", {"cell": 3, "voltage": 4.2}, severity="critical")

        # Wait for async processing
        time.sleep(0.5)
        pipeline.store.flush()

        # Verify data landed in store
        self.assertEqual(store.total_signals, 20)  # 10 frames × 2 signals
        self.assertEqual(store.total_alerts, 1)

        # Verify via query API
        api = DataQueryAPI(db_path=db_path)
        api.open()
        speed_rows = api.query_signals(signal_names=["EngineSpeed"])
        self.assertEqual(len(speed_rows), 10)

        alerts = api.query_alerts()
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["severity"], "critical")
        api.close()

        pipeline.stop()
        if os.path.exists(db_path):
            os.remove(db_path)

    def test_pipeline_context_manager(self):
        test_dir = Path(__file__).resolve().parent.parent / "data" / "_test_output"
        test_dir.mkdir(parents=True, exist_ok=True)
        db_path = str(test_dir / f"test_ctx_pipe_{id(self)}.db")

        with PipelineOrchestrator(store=TimeSeriesStore(db_path=db_path)) as p:
            p.on_decoded_frame("MSG", {"Sig": {"value": 42.0, "unit": "", "raw": 42}})
            time.sleep(0.3)
            p.store.flush()
            self.assertEqual(p.store.total_signals, 1)
        if os.path.exists(db_path):
            os.remove(db_path)


if __name__ == "__main__":
    unittest.main()
