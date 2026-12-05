"""MqttBroker（真实 paho-mqtt 适配器）测试

分三层，逐层逼近真实环境：

1. TestReasonIsSuccess          —— 纯函数，paho 1.x/2.x 结果码归一化
2. TestMqttBrokerWithoutPaho    —— 不装 paho 时的降级行为（惰性导入契约）
3. TestMqttBrokerWithFakePaho   —— 用假的 paho Client 驱动回调，覆盖全部状态机分支
4. TestMqttBrokerRealTcp        —— 用 amqtt 起一个进程内真 broker，走真实 TCP 端到端

第 4 层需要 amqtt（`pip install amqtt`，见 pyproject 的 testbroker extra）；
没装时整类 skip，前三层不依赖任何第三方库，任何环境都能跑。
"""

import asyncio
import contextlib
import json
import logging
import socket
import sys
import threading
import time
import types
import unittest
import warnings
from importlib.util import find_spec
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.data_pipeline.mqtt_bridge import (  # noqa: E402
    InProcessBroker,
    MessageBroker,
    MqttMessage,
    MqttPublisher,
    MqttSubscriber,
)
from src.data_pipeline.mqtt_real_broker import MqttBroker, _reason_is_success  # noqa: E402

HAS_PAHO = find_spec("paho.mqtt.client") is not None
HAS_AMQTT = find_spec("amqtt.broker") is not None


# ----------------------------------------------------------------------
# 假 paho：记录调用，让测试可以手动驱动 on_connect / on_message / on_disconnect
# ----------------------------------------------------------------------


class ReasonCode:
    """paho 2.x 的 ReasonCode 替身：真实对象用 .value 暴露数值"""

    def __init__(self, value: int):
        self.value = value

    def __repr__(self) -> str:
        return f"ReasonCode({self.value})"


class FakePahoClient:
    """paho.mqtt.client.Client 的替身"""

    instances: list["FakePahoClient"] = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.on_connect = None
        self.on_message = None
        self.on_disconnect = None
        self.published: list[tuple] = []
        self.subscribed: list[tuple] = []
        self.connect_calls: list[tuple] = []
        self.username_pw = None
        self.loop_started = False
        self.loop_stopped = False
        self.disconnected = False
        # 测试可控开关
        self.auto_connect = True
        self.loopback = False
        self.publish_raises: Exception | None = None
        FakePahoClient.instances.append(self)

    def username_pw_set(self, username, password):
        self.username_pw = (username, password)

    def connect_async(self, host, port, keepalive):
        self.connect_calls.append((host, port, keepalive))

    def loop_start(self):
        self.loop_started = True
        if self.auto_connect:
            # 模拟 broker 接受连接，用 paho 2.x VERSION2 的回调签名
            self.fire_connect(ReasonCode(0), api_version=2)

    def loop_stop(self):
        self.loop_stopped = True

    def disconnect(self):
        self.disconnected = True
        if self.on_disconnect is not None:
            self.on_disconnect(self, None, ReasonCode(0))

    def publish(self, topic, payload=None, qos=0, retain=False, properties=None):
        if self.publish_raises is not None:
            raise self.publish_raises
        self.published.append((topic, payload, qos, retain))
        if self.loopback:
            # 真 broker 会把消息投回订阅者；替身默认只记录，打开这个开关即可模拟投递。
            # 本地 _on_message 里有 topic_matches 过滤，所以效果与 broker 端过滤一致。
            self.fire_message(topic, payload)
        return object()

    def subscribe(self, topic, qos=0, options=None, properties=None):
        self.subscribed.append((topic, qos))
        return (0, len(self.subscribed))

    # --- 测试驱动用的辅助 ---

    def fire_connect(self, reason, api_version: int = 2):
        """触发 on_connect，可选 1.x(flags, rc) 或 2.x(flags, reason_code, properties) 签名"""
        assert self.on_connect is not None, "MqttBroker.start() 没挂上 on_connect"
        if api_version == 1:
            value = getattr(reason, "value", reason)
            self.on_connect(self, None, {}, value)
        else:
            self.on_connect(self, None, {}, reason, None)

    def fire_disconnect(self, reason, api_version: int = 2):
        assert self.on_disconnect is not None
        if api_version == 1:
            value = getattr(reason, "value", reason)
            self.on_disconnect(self, None, value)
        else:
            self.on_disconnect(self, None, {}, reason, None)

    def fire_message(self, topic: str, payload):
        assert self.on_message is not None
        msg = types.SimpleNamespace(topic=topic, payload=payload, qos=0, retain=False)
        self.on_message(self, None, msg)


