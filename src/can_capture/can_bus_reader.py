"""真实CAN总线数据源（P6：OBD-II / USB-CAN / SocketCAN 实车对接）

python-can 适配层，实现 CANDataSource 协议。上层采集/解码/存储代码因此可以在
虚拟仿真与实车硬件之间零改动切换——这正是 base.py 里
「开发时用 VirtualECU，测试时用 LogReplayer，部署时切 CANBusReader」的落地。

常用 interface（python-can 4.x 实测 VALID_INTERFACES 共 22 种）:
    slcan       低成本 USB-CAN 适配器（CANable / USB2CAN，LAWICEL SLCAN 固件），需 pyserial
    socketcan   Linux 原生 / 树莓派 PiCAN / Waveshare CAN HAT，channel 如 can0
    pcan        PEAK PCAN-USB，channel 如 PCAN_USBBUS1
    kvaser      Kvaser Leaf，channel 如 0
    vector      Vector VN16xx
    gs_usb      candleLight / gs_usb 固件
    virtual     python-can 自带虚拟总线，无硬件即可跑通全链路，适合集成测试

Usage:
    # 实车（Windows + USB-CAN 适配器）
    with CANBusReader(interface="slcan", channel="COM3", bitrate=500000) as bus:
        for frame in bus.stream():
            print(frame)

    # 无硬件：virtual 总线自发自收
    with CANBusReader(
        interface="virtual", channel="test", receive_own_messages=True
    ) as bus:
        bus.send(0x123, b"\\x01\\x02\\x03")
        for frame in bus.stream():
            print(frame)
            break
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

from .base import CANDataSource, CANFrame


class CANBusReader(CANDataSource):
    """真实CAN总线数据源

    Args:
        interface: python-can 接口名，默认 "slcan"（最常见的低成本 USB-CAN 适配器）。
                   传 "virtual" 可在没有任何硬件时跑通整条链路。
        channel: 设备通道，None 表示按 interface 取 DEFAULT_CHANNELS 里的默认值。
                 slcan 是串口号（"COM3" / "/dev/ttyUSB0"）；
                 socketcan 是网卡名（"can0"）；virtual 是任意字符串。
        bitrate: CAN 总线波特率 bit/s，默认 500000——乘用车量产网络的主流速率。
        can_filters: 过滤规则，形如
                     [{"can_id": 0x123, "can_mask": 0x7FF, "extended": False}]，
                     None 表示全收。交给 python-can 做，比在应用层丢帧省 CPU。
        receive_own_messages: 是否接收本节点自己发出的帧。virtual 总线做
                              自发自收测试时必须为 True。
        recv_timeout: 单次 recv 的超时秒数，默认 1.0。超时只是让本轮循环空转，
                      从而保证 stop() / Ctrl+C 能被及时响应，不会卡在驱动里。
        ignore_error_frames: 是否跳过 CAN 错误帧（msg.is_error_frame），默认 True。
        max_consecutive_errors: 允许的连续 recv 异常次数，超过就抛 RuntimeError，
                      默认 20。适配器被拔掉或总线 bus-off 时避免无声空转。
        duration: 采集时长上限秒数，None 表示不限（默认）。**必须放在适配层**：
                      真实总线可能长时间一帧都没有，若像 VirtualECU 那样只在
                      「收到帧之后」才检查时长，调用方的 --duration 就会失效并永久阻塞。
        bus_kwargs: 透传给 can.Bus 的其余关键字参数，如 fd=True、
                    data_bitrate=2000000、app_name="vhm"。
    """

    #: 常用实车接口的配置提示，供 --help 与文档引用（不参与构造逻辑）
    INTERFACE_HINTS: dict[str, str] = {
        "slcan": "USB-CAN适配器(CANable/USB2CAN)，channel填串口号如COM3，需 pyserial",
        "socketcan": "Linux原生/树莓派PiCAN，channel填网卡名如can0",
        "pcan": "PEAK PCAN-USB，channel如PCAN_USBBUS1",
        "kvaser": "Kvaser Leaf，channel如0",
        "vector": "Vector VN16xx，channel如0",
        "gs_usb": "candleLight/gs_usb固件，channel填串口号",
        "virtual": "python-can自带虚拟总线，无硬件，适合集成测试",
    }

    #: 未显式指定 channel 时按接口取的默认值。放在适配层而不是脚本里，
    #: 这样 open() 能按「缺库 → 接口名非法 → 缺 channel → 设备打不开」的正确
    #: 优先级报错，任何调用方（脚本、dashboard、测试）都拿到一致的提示。
    DEFAULT_CHANNELS: dict[str, str] = {
        "slcan": "COM3",
        "socketcan": "can0",
        "pcan": "PCAN_USBBUS1",
        "kvaser": "0",
        "vector": "0",
        "gs_usb": "COM3",
        "virtual": "vcan0",
    }

    def __init__(
        self,
        interface: str = "slcan",
        channel: str | None = None,
        bitrate: int = 500000,
        can_filters: list[dict[str, Any]] | None = None,
        receive_own_messages: bool = False,
        recv_timeout: float = 1.0,
        ignore_error_frames: bool = True,
        max_consecutive_errors: int = 20,
        duration: float | None = None,
        **bus_kwargs: Any,
    ):
        self.interface = interface
        self.channel = channel
        self.bitrate = bitrate
        self.can_filters = can_filters
        self.receive_own_messages = receive_own_messages
        self.recv_timeout = recv_timeout
        self.ignore_error_frames = ignore_error_frames
        self.max_consecutive_errors = max_consecutive_errors
        self.duration = duration
        self.bus_kwargs = bus_kwargs

        self.resolved_channel: str | None = None  # open() 时确定，stats/repr 用它
        self._bus: Any = None
        self._can: Any = None  # 缓存 python-can 模块，close()/stream() 要用它的异常类型
        self._running = False
        self._frames_read = 0
        self._errors = 0
        self._consecutive_errors = 0
        self._last_error: str | None = None

    # ------------------------------------------------------------------
    # CANDataSource 协议实现
    # ------------------------------------------------------------------

    def open(self) -> None:
        """打开CAN接口

        报错按「缺库 → 接口名非法 → 缺 channel → 设备打不开」的优先级抛出，
        让最常见的手误最先被指出，而不是一屏驱动栈。

        Raises:
            ImportError: 未安装 python-can
            ValueError: interface 名字不在 python-can 支持列表内，或未指定 channel
                        且该接口没有默认通道
            RuntimeError: 后端依赖缺失（如 slcan 缺 pyserial）或设备打不开
        """
        if self._bus is not None:
            return  # 幂等：已打开就直接返回，with 语句里重复 open() 不会重建设备

        can = self._require_can()
        self._can = can

        if self.interface not in can.VALID_INTERFACES:
            valid = ", ".join(sorted(can.VALID_INTERFACES))
            raise ValueError(
                f"未知的 CAN interface '{self.interface}'。"
                f"python-can {can.__version__} 支持：{valid}"
            )

        channel = self.channel or self.DEFAULT_CHANNELS.get(self.interface)
        if channel is None:
            known = ", ".join(f"{k}→{v}" for k, v in self.DEFAULT_CHANNELS.items())
            raise ValueError(
                f"CAN interface '{self.interface}' 必须显式指定 channel。"
                f"已有默认值的接口：{known}"
            )
        self.resolved_channel = channel

        try:
            self._bus = can.Bus(
                interface=self.interface,
                channel=channel,
                bitrate=self.bitrate,
                receive_own_messages=self.receive_own_messages,
                can_filters=self.can_filters,
                **self.bus_kwargs,
            )
        except can.CanInterfaceNotImplementedError as exc:
            # python-can 在后端依赖没装时也抛这个异常，slcan/serial 对应 pyserial
            raise RuntimeError(
                f"CAN interface '{self.interface}' 缺少后端依赖：{exc}。"
                "slcan/serial 后端需要执行 pip install pyserial"
            ) from exc
        except can.CanInitializationError as exc:
            raise RuntimeError(
                f"CAN interface '{self.interface}' 初始化失败 (channel={channel})："
                f"{exc}。请检查设备是否插好、串口/网卡名是否正确、是否被其他程序占用"
            ) from exc

        self._running = True
        self._frames_read = 0
        self._errors = 0
        self._consecutive_errors = 0
        self._last_error = None

    def close(self) -> None:
        """释放CAN接口（幂等，重复调用安全）"""
        self._running = False
        bus = self._bus
        self._bus = None
        if bus is not None:
            try:
                bus.shutdown()
            except Exception as exc:  # 关闭失败不该掩盖主流程，但要留下痕迹便于排查
                self._last_error = f"shutdown failed: {type(exc).__name__}: {exc}"

    def recv(self, timeout: float | None = None) -> CANFrame | None:
        """从总线读取**单帧**，超时返回 None

        stream() 面向「持续采集一批帧」，而 UDS / ISO-TP 这类请求-应答协议
        需要「精确等一帧」的语义（见 uds_protocol/can_transport.py）。两者共用
        这一处底层收帧逻辑，避免错误帧过滤与错误计数各写一份而走样。

        Args:
            timeout: 本次等待秒数；None 表示沿用实例的 recv_timeout

        Returns:
            收到的 CANFrame；超时、或该帧被 ignore_error_frames 过滤掉时返回 None

        Raises:
            RuntimeError: 接口打不开，或连续 recv 异常达到 max_consecutive_errors
        """
        if self._bus is None:
            self.open()

        bus = self._bus
        can = self._can
        if bus is None or can is None:
            raise RuntimeError("CAN接口打开失败，无法读取")

        try:
            msg = bus.recv(timeout=self.recv_timeout if timeout is None else timeout)
        except can.CanError as exc:
            self._errors += 1
            self._consecutive_errors += 1
            self._last_error = f"{type(exc).__name__}: {exc}"
            if self._consecutive_errors >= self.max_consecutive_errors:
                raise RuntimeError(
                    f"CAN总线连续 {self._consecutive_errors} 次读取失败，已停止采集。"
                    f"最后一次错误：{self._last_error}"
                ) from exc
            return None

        if msg is None:
            return None  # recv 超时，属于正常等待，不是错误

        self._consecutive_errors = 0

        if self.ignore_error_frames and msg.is_error_frame:
            return None

        self._frames_read += 1
        return self._to_frame(msg)

    def stream(self) -> Iterator[CANFrame]:
        """从总线实时读取CAN帧

        recv 超时不会终止循环，所以调用方随时可以 stop() 或 Ctrl+C；
        接口被关闭、调用 stop()、到达 duration 截止时间、或连续异常超过
        max_consecutive_errors 时停止。

        Yields:
            CANFrame: 收到的原始CAN帧（已过滤错误帧，若 ignore_error_frames 为真）

        Raises:
            RuntimeError: 连续 recv 异常达到上限，典型原因是适配器被拔出或总线 bus-off
        """
        if self._bus is None:
            self.open()

        # 用 monotonic 算截止时间：墙钟会被 NTP 校时拨动，不能用来计时
        deadline = None if self.duration is None else time.monotonic() + self.duration

        while self._running and self._bus is not None:
            if deadline is None:
                timeout = self.recv_timeout
            else:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break  # 到达采集时长上限
                # 别让 recv 睡过头：把本次超时压到剩余时间，静默总线也能按时返回
                timeout = min(self.recv_timeout, remaining)

            frame = self.recv(timeout)
            if frame is None:
                continue  # 超时或被过滤，继续等下一帧
            yield frame

    # ------------------------------------------------------------------
    # 实车对接辅助
    # ------------------------------------------------------------------

    def send(
        self,
        frame_id: int,
        data: bytes,
        is_extended: bool = False,
        timeout: float = 1.0,
    ) -> None:
        """向总线发送一帧

        OBD-II / UDS 诊断是「请求-应答」模型，光会收不够，还得能发——
        例如向功能寻址 0x7DF 发 [0x02, 0x10, 0x01] 请求进入默认会话。

        Args:
            frame_id: CAN 仲裁ID
            data: 数据域（经典CAN 0-8 字节，CAN-FD 最多 64 字节）
            is_extended: True 表示 29 位扩展ID
            timeout: 发送超时秒数

        Raises:
            RuntimeError: 接口尚未打开
        """
        if self._bus is None or self._can is None:
            raise RuntimeError("CAN接口尚未打开，请先调用 open() 或使用 with 语句")
        msg = self._can.Message(
            arbitration_id=frame_id,
            data=data,
            is_extended_id=is_extended,
        )
        self._bus.send(msg, timeout=timeout)

    def stop(self) -> None:
        """请求 stream() 循环尽快退出

        只写一个 bool，因此可以从别的线程安全调用（例如 Streamlit 的停止按钮）。
        """
        self._running = False

    @property
    def is_open(self) -> bool:
        """CAN接口是否已打开"""
        return self._bus is not None

    @property
    def stats(self) -> dict[str, Any]:
        """采集统计，风格对齐 InProcessBroker.stats，供脚本摘要与排障使用"""
        return {
            "interface": self.interface,
            "channel": str(self.channel),
            "bitrate": self.bitrate,
            "is_open": self._bus is not None,
            "frames_read": self._frames_read,
            "errors": self._errors,
            "consecutive_errors": self._consecutive_errors,
            "last_error": self._last_error,
        }

    def __repr__(self) -> str:
        state = "open" if self._bus is not None else "closed"
        return (
            f"CANBusReader(interface={self.interface!r}, channel={self.channel!r}, "
            f"bitrate={self.bitrate}, state={state}, frames_read={self._frames_read})"
        )

    # ------------------------------------------------------------------
    # 内部方法
    # ------------------------------------------------------------------

    @staticmethod
    def _require_can() -> Any:
        """惰性加载 python-can，缺失时给出与项目其他惰性依赖一致的友好提示

        遵循 data_pipeline/log_replayer.py 里 pyarrow 的既有做法：
        顶层不 import 第三方重依赖，让没装硬件库的人也能正常跑虚拟仿真。
        """
        try:
            import can
        except ImportError as exc:
            raise ImportError(
                "python-can is required for real CAN bus capture: pip install python-can"
            ) from exc
        return can

    def _to_frame(self, msg: Any) -> CANFrame:
        """can.Message → CANFrame

        注意 msg.data 是 bytearray（可变），必须 bytes() 复制一份再装进 CANFrame：
        驱动可能复用同一块缓冲区，不复制的话所有帧会指向同一份数据并被后续帧覆盖。
        """
        timestamp = msg.timestamp
        if not timestamp:  # 个别后端不填时间戳，退回本地时钟
            timestamp = CANDataSource.now()
        channel = msg.channel
        return CANFrame(
            frame_id=msg.arbitration_id,
            data=bytes(msg.data),
            timestamp=float(timestamp),
            is_extended=bool(msg.is_extended_id),
            channel=str(channel) if channel is not None else None,
        )
