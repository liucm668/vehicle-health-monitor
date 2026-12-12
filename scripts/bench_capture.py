#!/usr/bin/env python3
"""台架 CAN 采集脚本（v1.2 阶段 A）

面向「USB-CAN 适配器 + 开发板/台架」场景，比通用 can_capture.py 多了：
  1. 硬件自检：枚举串口、检测适配器、验证 python-can 后端
  2. 环回测试：用 virtual 接口自发自收，验证编解码链路
  3. 安全提示：台架接线检查清单（终端电阻、共地、绝缘）
  4. 正式采集：接真实适配器，解码落库，实时看板

用法：
  # 无硬件预演（环回测试）
  python scripts/bench_capture.py --mode loopback

  # 硬件自检（列出可用设备）
  python scripts/bench_capture.py --mode probe

  # 正式台架采集（需接 USB-CAN 适配器）
  python scripts/bench_capture.py --mode capture --interface slcan --channel COM3 --bitrate 500000

  # 采集 + 接入完整管道（SOC/SOH/告警）
  python scripts/bench_capture.py --mode capture --interface slcan --channel COM3 --pipeline
"""
from __future__ import annotations

import argparse
import signal
import sys
import time
from pathlib import Path

# 仓库根（脚本自身定位，与 CWD 无关）
REPO_ROOT = Path(__file__).resolve().parent.parent

# 确保 src 在路径上
sys.path.insert(0, str(REPO_ROOT / "src"))

# Windows 控制台 UTF-8
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def mode_probe() -> int:
    """硬件自检：枚举可用 CAN 接口和串口设备"""
    print("=" * 60)
    print("🔍 硬件自检模式")
    print("=" * 60)

    # 1. python-can 版本和支持的接口
    try:
        import can
        print(f"\n✅ python-can {can.__version__}")
        print(f"   支持接口: {len(can.VALID_INTERFACES)} 种")
    except ImportError:
        print("\n❌ python-can 未安装")
        print("   修复: pip install python-can")
        return 1

    # 2. pyserial（slcan/serial 后端需要）
    try:
        import serial
        print(f"\n✅ pyserial {serial.__version__}")
    except ImportError:
        print("\n⚠️  pyserial 未安装（slcan/serial 后端需要）")
        print("   修复: pip install pyserial")

    # 3. 枚举串口设备
    try:
        import serial.tools.list_ports as lp
        ports = list(lp.comports())
        if ports:
            print(f"\n📡 检测到 {len(ports)} 个串口设备:")
            for p in ports:
                print(f"   {p.device:12s} {p.description}")
                print(f"   {'':12s} HWID: {p.hwid}")
        else:
            print("\n📡 串口设备: 无")
            print("   提示: USB-CAN 适配器（CANable/USB2CAN）会显示为串口")
    except ImportError:
        print("\n⚠️  无法枚举串口（pyserial 未安装）")

    # 4. 检测常见 CAN 适配器
    print("\n🔌 常见 USB-CAN 适配器检测:")
    adapters = [
        ("slcan", "CANable / USB2CAN / LAWICEL SLCAN 固件"),
        ("gs_usb", "candleLight / gs_usb 固件"),
        ("pcan", "PEAK PCAN-USB"),
        ("kvaser", "Kvaser Leaf / MemoCan"),
        ("vector", "Vector VN16xx"),
        ("ixxat", "IXXAT USB-to-CAN"),
        ("canalystii", "CANalyst-II（创芯科技）"),
        ("seeedstudio", "Seeed Studio CAN-BUS Shield"),
    ]
    for iface, desc in adapters:
        if iface in can.VALID_INTERFACES:
            print(f"   ✅ {iface:15s} {desc}")
        else:
            print(f"   ❌ {iface:15s} {desc}（python-can 不支持）")

    # 5. 台架接线检查清单
    print("\n" + "=" * 60)
    print("📋 台架接线检查清单（正式采集前必读）")
    print("=" * 60)
    checklist = [
        "□ 终端电阻: CAN_H-CAN_L 之间 120Ω（万用表量，断电测）",
        "□ 共地: 适配器 GND 与台架 GND 连通",
        "□ 绝缘: 适配器与台架电源隔离（或用 USB 隔离器）",
        "□ 波特率: 适配器与台架节点一致（默认 500kbps）",
        "□ 线序: CAN_H→CAN_H, CAN_L→CAN_L（反了会烧收发器）",
        "□ 供电: 台架节点独立供电，不从适配器取电",
    ]
    for item in checklist:
        print(f"   {item}")

    print("\n✅ 自检完成。下一步:")
    print("   1. 无硬件预演: python scripts/bench_capture.py --mode loopback")
    print("   2. 正式采集:   python scripts/bench_capture.py --mode capture "
          "--interface slcan --channel COM3")
    return 0