@contextlib.contextmanager
def fake_paho(api_version: int = 2):
    """把假的 paho.mqtt.client 塞进 sys.modules

    三层都塞（paho / paho.mqtt / paho.mqtt.client），这样
    `import paho.mqtt.client as mc` 一定命中替身而不是真库。
    """
    pkg = types.ModuleType("paho")
    pkg.__path__ = []  # type: ignore[attr-defined]
    mqtt_pkg = types.ModuleType("paho.mqtt")
    mqtt_pkg.__path__ = []  # type: ignore[attr-defined]
    mc = types.ModuleType("paho.mqtt.client")
    mc.Client = FakePahoClient  # type: ignore[attr-defined]
    if api_version == 2:
        mc.CallbackAPIVersion = types.SimpleNamespace(  # type: ignore[attr-defined]
            VERSION1="VERSION1", VERSION2="VERSION2"
        )

    FakePahoClient.instances.clear()
    with mock.patch.dict(
        sys.modules, {"paho": pkg, "paho.mqtt": mqtt_pkg, "paho.mqtt.client": mc}
    ):
        yield mc


# ----------------------------------------------------------------------
# 1. 结果码归一化
# ----------------------------------------------------------------------


class TestReasonIsSuccess(unittest.TestCase):
    """paho 1.x 给 int、2.x 给 ReasonCode，必须都能判对"""

    def test_int_zero_is_success(self):
        self.assertTrue(_reason_is_success(0))

    def test_nonzero_int_is_failure(self):
        self.assertFalse(_reason_is_success(1))
        self.assertFalse(_reason_is_success(7))  # 7 = connection lost

    def test_reason_code_object(self):
        self.assertTrue(_reason_is_success(ReasonCode(0)))
        self.assertFalse(_reason_is_success(ReasonCode(134)))

    def test_none_and_garbage_are_failure(self):
        self.assertFalse(_reason_is_success(None))
        self.assertFalse(_reason_is_success("not-a-code"))


# ----------------------------------------------------------------------
# 2. 没装 paho 时的降级行为（不门控，任何环境都跑）
# ----------------------------------------------------------------------


class TestMqttBrokerWithoutPaho(unittest.TestCase):
    def test_missing_paho_gives_install_hint(self):
        with mock.patch.dict(sys.modules, {"paho": None, "paho.mqtt": None,
                                           "paho.mqtt.client": None}):
            with self.assertRaises(ImportError) as ctx:
                MqttBroker().start()
        self.assertIn("pip install paho-mqtt", str(ctx.exception))

    def test_construction_does_not_import_paho(self):
        """构造必须零副作用：单机部署不该因为没装 paho 就 import 失败"""
        with mock.patch.dict(sys.modules, {"paho": None, "paho.mqtt": None,
                                           "paho.mqtt.client": None}):
            broker = MqttBroker(host="mqtt.example.com", port=8883)
        self.assertEqual(broker.host, "mqtt.example.com")
        self.assertEqual(broker.port, 8883)
        self.assertFalse(broker.is_connected)

    def test_stop_before_start_is_safe(self):
        MqttBroker().stop()  # 不该抛

    def test_stop_is_idempotent(self):
        broker = MqttBroker()
        broker.stop()
        broker.stop()

    def test_publish_before_start_counts_as_dropped(self):
        broker = MqttBroker()
        broker.publish(MqttMessage(topic="t", payload={"a": 1}))
        self.assertEqual(broker.stats["dropped"], 1)
        self.assertEqual(broker.stats["published"], 0)

    def test_repr_reports_state(self):
        broker = MqttBroker(host="h", port=1)
        self.assertIn("state=stopped", repr(broker))
        self.assertIn("h", repr(broker))

    def test_is_a_message_broker(self):
        """必须实现 MessageBroker ABC，否则不能直接换进 PipelineOrchestrator"""
        self.assertTrue(issubclass(MqttBroker, MessageBroker))

    def test_api_version_zero_before_start(self):
        self.assertEqual(MqttBroker().api_version, 0)


# ----------------------------------------------------------------------
# 3. 假 paho 驱动的状态机测试
# ----------------------------------------------------------------------


