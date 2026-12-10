#!/usr/bin/env python3
"""CAN实时采集命令行工具

Usage:
    # 虚拟ECU仿真采集（无需硬件）
    python scripts/can_capture.py --source virtual --scenario mixed --duration 30

    # 采集并保存到CSV
    python scripts/can_capture.py --source virtual --output data/raw/ --duration 60

    # 回放历史日志
    python scripts/can_capture.py --source replay --input data/raw/can_log_xxx.csv

    # 注入故障测试
    python scripts/can_capture.py --source virtual --fault-after 10 --fault-type cell_overvolt

    # P6 实车对接：USB-CAN/OBD-II 适配器（Windows 串口）
    python scripts/can_capture.py --source real --interface slcan --channel COM3 \
        --bitrate 500000 --decode

    # P6 实车对接：树莓派 / Linux SocketCAN（PiCAN、Waveshare CAN HAT）
    python scripts/can_capture.py --source real --interface socketcan --channel can0 --decode

    # 无硬件验证 real 通路：python-can 自带虚拟总线
    python scripts/can_capture.py --source real --interface virtual --channel vcan0
"""

from __future__ import annotations

import argparse
import signal
import sys
import time
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.can_capture import CANBusReader, LogReplayer, VirtualECU
from src.can_capture.log_writer import CANLogWriter
from src.can_parser import CANDecoder, DBCParser

# Windows 控制台默认 GBK/CP936，直接 print ✅ ▶ 💾 等字符会抛 UnicodeEncodeError，
# 所以入口处统一把标准输出切到 UTF-8。
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="CAN实时采集工具 - 支持虚拟ECU、真实总线、日志回放",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    parser.add_argument(
        "--source", "-s",
        choices=["virtual", "replay", "real"],
        default="virtual",
        help="数据源类型：virtual=仿真ECU, replay=回放日志, real=真实CAN总线 (default: virtual)",
    )
    parser.add_argument(
        "--dbc",
        default="data/dbc_files/sample_powertrain.dbc",
        help="DBC文件路径 (default: data/dbc_files/sample_powertrain.dbc)",
    )
    parser.add_argument(
        "--scenario",
        choices=["idle", "accel", "decel", "charge", "mixed"],
        default="mixed",
        help="虚拟ECU仿真场景 (default: mixed)",
    )
    parser.add_argument(
        "--cycle-ms",
        type=int,
        default=100,
        help="报文发送周期ms (default: 100)",
    )
    parser.add_argument(
        "--duration", "-d",
        type=float,
        default=None,
        help="采集持续时间秒 (None=持续运行直到Ctrl+C)",
    )
    parser.add_argument(
        "--output", "-o",
        default=None,
        help="日志输出目录 (None=仅打印到终端)",
    )
    parser.add_argument(
        "--input", "-i",
        default=None,
        help="回放模式的输入日志文件路径",
    )

    # ---- P6 实车对接参数（仅 --source real 生效）----
    # 这里不用 argparse choices 限制：python-can 支持 22 种接口，写死会挡住
    # vector/ixxat/gs_usb 等合法值。接口名是否合法交给 CANBusReader.open() 校验，
    # 它会把 python-can 真正支持的接口全列出来，比 argparse 的报错更有用。
    parser.add_argument(
        "--interface",
        default="slcan",
        help="python-can 接口名，常用: slcan(USB-CAN适配器) / socketcan(树莓派,Linux) / "
             "pcan / kvaser / vector / gs_usb / virtual(无硬件自测) (default: slcan)",
    )
    parser.add_argument(
        "--channel",
        default=None,
        help="CAN 通道：slcan 填串口号(COM3, /dev/ttyUSB0)，socketcan 填网卡名(can0)，"
             "virtual 任意字符串。不填则按 interface 取合理默认值",
    )
    parser.add_argument(
        "--bitrate",
        type=int,
        default=500000,
        help="CAN 总线波特率 bit/s (default: 500000，乘用车量产网主流速率)",
    )
    parser.add_argument(
        "--recv-timeout",
        type=float,
        default=1.0,
        help="单次总线读取超时秒数，决定 Ctrl+C 的响应灵敏度 (default: 1.0)",
    )

    parser.add_argument(
        "--realtime",
        # BooleanOptionalAction 自动生成 --realtime / --no-realtime 一对开关。
        # 原来写的是 action="store_true" + default=True，store_true 只会把值设成 True，
        # 叠上默认值 True 就等于这个参数永远为真、命令行根本关不掉。
        action=argparse.BooleanOptionalAction,
        default=True,
        help="回放时按原始时间间隔；--no-realtime 则尽快回放不等间隔 (default: True)",
    )
    parser.add_argument(
        "--speed",
        type=float,
        default=1.0,
        help="回放速度倍率 (default: 1.0)",
    )
    parser.add_argument(
        "--fault-after",
        type=float,
        default=None,
        help="运行N秒后注入故障",
    )
    parser.add_argument(
        "--fault-type",
        choices=["cell_overvolt", "temp_runaway", "can_timeout"],
        default="cell_overvolt",
        help="故障类型 (default: cell_overvolt)",
    )
    parser.add_argument(
        "--decode",
        action="store_true",
        help="实时解码并显示信号物理值",
    )
    parser.add_argument(
        "--quiet", "-q",
        action="store_true",
        help="静默模式，仅输出统计信息",
    )

    return parser.parse_args()


