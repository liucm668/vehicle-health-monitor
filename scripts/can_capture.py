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
"""

from __future__ import annotations

import argparse
import signal
import sys
import time
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.can_capture import LogReplayer, VirtualECU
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
        choices=["virtual", "replay"],
        default="virtual",
        help="数据源类型 (default: virtual)",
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
    parser.add_argument(
        "--realtime",
        action="store_true",
        default=True,
        help="回放时按原始时间间隔 (default: True)",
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
        print(f"{'='*50}")


if __name__ == "__main__":
    main()