class TestMqttBrokerWithFakePaho(unittest.TestCase):
    def setUp(self):
        self._patcher = fake_paho(api_version=2)
        self._patcher.__enter__()
        self.broker = MqttBroker(
            host="mqtt.example.com",
            port=1883,
            client_id="vhm-test",
            connect_timeout=2.0,
        )
        self.broker.start()
        self.client = FakePahoClient.instances[-1]

    def tearDown(self):
        self.broker.stop()
        self._patcher.__exit__(None, None, None)

    # --- 连接 ---

    def test_start_connects_and_detects_paho_v2(self):
        self.assertTrue(self.broker.is_connected)
        self.assertEqual(self.broker.api_version, 2)
        self.assertEqual(self.client.connect_calls, [("mqtt.example.com", 1883, 60)])
        self.assertTrue(self.client.loop_started)
        self.assertEqual(self.client.kwargs["client_id"], "vhm-test")
        self.assertEqual(
            self.client.kwargs["callback_api_version"], "VERSION2"
        )  # 由 FakeCallbackAPIVersion 提供

    def test_stats_connected_flag(self):
        self.assertEqual(self.broker.stats["connected"], 1)
        self.assertGreaterEqual(self.broker.uptime, 0.0)

    def test_paho_v1_client_built_without_callback_api_version(self):
        with fake_paho(api_version=1):
            broker = MqttBroker(client_id="v1")
            broker.start()
            self.addCleanup(broker.stop)
            self.assertEqual(broker.api_version, 1)
            client = FakePahoClient.instances[-1]
            self.assertNotIn("callback_api_version", client.kwargs)

    def test_v1_on_connect_signature_is_understood(self):
        """paho 1.x 的 on_connect(client, userdata, flags, rc) 也要能识别成功/失败"""
        with fake_paho(api_version=1):
            broker = MqttBroker()
            broker.start()
            self.addCleanup(broker.stop)
            client = FakePahoClient.instances[-1]
            client.fire_disconnect(7, api_version=1)
            self.assertFalse(broker.is_connected)
            client.fire_connect(ReasonCode(0), api_version=1)
            self.assertTrue(broker.is_connected)

    def test_client_kwargs_passthrough(self):
        with fake_paho(api_version=2):
            broker = MqttBroker(client_kwargs={"transport": "websockets"})
            broker.start()
            self.addCleanup(broker.stop)
            self.assertEqual(
                FakePahoClient.instances[-1].kwargs["transport"], "websockets"
            )

    def test_credentials_are_set(self):
        with fake_paho(api_version=2):
            broker = MqttBroker(username="fleet", password="s3cret")
            broker.start()
            self.addCleanup(broker.stop)
            self.assertEqual(
                FakePahoClient.instances[-1].username_pw, ("fleet", "s3cret")
            )

    def test_anonymous_connection_skips_username_pw_set(self):
        self.assertIsNone(self.client.username_pw)

    def test_connect_timeout_raises_and_cleans_up(self):
        """连不上必须启动即失败，不能静默丢数据"""
        with fake_paho(api_version=2):
            broker = MqttBroker(host="10.255.255.1", port=1883, connect_timeout=0.2)

            def silent_loop_start(self):
                self.loop_started = True  # 不触发 on_connect，模拟 broker 不可达

            with mock.patch.object(FakePahoClient, "loop_start", silent_loop_start):
                with self.assertRaises(ConnectionError) as ctx:
                    broker.start()

            self.assertIn("10.255.255.1:1883", str(ctx.exception))
            self.assertFalse(broker.is_connected)
            client = FakePahoClient.instances[-1]
            self.assertTrue(client.loop_stopped, "超时后必须停掉 paho 网络线程")

    def test_connect_refused_records_last_error(self):
        self.client.fire_disconnect(ReasonCode(7))
        self.client.fire_connect(ReasonCode(134))  # 134 = bad user name or password
        self.assertFalse(self.broker.is_connected)
        self.assertIn("connect refused", self.broker.last_error or "")

    # --- 发布 ---

    def test_publish_serialises_to_json(self):
        self.broker.publish(
            MqttMessage(topic="vehicle/veh001/can/decoded", payload={"EngineSpeed": 1234.5})
        )
        self.assertEqual(len(self.client.published), 1)
        topic, payload, qos, retain = self.client.published[0]
        self.assertEqual(topic, "vehicle/veh001/can/decoded")
        self.assertEqual(json.loads(payload), {"EngineSpeed": 1234.5})
        self.assertEqual(qos, 0)
        self.assertFalse(retain)
        self.assertEqual(self.broker.stats["published"], 1)

    def test_message_qos_overrides_broker_default(self):
        broker = MqttBroker(qos=0)
        broker.start()
        self.addCleanup(broker.stop)
        client = FakePahoClient.instances[-1]
        broker.publish(MqttMessage(topic="t", payload={}, qos=2, retained=True))
        self.assertEqual(client.published[0][2], 2)
        self.assertTrue(client.published[0][3])

    def test_zero_message_qos_falls_back_to_broker_qos(self):
        with fake_paho(api_version=2):
            broker = MqttBroker(qos=1)
            broker.start()
            self.addCleanup(broker.stop)
            broker.publish(MqttMessage(topic="t", payload={}, qos=0))
            self.assertEqual(FakePahoClient.instances[-1].published[0][2], 1)

    def test_publish_while_disconnected_drops(self):
        self.client.fire_disconnect(ReasonCode(7))
        before = len(self.client.published)
        self.broker.publish(MqttMessage(topic="t", payload={"a": 1}))
        self.assertEqual(len(self.client.published), before, "断线后不该再往死连接里写")
        self.assertEqual(self.broker.stats["dropped"], 1)

    def test_publish_exception_is_contained(self):
        self.client.publish_raises = OSError("socket is closed")
        self.broker.publish(MqttMessage(topic="t", payload={"a": 1}))
        self.assertEqual(self.broker.stats["dropped"], 1)
        self.assertEqual(self.broker.stats["published"], 0)
        self.assertIn("publish failed", self.broker.last_error or "")
        self.assertIn("OSError", self.broker.last_error or "")

    # --- 订阅与重连 ---

    def test_subscribe_while_connected_hits_broker(self):
        self.broker.subscribe("vehicle/#", lambda m: None)
        self.assertEqual(self.client.subscribed, [("vehicle/#", 0)])
        self.assertEqual(self.broker.stats["subscriptions"], 1)

    def test_resubscribe_after_reconnect(self):
        """paho 重连后 broker 不会替你恢复订阅，必须自己重放"""
        self.broker.subscribe("vehicle/+/can/decoded", lambda m: None)
        self.broker.subscribe("vehicle/+/alert", lambda m: None)
        self.assertEqual(len(self.client.subscribed), 2)

        self.client.fire_disconnect(ReasonCode(7))  # 掉线
        self.assertFalse(self.broker.is_connected)
        self.client.fire_connect(ReasonCode(0))  # paho 自动重连成功

        self.assertTrue(self.broker.is_connected)
        self.assertEqual(self.broker.stats["reconnects"], 1)
        self.assertEqual(len(self.client.subscribed), 4, "重连后两个订阅都应被重放")
        self.assertEqual(
            self.client.subscribed[2:],
            [("vehicle/+/can/decoded", 0), ("vehicle/+/alert", 0)],
        )

    def test_reconnect_counter_accumulates(self):
        for _ in range(3):
            self.client.fire_disconnect(ReasonCode(7))
            self.client.fire_connect(ReasonCode(0))
        self.assertEqual(self.broker.stats["reconnects"], 3)

    def test_subscribe_while_disconnected_is_deferred_then_replayed(self):
        """断线期间订阅不下发给 broker，等 on_connect 时统一重放"""
        self.client.subscribed.clear()
        self.client.fire_disconnect(ReasonCode(7))
        self.assertFalse(self.broker.is_connected)

        self.broker.subscribe("deferred/#", lambda m: None)
        self.assertEqual(self.client.subscribed, [], "未连接时不该下发订阅")
        self.assertEqual(self.broker.stats["subscriptions"], 1)

        self.client.fire_connect(ReasonCode(0))
        self.assertTrue(self.broker.is_connected)
        self.assertEqual(self.client.subscribed, [("deferred/#", 0)])

    # --- 消息分发 ---

    def test_wildcard_delivery(self):
        """订阅 pattern 与实到 topic 不相等，必须靠 topic_matches 才能找到回调"""
        received: list[MqttMessage] = []
        self.broker.subscribe("vehicle/+/can/decoded", received.append)
        self.client.fire_message(
            "vehicle/veh001/can/decoded",
            json.dumps({"EngineSpeed": {"value": 1000.0, "unit": "rpm"}}).encode("utf-8"),
        )
        self.assertEqual(len(received), 1)
        self.assertEqual(received[0].topic, "vehicle/veh001/can/decoded")
        self.assertEqual(received[0].payload["EngineSpeed"]["value"], 1000.0)
        self.assertEqual(self.broker.stats["delivered"], 1)

    def test_non_matching_topic_is_not_delivered(self):
        received: list[MqttMessage] = []
        self.broker.subscribe("vehicle/+/alert", received.append)
        self.client.fire_message("vehicle/veh001/can/decoded", b"{}")
        self.assertEqual(received, [])
        self.assertEqual(self.broker.stats["delivered"], 0)

    def test_str_payload_is_accepted(self):
        received: list[MqttMessage] = []
        self.broker.subscribe("t", received.append)
        self.client.fire_message("t", '{"k": 1}')  # 不是 bytes
        self.assertEqual(received[0].payload, {"k": 1})

    def test_bad_payload_is_dropped_not_raised(self):
        """别人往同一 broker 发二进制消息，不该弄崩管道"""
        received: list[MqttMessage] = []
        self.broker.subscribe("#", received.append)
        self.client.fire_message("other/app", b"\x00\x01\xff\xfe not json")
        self.assertEqual(received, [])
        self.assertEqual(self.broker.stats["dropped"], 1)
        self.assertIn("bad payload", self.broker.last_error or "")

    def test_subscriber_exception_does_not_break_broker(self):
        received: list[MqttMessage] = []

        def boom(_msg):
            raise ValueError("subscriber blew up")

        self.broker.subscribe("#", boom)
        self.broker.subscribe("#", received.append)
        self.client.fire_message("x/y", b'{"a": 1}')

        self.assertEqual(len(received), 1, "一个订阅者报错不能连累其他订阅者")
        self.assertIn("subscriber error", self.broker.last_error or "")
        self.assertEqual(self.broker.stats["delivered"], 1)

    def test_callback_may_subscribe_without_deadlock(self):
        """分发时先复制订阅表再放锁，回调里调 subscribe 不该死锁"""

        def add_another(_msg):
            self.broker.subscribe("added/#", lambda m: None)

        self.broker.subscribe("trigger", add_another)
        done = threading.Event()

        def run():
            self.client.fire_message("trigger", b"{}")
            done.set()

        threading.Thread(target=run, daemon=True).start()
        self.assertTrue(done.wait(timeout=5.0), "回调里 subscribe 死锁了")
        self.assertEqual(self.broker.stats["subscriptions"], 2)

    # --- 与既有组件互换 ---

    def test_works_with_mqtt_publisher_and_subscriber(self):
        """MqttPublisher / MqttSubscriber 只认 MessageBroker 接口，换 broker 零改动"""
        self.client.loopback = True  # 让假 client 把发布的消息投回订阅者
        received: list[MqttMessage] = []
        sub = MqttSubscriber(self.broker, "vehicle/+/can/decoded", received.append)
        sub.start()
        pub = MqttPublisher(self.broker, vehicle_id="veh001")

        pub.publish_decoded("ENGINE_DATA_01", {"EngineSpeed": 2662.12}, time.time())
        pub.publish_alert("cell_overvolt", {"MaxCellVoltage": 4.5}, severity="critical")

        self.assertEqual(pub.messages_published, 2)
        self.assertEqual(self.broker.stats["published"], 2)
        self.assertEqual(len(received), 1)  # alert 不匹配 decoded 通配
        self.assertEqual(received[0].topic, "vehicle/veh001/can/decoded")
        self.assertEqual(received[0].payload["message_name"], "ENGINE_DATA_01")
        self.assertEqual(sub.messages_received, 1)

    def test_stats_keys_align_with_in_process_broker(self):
        """两种 broker 的 stats 必须可互换观测，否则换 broker 要改监控代码"""
        real_keys = {"published", "delivered", "dropped"}
        self.assertTrue(real_keys.issubset(self.broker.stats.keys()))
        in_proc = InProcessBroker()
        self.assertTrue(real_keys.issubset(in_proc.stats.keys()))

    def test_stop_disconnects_and_clears_client(self):
        self.broker.stop()
        self.assertTrue(self.client.loop_stopped)
        self.assertTrue(self.client.disconnected)
        self.assertFalse(self.broker.is_connected)
        self.assertEqual(self.broker.uptime, 0.0)
        # stop 之后再 publish 只计 dropped，不抛
        self.broker.publish(MqttMessage(topic="t", payload={}))
        self.assertEqual(self.broker.stats["dropped"], 1)

    def test_clean_disconnect_does_not_dirty_last_error(self):
        """主动 stop() 触发的 rc=0 断开是正常流程，不该写进 last_error"""
        self.assertIsNone(self.broker.last_error)
        self.broker.stop()
        self.assertIsNone(self.broker.last_error)