def mode_loopback(duration: float = 5.0) -> int:
    """环回测试：用 virtual 接口自发自收，验证编解码链路"""
    print("=" * 60)
    print("🔄 环回测试模式（virtual 接口，无需硬件）")
    print("=" * 60)

    from can_capture.virtual_bms import VirtualBms
    from can_parser.can_decoder import CANDecoder
    from can_parser.dbc_parser import DBCParser

    dbc_path = REPO_ROOT / "data/dbc_files/sample_bms_gbt38661.dbc"
    if not dbc_path.exists():
        print(f"❌ DBC 文件不存在: {dbc_path}")
        return 1

    parser = DBCParser(dbc_path)
    decoder = CANDecoder(parser)
    print(f"\n📖 DBC 加载: {parser.message_count} messages, {parser.signal_count} signals")

    # 创建虚拟 BMS（realtime=False 快速跑）
    bms = VirtualBms(
        dbc_path=str(dbc_path),
        scenario="drive",
        realtime=False,
        cycle_sec=0.1,
        duration=duration,
        seed=42,
    )

    print(f"\n▶  发送 {duration}s 虚拟帧...")
    frame_count = 0
    decode_count = 0
    start = time.time()

    for frame in bms.stream():
        frame_count += 1
        decoded = decoder.decode(frame.frame_id, frame.data, frame.timestamp)
        if decoded:
            decode_count += 1
            if frame_count <= 3 or frame_count % 50 == 0:
                sigs = ", ".join(f"{s.name}={s.physical_value:.1f}{s.unit}"
                                 for s in list(decoded.signals.values())[:3])
                print(f"   帧{frame_count:3d}: {decoded.message_name} → {sigs}...")

    elapsed = time.time() - start
    print("\n✅ 环回测试完成:")
    print(f"   发送帧数: {frame_count}")
    print(f"   解码成功: {decode_count} ({decode_count/frame_count*100:.1f}%)" if
          frame_count else "   解码成功: 0 (无帧)")
    print(f"   耗时: {elapsed:.2f}s")
    print(f"   吞吐: {frame_count/elapsed:.1f} 帧/s" if elapsed > 0 else "   吞吐: N/A")

    if decode_count == frame_count:
        print("\n🎉 编解码链路 100% 通过，可以接真实硬件了")
        return 0
    else:
        print(f"\n⚠️  有 {frame_count - decode_count} 帧未解码，检查 DBC 与帧 ID 是否匹配")
        return 1


