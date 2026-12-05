"""真实 MQTT broker 适配器（P6：云端部署）

mqtt_bridge.py 的模块文档从 P2 起就承诺「提供进程内MQTT模拟器和真实paho-mqtt适配器的
统一接口……部署时切换到真实broker只需改配置」，但一直只有 InProcessBroker 存在。
本模块补上真实 broker 那一半：实现同一个 MessageBroker ABC，因此
PipelineOrchestrator / MqttPublisher / MqttSubscriber 一行都不用改，
把传进去的 broker 实例从 InProcessBroker() 换成 MqttBroker(host=...) 即可上云。

    # 单机开发（现状，零依赖）
    pipeline = PipelineOrchestrator(InProcessBroker(), store)

    # 云端部署（连 EMQX / Mosquitto / 云厂商 MQTT）
    pipeline = PipelineOrchestrator(MqttBroker(host="mqtt.example.com", port=1883), store)

paho-mqtt 版本兼容：1.x 与 2.x 的 Client 构造签名和回调形参都不同
（2.x 必须显式传 callback_api_version，且 on_connect 多一个 properties 参数）。
本模块运行时探测，两代都能用；实测环境为 paho-mqtt 2.2.0。
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from .mqtt_bridge import MessageBroker, MqttMessage, topic_matches


def _reason_is_success(reason: Any) -> bool:
    """判断连接结果是否成功，兼容 paho 两代的返回值形态

    paho 1.x 的 on_connect 收到的是 int rc（0 = 成功）；
    paho 2.x VERSION2 回调收到的是 ReasonCode 对象，真值在 .value 上。
    """
    if reason is None:
        return False
    value = getattr(reason, "value", reason)
    try:
        return int(value) == 0
    except (TypeError, ValueError):
        return False


class MqttBroker(MessageBroker):
    """基于 paho-mqtt 的真实 MQTT 代理

    Args:
        host: broker 地址，默认 localhost（本机 mosquitto / EMQX）
        port: broker 端口，默认 1883（TLS 通常是 8883）
        client_id: MQTT 客户端标识。留空则由 paho 自动生成；
                   注意 broker 上同一 client_id 只能有一个活动连接，
                   多车部署时务必给每辆车不同的 id
        username / password: broker 认证凭据，None 表示匿名连接
        keepalive: 心跳间隔秒，默认 60。超过 1.5×keepalive 无流量 broker 会判定掉线
        qos: 订阅使用的 QoS 等级，默认 0。发布时优先用 MqttMessage.qos
        connect_timeout: start() 等待连接建立的超时秒数，默认 5.0。
                   超时抛 ConnectionError——云端部署时「静默丢数据」比「启动即失败」危险得多
        client_kwargs: 透传给 paho Client 构造函数的其余参数，
                   如 protocol=MQTTv5、transport="websockets"
    """

    def __init__(
        self,
        host: str = "localhost",
        port: int = 1883,
        client_id: str = "",
        username: str | None = None,
        password: str | None = None,
        keepalive: int = 60,
        qos: int = 0,
        connect_timeout: float = 5.0,
        client_kwargs: dict[str, Any] | None = None,
    ):
        self.host = host
        self.port = port
        self.client_id = client_id
        self.username = username
        self.password = password
        self.keepalive = keepalive
        self.qos = qos
        self.connect_timeout = connect_timeout
        self.client_kwargs = client_kwargs or {}

        self._paho: Any = None  # 缓存 paho.mqtt.client 模块
        self._client: Any = None
        self._api_version = 0  # 1 或 2，start() 时探测，决定回调签名
        self._subscriptions: list[tuple[str, Callable[[MqttMessage], None]]] = []
        self._sub_lock = threading.Lock()
        self._connected = False
        self._ever_connected = False
        self._connect_event = threading.Event()
        self._running = False
        self._started_at = 0.0
        self._last_error: str | None = None
        self._stats = {"published": 0, "delivered": 0, "dropped": 0, "reconnects": 0}

    # ------------------------------------------------------------------
    # MessageBroker 协议实现
    # ------------------------------------------------------------------

    def start(self) -> None:
        """连接 broker 并启动 paho 的网络线程

        Raises:
            ImportError: 未安装 paho-mqtt
            ConnectionError: connect_timeout 秒内没连上（地址错/端口不通/认证失败）
        """
        if self._running:
            return  # 幂等

        paho_client_module = self._require_paho()
        self._paho = paho_client_module
        self._client = self._build_client(paho_client_module)

        if self.username is not None:
            self._client.username_pw_set(self.username, self.password)

        self._client.on_connect = self._on_connect
        self._client.on_message = self._on_message
        self._client.on_disconnect = self._on_disconnect

        self._connect_event.clear()
        # connect_async + loop_start：不阻塞调用线程，断线后 paho 会自己重连
        self._client.connect_async(self.host, self.port, self.keepalive)
        self._client.loop_start()
        self._running = True
        self._started_at = time.monotonic()

        if not self._connect_event.wait(timeout=self.connect_timeout):
            self.stop()
            raise ConnectionError(
                f"{self.connect_timeout}s 内未能连上 MQTT broker {self.host}:{self.port}。"
                "请检查地址端口是否可达、是否需要认证、client_id 是否与其他连接冲突"
            )

    def stop(self) -> None:
        """断开连接并停止网络线程（幂等，未 start 也可安全调用）"""
        self._running = False
        self._connected = False
        client = self._client
        if client is not None:
            try:
                client.loop_stop()
            except Exception as exc:  # 关闭失败不该掩盖主流程，但留痕便于排查
                self._last_error = f"loop_stop failed: {type(exc).__name__}: {exc}"
            try:
                client.disconnect()
            except Exception as exc:
                self._last_error = f"disconnect failed: {type(exc).__name__}: {exc}"
        self._client = None

    def publish(self, message: MqttMessage) -> None:
        """发布一条消息；未连接时计入 dropped 而不抛异常

        与 InProcessBroker.publish 的语义保持一致（队列满也是计 dropped），
        这样上层 PipelineOrchestrator 在两种 broker 下的行为完全相同。
        """
        client = self._client
        if client is None or not self._connected:
            self._stats["dropped"] += 1
            return
        try:
            # 不调用 MQTTMessageInfo.is_published()：paho 在未连接时会让它抛 RuntimeError
            client.publish(
                message.topic,
                message.to_json(),
                qos=message.qos or self.qos,
                retain=message.retained,
            )
            self._stats["published"] += 1
        except Exception as exc:
            self._stats["dropped"] += 1
            self._last_error = f"publish failed: {type(exc).__name__}: {exc}"

    def subscribe(self, topic: str, callback: Callable[[MqttMessage], None]) -> None:
        """注册订阅

        订阅关系同时存在本地列表里：paho 重连后 broker 不会替你恢复订阅，
        必须在 on_connect 回调里重新 subscribe，否则掉线一次就永久收不到数据。
        """
        with self._sub_lock:
            self._subscriptions.append((topic, callback))
        if self._client is not None and self._connected:
            self._client.subscribe(topic, qos=self.qos)

    @property
    def stats(self) -> dict[str, Any]:
        """运行统计，键名与 InProcessBroker.stats 对齐，便于两种 broker 互换观测"""
        with self._sub_lock:
            subscription_count = len(self._subscriptions)
        return {
            **self._stats,
            "connected": int(self._connected),
            "subscriptions": subscription_count,
        }

    @property
    def is_connected(self) -> bool:
        """当前是否与 broker 保持连接"""
        return self._connected

    def __repr__(self) -> str:
        state = "connected" if self._connected else ("running" if self._running else "stopped")
        return f"MqttBroker(host={self.host!r}, port={self.port}, state={state})"

    # ------------------------------------------------------------------
    # paho 回调（形参用 *args 吞掉两代 API 的差异）
    # ------------------------------------------------------------------

    def _on_connect(self, client: Any, userdata: Any, *args: Any) -> None:
        """paho 1.x: (flags, rc) / paho 2.x VERSION2: (flags, reason_code, properties)

        两代形态下 args[1] 都是连接结果码，因此可以统一处理。
        """
        reason = args[1] if len(args) >= 2 else None
        self._connected = _reason_is_success(reason)

        if self._connected:
            # 用 _ever_connected 而不是 self._connected 判断是否重连：
            # paho 的重连序列是 on_disconnect → on_connect，进到这儿时 _connected
            # 已经被置回 False，拿它判断会让 reconnects 永远停在 0
            if self._ever_connected:
                self._stats["reconnects"] += 1
            else:
                self._ever_connected = True
            # 首次连接和每次重连都要重放订阅
            self._resubscribe()
        else:
            self._last_error = f"connect refused: {reason}"

        self._connect_event.set()

    def _on_disconnect(self, client: Any, userdata: Any, *args: Any) -> None:
        """掉线时标记未连接，让 publish 走 dropped 分支而不是往死连接里写

        paho 1.x 回调形参是 (rc,)，2.x VERSION2 是 (disconnect_flags, reason_code, properties)，
        所以按长度取原因码，不假设固定位置。
        """
        self._connected = False
        self._connect_event.set()
        if len(args) >= 3:  # paho 2.x
            reason: Any = args[1]
        elif args:  # paho 1.x
            reason = args[0]
        else:
            reason = None
        # 主动 stop() 时 paho 也会回调一次 rc=0 的「正常断开」，那不算错误，
        # 不该把 last_error 弄脏，否则排障时分不清是真掉线还是自己关的
        if not _reason_is_success(reason):
            self._last_error = f"disconnected: {reason}"

    def _on_message(self, client: Any, userdata: Any, msg: Any) -> None:
        """把 paho 的 MQTTMessage 转成项目的 MqttMessage 并分发给匹配的回调

        broker 已在服务端按订阅过滤过，但本地仍要用 topic_matches 判断：
        订阅 "vehicle/+/can/decoded" 收到 "vehicle/veh001/can/decoded" 时，
        topic 字符串与 pattern 并不相等，必须做通配匹配才能找到对应回调。
        """
        payload = getattr(msg, "payload", b"")
        if isinstance(payload, bytes | bytearray):
            payload = payload.decode("utf-8", errors="replace")

        try:
            message = MqttMessage.from_json(getattr(msg, "topic", ""), payload)
        except ValueError as exc:
            # 非 JSON 载荷（比如别人往同一 broker 发的二进制消息）不该弄崩管道
            self._stats["dropped"] += 1
            self._last_error = f"bad payload on {getattr(msg, 'topic', '?')}: {exc}"
            return

        with self._sub_lock:
            subscribers = list(self._subscriptions)

        for pattern, callback in subscribers:
            if not topic_matches(pattern, message.topic):
                continue
            try:
                callback(message)
                self._stats["delivered"] += 1
            except Exception as exc:
                # 与 InProcessBroker._dispatch_loop 一致：订阅者报错不能连累 broker
                self._last_error = f"subscriber error: {type(exc).__name__}: {exc}"

    # ------------------------------------------------------------------
    # 内部方法
    # ------------------------------------------------------------------

    def _resubscribe(self) -> None:
        """把所有已登记的订阅重新下发给 broker"""
        with self._sub_lock:
            subscribers = list(self._subscriptions)
        for pattern, _ in subscribers:
            try:
                self._client.subscribe(pattern, qos=self.qos)
            except Exception as exc:
                self._last_error = f"resubscribe {pattern} failed: {type(exc).__name__}: {exc}"

    def _build_client(self, mc: Any) -> Any:
        """构造 paho Client，运行时探测 1.x / 2.x 并选择对应构造方式"""
        callback_api_version = getattr(mc, "CallbackAPIVersion", None)
        if callback_api_version is not None:
            # paho 2.x：callback_api_version 是第一个必填参数，漏传会 DeprecationWarning
            # 并在未来版本直接报错；VERSION2 的回调签名更稳定，选它
            self._api_version = 2
            return mc.Client(
                callback_api_version=callback_api_version.VERSION2,
                client_id=self.client_id,
                **self.client_kwargs,
            )
        self._api_version = 1
        return mc.Client(client_id=self.client_id, **self.client_kwargs)

    @staticmethod
    def _require_paho() -> Any:
        """惰性加载 paho.mqtt.client，缺失时给出与项目其他惰性依赖一致的友好提示

        遵循 can_capture/log_replayer.py 里 pyarrow、can_bus_reader.py 里 python-can
        的既有做法：顶层不 import 第三方重依赖，没装云端组件也能跑单机全链路。
        """
        try:
            import paho.mqtt.client as mc
        except ImportError as exc:
            raise ImportError(
                "paho-mqtt is required for real MQTT broker support: pip install paho-mqtt"
            ) from exc
        return mc

    @property
    def api_version(self) -> int:
        """探测到的 paho 主版本号（1 或 2），未 start 时为 0"""
        return self._api_version

    @property
    def last_error(self) -> str | None:
        """最近一次错误的可读描述，排障用"""
        return self._last_error

    @property
    def uptime(self) -> float:
        """已运行秒数（start 之后计时），未启动时为 0.0"""
        if not self._running:
            return 0.0
        return time.monotonic() - self._started_at