# ----------------------------------------------------------------------
# 4. 真 TCP 端到端（需要 amqtt）
# ----------------------------------------------------------------------


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class EmbeddedMqttBroker:
    """在独立线程的独立事件循环里跑 amqtt

    必须分线程：paho 的 connect_async + Event.wait() 是同步阻塞调用，而 amqtt
    处理 CONNECT 依赖 asyncio 事件循环。两者同线程会互相等待 —— 循环被 wait()
    卡住没法接受连接，wait() 又永远等不到连接成功。
    """

    def __init__(self, host: str = "127.0.0.1"):
        self.host = host
        self.port = _free_port()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._stop_event: asyncio.Event | None = None
        self._error: BaseException | None = None

    def __enter__(self) -> "EmbeddedMqttBroker":
        self.start()
        return self

    def __exit__(self, *exc_info) -> bool:
        self.stop()
        return False

    def start(self, timeout: float = 30.0) -> None:
        self._thread = threading.Thread(target=self._run, name="amqtt-broker", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout=timeout):
            raise RuntimeError(f"amqtt broker {timeout}s 内未就绪: {self._error}")
        if self._error is not None:
            raise RuntimeError(f"amqtt broker 启动失败: {self._error!r}")

    def stop(self, timeout: float = 15.0) -> None:
        if self._loop is not None and self._stop_event is not None:
            self._loop.call_soon_threadsafe(self._stop_event.set)
        if self._thread is not None:
            self._thread.join(timeout=timeout)

    def _run(self) -> None:
        try:
            self._loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self._loop)
            # amqtt 0.12 会对 'auth'/'topic-check' 配置段和 EntryPoints 插件加载发
            # DeprecationWarning。那是第三方库自己的迁移提示，与本项目无关，
            # 且发生在 broker 线程里，所以在这一层统一压掉，别污染测试输出。
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                self._loop.run_until_complete(self._serve())
        except BaseException as exc:  # 把失败带回主线程，别静默吞掉
            self._error = exc
        finally:
            self._ready.set()
            if self._loop is not None:
                self._loop.close()

    async def _serve(self) -> None:
        from amqtt.broker import Broker

        config = {
            "listeners": {"default": {"type": "tcp", "bind": f"{self.host}:{self.port}"}},
            "auth": {"allow-anonymous": True},
        }
        broker = Broker(config)
        await broker.start()
        self._stop_event = asyncio.Event()
        self._ready.set()
        await self._stop_event.wait()
        await broker.shutdown()