def mode_capture(args: argparse.Namespace) -> int:
    """正式台架采集：接真实 USB-CAN 适配器"""
    print("=" * 60)
    print("🔌 台架采集模式")
    print("=" * 60)

    from can_capture.can_bus_reader import CANBusReader
    from can_parser.can_decoder import CANDecoder
    from can_parser.dbc_parser import DBCParser

    # 安全提示
    print("\n⚠️  安全提示:")
    print("   1. 确认终端电阻 120Ω（CAN_H-CAN_L 之间）")
    print("   2. 确认共地（适配器 GND ↔ 台架 GND）")
    print("   3. 确认波特率一致（默认 500kbps）")
    print("   4. 确认线序正确（CAN_H→CAN_H, CAN_L→CAN_L）")
    print("   5. 采集过程中不要插拔适配器")
    input("\n按 Enter 继续，Ctrl+C 取消...")

    # 打开 CAN 接口
    print(f"\n🔧 打开 CAN 接口: {args.interface} / {args.channel or '(默认)'}")
    reader = CANBusReader(
        interface=args.interface,
        channel=args.channel,
        bitrate=args.bitrate,
        recv_timeout=args.recv_timeout,
        duration=args.duration,
    )

    try:
        reader.open()
    except (ImportError, ValueError, RuntimeError) as exc:
        print(f"\n❌ 无法打开 CAN 接口: {exc}")
        print("\n排查步骤:")
        print("   1. 运行 python scripts/bench_capture.py --mode probe 检查硬件")
        print("   2. 确认适配器已插入并被系统识别")
        print("   3. 确认串口号正确（Windows 设备管理器 → 端口）")
        print("   4. 确认没有其他程序占用该串口")
        return 1

    print(f"✅ CAN 接口已打开: {reader.resolved_channel} @ {args.bitrate} bit/s")

    # 加载 DBC（相对路径优先按 CWD，找不到时回退仓库根，保证任意目录可跑）
    dbc_path = Path(args.dbc)
    if not dbc_path.is_absolute() and not dbc_path.exists():
        fallback = REPO_ROOT / dbc_path
        if fallback.exists():
            dbc_path = fallback
    if not dbc_path.exists():
        print(f"❌ DBC 文件不存在: {dbc_path}")
        reader.close()
        return 1

    parser = DBCParser(dbc_path)
    decoder = CANDecoder(parser)
    print(f"📖 DBC 加载: {parser.message_count} messages, {parser.signal_count} signals")

    # 可选：接入完整管道
    orchestrator = None
    if args.pipeline:
        from data_pipeline.pipeline_orchestrator import PipelineOrchestrator
        from data_pipeline.time_series_store import TimeSeriesStore

        store = TimeSeriesStore(db_path=args.db or ":memory:")
        store.open()
        orchestrator = PipelineOrchestrator(store=store, vehicle_id=args.vehicle_id)
        orchestrator.enable_soc_estimation()
        orchestrator.enable_soh_estimation()
        orchestrator.enable_thermal_protection()
        orchestrator.start()
        print(f"🚀 管道已启动: SOC + SOH + 热失控保护 (vehicle={args.vehicle_id})")

    # 信号处理
    running = True

    def signal_handler(sig, frame):
        nonlocal running
        print("\n⏹  收到停止信号，正在优雅退出...")
        running = False

    signal.signal(signal.SIGINT, signal_handler)

    # 采集循环
    msg = "(Ctrl+C 停止)" if args.duration is None else f"(持续 {args.duration}s)"
    print(f"\n▶  开始采集... {msg}\n")
    frame_count = 0
    decode_count = 0
    start_time = time.time()

    try:
        with reader:
            for frame in reader.stream():
                if not running:
                    break

                if args.duration and (time.time() - start_time) >= args.duration:
                    break

                frame_count += 1

                # 解码
                decoded = decoder.decode(frame.frame_id, frame.data, frame.timestamp)
                if decoded:
                    decode_count += 1

                    # 接入管道
                    if orchestrator:
                        signals = {
                            s.name: {"value": s.physical_value, "unit": s.unit, "raw": s.raw_value}
                            for s in decoded.signals.values()
                        }
                        orchestrator.on_decoded_frame(
                            decoded.message_name, signals, frame.timestamp
                        )

                    # 实时显示（非静默模式）
                    if not args.quiet and (frame_count <= 5 or frame_count % 100 == 0):
                        elapsed = frame.timestamp - start_time
                        sigs = " | ".join(f"{s.name}={s.physical_value:.1f}{s.unit}"
                                         for s in list(decoded.signals.values())[:4])
                        print(f"   [{elapsed:6.1f}s] {decoded.message_name}: {sigs}")

    except KeyboardInterrupt:
        pass
    finally:
        if orchestrator:
            orchestrator.stop()
            print(f"\n📊 管道统计: {orchestrator.stats}")

    elapsed = time.time() - start_time
    print("\n✅ 采集完成:")
    print(f"   总帧数: {frame_count}")
    print(f"   解码成功: {decode_count} ({decode_count/frame_count*100:.1f}% )" if
          frame_count else "   解码成功: 0")
    print(f"   耗时: {elapsed:.2f}s")
    print(f"   吞吐: {frame_count/elapsed:.1f} 帧/s" if elapsed > 0 else "")

    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="台架 CAN 采集脚本（v1.2）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--mode", "-m",
        choices=["probe", "loopback", "capture"],
        default="probe",
        help="运行模式: probe=硬件自检, loopback=环回测试, capture=正式采集 (default: probe)",
    )
    parser.add_argument(
        "--duration", "-d", type=float, default=None,
        help="采集时长秒 (None=直到 Ctrl+C)",
    )
    parser.add_argument(
        "--dbc", default="data/dbc_files/sample_bms_gbt38661.dbc",
        help="DBC 文件路径",
    )
    parser.add_argument("--interface", default="slcan", help="python-can 接口名 (default: slcan)")
    parser.add_argument("--channel", default=None, help="CAN 通道（串口号/网卡名）")
    parser.add_argument(
        "--bitrate", type=int, default=500000,
        help="波特率 bit/s (default: 500000)",
    )
    parser.add_argument("--recv-timeout", type=float, default=1.0, help="读取超时秒 (default: 1.0)")
    parser.add_argument("--pipeline", action="store_true", help="接入完整管道（SOC/SOH/告警）")
    parser.add_argument("--vehicle-id", default="bench001", help="车辆 ID (default: bench001)")
    parser.add_argument("--db", default=None, help="数据库路径 (default: :memory:)")
    parser.add_argument("--quiet", "-q", action="store_true", help="静默模式")

    args = parser.parse_args()

    if args.mode == "probe":
        return mode_probe()
    elif args.mode == "loopback":
        return mode_loopback(duration=args.duration or 5.0)
    elif args.mode == "capture":
        return mode_capture(args)
    else:
        print(f"❌ 未知模式: {args.mode}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