def main() -> None:
    args = parse_args()

    # Graceful shutdown on Ctrl+C
    running = True

    def signal_handler(sig, frame):
        nonlocal running
        print("\n⏹  收到停止信号，正在优雅退出...")
        running = False

    signal.signal(signal.SIGINT, signal_handler)

    # Setup data source
    if args.source == "virtual":
        source = VirtualECU(
            dbc_path=args.dbc,
            cycle_ms=args.cycle_ms,
            scenario=args.scenario,
            inject_fault_after=args.fault_after,
            fault_type=args.fault_type,
        )
        print(f"🔧 虚拟ECU仿真器 | 场景: {args.scenario} | 周期: {args.cycle_ms}ms")
        if args.fault_after:
            print(f"⚠️  将在 {args.fault_after}s 后注入故障: {args.fault_type}")
    elif args.source == "replay":
        if not args.input:
            print("❌ 回放模式需要指定 --input 参数")
            sys.exit(1)
        source = LogReplayer(
            log_path=args.input,
            realtime=args.realtime,
            speed_factor=args.speed,
        )
        print(f"📂 日志回放: {args.input} | 速度: {args.speed}x")
    elif args.source == "real":
        # channel 留 None 交给 CANBusReader.open() 处理：它知道每个接口的默认通道，
        # 也能按「缺库 → 接口名非法 → 缺 channel → 设备打不开」的优先级报错。
        # 在脚本层抢先兜底会打乱这个顺序，让 --interface bogus 报出「没有默认通道」。
        source = CANBusReader(
            interface=args.interface,
            channel=args.channel,
            bitrate=args.bitrate,
            recv_timeout=args.recv_timeout,
            duration=args.duration,
        )
        # 提前 open()：硬件问题（没插适配器、串口被占用、缺 pyserial）要立刻给出
        # 可读提示，而不是等 with 语句里抛一屏 traceback。CANBusReader.open() 幂等，
        # 后面 with source: 再调一次不会重建设备句柄。
        try:
            source.open()
        except (ImportError, ValueError, RuntimeError) as exc:
            print(f"❌ 无法打开CAN接口: {exc}")
            sys.exit(1)

        print(
            f"🔌 真实CAN总线 | interface: {args.interface} "
            f"| channel: {source.resolved_channel} | bitrate: {args.bitrate} bit/s"
        )
        hint = CANBusReader.INTERFACE_HINTS.get(args.interface)
        if hint:
            print(f"   ℹ️  {hint}")
    else:
        print(f"❌ 未知数据源: {args.source}")
        sys.exit(1)

    # Setup decoder (optional)
    decoder = None
    if args.decode:
        dbc_path = Path(args.dbc)
        if dbc_path.exists():
            parser = DBCParser(dbc_path)
            decoder = CANDecoder(parser)
            print(f"📖 DBC加载完成: {parser.message_count} messages, {parser.signal_count} signals")
        else:
            print(f"⚠️  DBC文件不存在: {args.dbc}，跳过解码")

    # Setup log writer (optional)
    writer = None
    if args.output:
        writer = CANLogWriter(output_dir=args.output)
        writer.open()
        print(f"💾 日志输出: {args.output}")

    # Main capture loop
    print(
        "\n▶  开始采集... "
        f"{'(Ctrl+C 停止)' if args.duration is None else f'(持续 {args.duration}s)'}\n"
    )
    start_time = time.time()
    frame_count = 0

    try:
        with source:
            for frame in source.stream():
                if not running:
                    break

                # Duration limit check
                if args.duration and (time.time() - start_time) >= args.duration:
                    break

                frame_count += 1

                # Write to log
                if writer:
                    writer.write(frame)

                # Decode and display
                if decoder and not args.quiet:
                    decoded = decoder.decode(frame.frame_id, frame.data, frame.timestamp)
                    if decoded:
                        elapsed = frame.timestamp - start_time
                        signals_str = " | ".join(
                            f"{s.name}={s.physical_value:.2f}{s.unit}"
                            for s in decoded.signals.values()
                        )
                        print(f"[{elapsed:7.2f}s] {decoded.message_name}: {signals_str}")
                elif not args.quiet:
                    elapsed = time.time() - start_time
                    print(f"[{elapsed:7.2f}s] {frame}")

                # Progress indicator every 100 frames
                if args.quiet and frame_count % 100 == 0:
                    elapsed = time.time() - start_time
                    rate = frame_count / elapsed if elapsed > 0 else 0
                    print(f"  📊 {frame_count} frames | {elapsed:.1f}s | {rate:.1f} Hz", end="\r")

    except KeyboardInterrupt:
        pass
    finally:
        # Cleanup
        if writer:
            writer.close()

        # Print summary
        elapsed = time.time() - start_time
        rate = frame_count / elapsed if elapsed > 0 else 0
        print(f"\n{'='*50}")
        print("📊 采集统计:")
        print(f"   总帧数: {frame_count}")
        print(f"   时长:   {elapsed:.2f}s")
        print(f"   速率:   {rate:.1f} Hz")
        if writer:
            print(f"   写入:   {writer.frames_written} frames ({writer.rate_hz:.1f} Hz)")
        if isinstance(source, CANBusReader):
            st = source.stats
            print(f"   接口:   {st['interface']} / {st['channel']} @ {st['bitrate']} bit/s")
            if st["errors"]:
                print(f"   总线错误: {st['errors']} 次 | 最后一次: {st['last_error']}")
        print(f"{'='*50}")


if __name__ == "__main__":
    main()