@unittest.skipUnless(HAS_AMQTT and HAS_PAHO, "amqtt / paho-mqtt not installed")
class TestMqttBrokerRealTcp(unittest.TestCase):
    """走真实 TCP 的 MQTT 协议栈，验证适配器不是只对着自己的假对象自洽"""

    @classmethod
    def setUpClass(cls):
        logging.getLogger("amqtt").setLevel(logging.CRITICAL)
        cls.embedded = EmbeddedMqttBroker()
        cls.embedded.start()

    @classmethod
    def tearDownClass(cls):
        cls.embedded.stop()

    def make_broker(self, client_id: str, **kwargs) -> MqttBroker:
        broker = MqttBroker(
            host=self.embedded.host,
            port=self.embedded.port,
            client_id=client_id,
            connect_timeout=10.0,
            **kwargs,
        )
        broker.start()
        self.addCleanup(broker.stop)
        return broker

    @staticmethod
    def wait_for(predicate, timeout: float = 10.0, interval: float = 0.05) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(interval)
        return predicate()

    def test_connects_to_real_broker(self):
        broker = self.make_broker("vhm-real-connect")
        self.assertTrue(broker.is_connected)
        self.assertEqual(broker.api_version, 2)
        # Windows 上 time.monotonic() 精度约 15.6ms，刚 start 完可能仍是 0.0
        self.assertGreaterEqual(broker.uptime, 0.0)
        self.assertIn("state=connected", repr(broker))

    def test_pubsub_roundtrip_over_tcp(self):
        broker = self.make_broker("vhm-real-pubsub")
        received: list[MqttMessage] = []
        broker.subscribe("vehicle/+/can/decoded", received.append)
        self.assertTrue(
            self.wait_for(lambda: broker.stats["subscriptions"] == 1),
            "订阅没登记上",
        )
        time.sleep(0.5)  # 等 SUBACK 落地，否则消息可能先于订阅到达

        broker.publish(
            MqttMessage(
                topic="vehicle/veh001/can/decoded",
                payload={"message_name": "ENGINE_DATA_01", "EngineSpeed": 2662.12},
            )
        )

        self.assertTrue(
            self.wait_for(lambda: len(received) >= 1),
            f"真 broker 上没收到消息，stats={broker.stats}, last_error={broker.last_error}",
        )
        self.assertEqual(received[0].payload["EngineSpeed"], 2662.12)
        self.assertEqual(broker.stats["published"], 1)
        self.assertEqual(broker.stats["delivered"], 1)
        self.assertEqual(broker.stats["dropped"], 0)

    def test_two_brokers_exchange_messages(self):
        """发布端与订阅端是两个独立 MqttBroker 实例（真实部署里就是两台机器）"""
        publisher = self.make_broker("vhm-real-pub")
        subscriber = self.make_broker("vhm-real-sub")

        alerts: list[MqttMessage] = []
        subscriber.subscribe("vehicle/#", alerts.append)
        time.sleep(0.5)

        pub = MqttPublisher(publisher, vehicle_id="veh002")
        pub.publish_alert("temp_runaway", {"BatteryTemp": 78.5}, severity="critical")

        self.assertTrue(
            self.wait_for(lambda: len(alerts) >= 1),
            f"跨实例没收到告警，sub stats={subscriber.stats}, "
            f"last_error={subscriber.last_error}",
        )
        self.assertEqual(alerts[0].topic, "vehicle/veh002/alert")
        self.assertEqual(alerts[0].payload["severity"], "critical")
        self.assertEqual(alerts[0].payload["alert_type"], "temp_runaway")

    def test_wildcard_filtering_is_done_by_broker(self):
        """服务端过滤：不匹配的 topic 不该被投递"""
        broker = self.make_broker("vhm-real-filter")
        decoded: list[MqttMessage] = []
        broker.subscribe("vehicle/+/can/decoded", decoded.append)
        time.sleep(0.5)

        broker.publish(MqttMessage(topic="vehicle/veh001/alert", payload={"a": 1}))
        broker.publish(
            MqttMessage(topic="vehicle/veh001/can/decoded", payload={"b": 2})
        )

        self.assertTrue(self.wait_for(lambda: len(decoded) >= 1))
        time.sleep(0.5)  # 给不匹配的那条一点时间，确认它真的没来
        self.assertEqual(len(decoded), 1)
        self.assertEqual(decoded[0].payload, {"b": 2})

    def test_binary_payload_from_other_client_does_not_crash(self):
        broker = self.make_broker("vhm-real-binary")
        got: list[MqttMessage] = []
        broker.subscribe("mixed/#", got.append)
        time.sleep(0.5)

        raw = MqttMessage(topic="mixed/ok", payload={"fine": True})
        broker.publish(raw)
        # 直接借 paho 客户端发一段非 JSON 二进制，模拟别的程序共用同一 broker
        broker._client.publish("mixed/bad", b"\x00\x01\xfe\xff", qos=0)

        self.assertTrue(self.wait_for(lambda: len(got) >= 1))
        time.sleep(0.5)
        self.assertEqual([m.topic for m in got], ["mixed/ok"], "坏载荷不该产生投递")
        self.assertEqual(broker.stats["dropped"], 1)
        self.assertIn("bad payload", broker.last_error or "")

    def test_stop_then_publish_counts_dropped(self):
        broker = MqttBroker(
            host=self.embedded.host,
            port=self.embedded.port,
            client_id="vhm-real-stop",
            connect_timeout=10.0,
        )
        broker.start()
        self.assertTrue(broker.is_connected)
        broker.stop()
        self.assertFalse(broker.is_connected)

        broker.publish(MqttMessage(topic="vehicle/x/alert", payload={}))
        self.assertEqual(broker.stats["dropped"], 1)
        self.assertEqual(broker.stats["published"], 0)
        broker.stop()  # 二次 stop 不该抛


if __name__ == "__main__":
    unittest.main()
