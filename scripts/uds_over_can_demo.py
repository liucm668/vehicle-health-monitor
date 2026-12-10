"""UDS over CAN 诊断脚本（P6）

把 UdsClient 挂到真实 CAN 总线上，走 ISO-TP（ISO 15765-2）分段传输，
而不是 P5 那样的进程内直连。

为什么单独一个脚本而不改 uds_demo.py：
  uds_demo.py 演示的是「协议本身」——服务号、子功能、NRC、安全访问算法，
  进程内直连最容易看懂；本脚本演示的是「协议怎么过总线」——0x7E0/0x7E8
  上的单帧、首帧、连续帧、流控帧。两件事混在一个脚本里会互相淹没。

两种运行模式：
  1) --loopback（默认）：不需要任何硬件。脚本自己在 python-can 的 virtual
     总线上同时起诊断仪和 ECU 两侧，完整跑一遍 ISO-TP 分段与流控。
  2) 实车 / CAN 分析仪：
       python scripts/uds_over_can_demo.py --interface slcan --channel COM3
       python scripts/uds_over_can_demo.py --interface socketcan --channel can0
     此时只起诊断仪侧，ECU 由真车提供。

用法示例：
  python scripts/uds_over_can_demo.py                          # loopback，看全流程
  python scripts/uds_over_can_demo.py --duration 5             # loopback 跑久一点
  python scripts/uds_over_can_demo.py --interface virtual --channel vcan0 --loopback
  python scripts/uds_over_can_demo.py --interface slcan --channel COM3 --tx-id 0x7E0 --rx-id 0x7E8
"""

from __future__ import annotations

import argparse
import sys
import threading
import time
from pathlib import Path

# Windows 控制台默认 GBK/CP936，直接 print ✅ ▶ 💾 等字符会抛 UnicodeEncodeError，
# 所以入口处统一把标准输出切到 UTF-8。
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from uds_protocol.can_transport import (  # noqa: E402
    CanBusReaderLink,
    UdsCanTransport,
    UdsEcuCanNode,
)
from uds_protocol.constants import RESET_TYPE, SESSION_TYPE  # noqa: E402
from uds_protocol.ecu_simulator import EcuSimulator  # noqa: E402
from uds_protocol.isotp import CAN_CLASSIC_DLC, IsoTpConfig, describe_frame  # noqa: E402
from uds_protocol.uds_client import UdsClient  # noqa: E402

# describe_frame() 返回的 type 是 IsoTpFrameType 的成员名（SINGLE/FIRST/...），
# 这里翻成人话；线上报文习惯用 SF/FF/CF/FC 这套缩写
FRAME_KIND = {
    "SINGLE": "SF 单帧",
    "FIRST": "FF 首帧",
    "CONSECUTIVE": "CF 连续帧",
    "FLOW_CONTROL": "FC 流控帧",
}
DIR_MARK = {"tx": "→", "rx": "←"}


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="UDS over CAN 演示：ISO-TP 分段传输 + 7 个诊断服务",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--interface", default="virtual",
                        help="python-can 接口名（virtual/slcan/socketcan/pcan/...）")
    parser.add_argument("--channel", default=None,
                        help="通道名；缺省时按 interface 取默认值（virtual→vcan0, slcan→COM3）")
    parser.add_argument("--bitrate", type=int, default=500000, help="CAN 波特率")
    parser.add_argument("--tx-id", default="0x7E0", help="诊断仪发送 ID（请求）")
    parser.add_argument("--rx-id", default="0x7E8", help="诊断仪接收 ID（响应）")
    parser.add_argument("--extended", action="store_true",
                        help="使用 29 位扩展帧（UDS on CAN 也允许，常见于 0x18DAF1xx）")
    parser.add_argument("--loopback", action=argparse.BooleanOptionalAction, default=True,
                        help="在 virtual 总线上自己起一个 ECU 侧节点；--no-loopback 则只当诊断仪")
    parser.add_argument("--duration", type=float, default=None,
                        help="演示结束后继续挂着 ECU 侧节点的秒数（便于另开窗口观察）")
    parser.add_argument("--quiet-wire", action="store_true",
                        help="不逐帧打印线上报文，只看服务层结果")
    return parser.parse_args(argv)


def parse_can_id(text: str) -> int:
    """接受 0x7E0 / 7E0 / 2016 三种写法"""
    return int(text, 16) if text.lower().startswith("0x") else int(text, 0)


def print_wire_trace(trace: list[dict], tx_id: int, rx_id: int) -> None:
    """把 UdsCanTransport.last_trace 逐帧打印出来

    这是本脚本的核心价值：P5 的 uds_demo.py 只能看到「请求进、响应出」，
    看不到一个 20 字节的 VIN 响应在线上是怎么被切成 1 个 FF + 2 个 CF 的。
    """
    if not trace:
        print("    (无报文)")
        return
    for entry in trace:
        raw = bytes.fromhex(entry["data"].replace(" ", ""))
        info = describe_frame(raw)
        mark = DIR_MARK.get(entry["dir"], "?")
        # tx 是诊断仪发出的，arb_id 应当是 tx_id；rx 反之。用实际值而非推导值
        arb = entry["arb_id"]
        who = "tester" if arb == tx_id else ("ecu" if arb == rx_id else f"0x{arb:X}")
        label = FRAME_KIND.get(info["type"], info["type"])
        detail = ""
        if info.get("total_len") is not None:
            detail = f" 声明总长={info['total_len']}"
        if info.get("payload_len") is not None:
            detail += f" 本帧载荷={info['payload_len']}B"
        if info.get("sequence_number") is not None:
            detail += f" SN={info['sequence_number']}"
        if info.get("flow_status"):
            detail += (
                f" status={info['flow_status']}"
                f" BS={info.get('block_size')} STmin={info.get('st_min_seconds')}s"
            )
        print(f"    {mark} [{who:>6}] {label:<10} {entry['data']}{detail}")


def banner(title: str) -> None:
    print()
    print("=" * 72)
    print(f"  {title}")
    print("=" * 72)


def run_demo(client: UdsClient, transport: UdsCanTransport,
             tx_id: int, rx_id: int, quiet_wire: bool) -> dict[str, object]:
    """依次跑 6 个诊断请求，返回统计信息"""
    results: dict[str, object] = {}
    steps = [
        (
            "1. 切到扩展会话 0x03",
            "session",
            lambda: client.switch_session(SESSION_TYPE.EXTENDED),
        ),
        ("2. 读 VIN (DID F190, 17字节)", "vin", lambda: client.read_vin()),
        ("3. TesterPresent 保持会话", "tester", lambda: client.tester_present()),
        (
            # 首参是状态掩码(status_mask)而不是子功能号：0xFF = 所有状态的 DTC 都算
            "4. 读 DTC 数量",
            "dtc_count",
            lambda: client.read_number_of_dtcs(0xFF),
        ),
        (
            "5. 按状态掩码读 DTC 列表",
            "dtc_list",
            lambda: client.read_dtcs_by_status(0xFF),
        ),
        # 硬复位要求先在扩展会话里，所以必须排在第 1 步之后
        ("6. 硬复位 ECU", "reset", lambda: client.ecu_reset(RESET_TYPE.HARD_RESET)),
    ]

    for title, key, action in steps:
        banner(title)
        # transport.last_trace 是「最近一次事务」的轨迹，会一直留着上一次的。
        # 如果这一步在发包之前就抛了异常（比如枚举名写错），trace 还是上一步的，
        # 直接打印会张冠李戴。所以用 requests 计数判断这次到底有没有真的上线。
        before = transport.stats["requests"]
        try:
            value = action()
            ok = True
            err = None
        except Exception as exc:  # noqa: BLE001 - 演示脚本要把任何失败讲清楚
            value, ok, err = None, False, f"{type(exc).__name__}: {exc}"
        went_on_wire = transport.stats["requests"] > before

        if not quiet_wire:
            print("  线上报文：")
            if went_on_wire:
                print_wire_trace(transport.last_trace, tx_id, rx_id)
            else:
                print("    （请求根本没发出去，无线上报文）")

        print("  服务层结果：")
        if ok:
            print(f"    {key} = {value!r}")
        else:
            print(f"    ❌ 失败: {err}")
        results[key] = {"ok": ok, "value": value, "error": err}

        # 单帧/多帧判定：TX 帧数 >1 说明请求本身被分段；RX 帧数 >1 说明响应被分段
        trace = transport.last_trace if went_on_wire else []
        tx_frames = [t for t in trace if t["dir"] == "tx"]
        rx_frames = [t for t in trace if t["dir"] == "rx"]
        segmented = "多帧(分段)" if max(len(tx_frames), len(rx_frames)) > 1 else "单帧"
        print(f"    分段情况: {segmented}  TX={len(tx_frames)}帧 RX={len(rx_frames)}帧")
        results[key]["frames"] = (len(tx_frames), len(rx_frames))

    return results


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    tx_id = parse_can_id(args.tx_id)
    rx_id = parse_can_id(args.rx_id)

    try:
        from can_capture.can_bus_reader import CANBusReader
    except ImportError as exc:
        print(f"❌ 缺少 python-can：{exc}")
        print("   安装：pip install python-can pyserial   （或 uv pip install '.[hardware]'）")
        return 2

    cfg = IsoTpConfig(tx_id=tx_id, rx_id=rx_id, is_extended=args.extended,
                      max_frame_len=CAN_CLASSIC_DLC)

    banner("UDS over CAN 演示（ISO 15765-2 分段传输）")
    print(f"  interface : {args.interface}")
    print(f"  channel   : {args.channel or '(按 interface 取默认)'}")
    print(f"  bitrate   : {args.bitrate} bit/s")
    print(f"  诊断仪 TX : 0x{tx_id:03X}   RX: 0x{rx_id:03X}   扩展帧: {args.extended}")
    print(f"  loopback  : {args.loopback}（自起 ECU 侧节点）")

    ecu_thread: threading.Thread | None = None
    ecu_node: UdsEcuCanNode | None = None
    ecu_reader: CANBusReader | None = None
    stop_event = threading.Event()

    tester_reader = CANBusReader(interface=args.interface, channel=args.channel,
                                 bitrate=args.bitrate, recv_timeout=0.05,
                                 duration=args.duration)
    try:
        tester_reader.open()
    except (ImportError, ValueError, RuntimeError) as exc:
        print(f"❌ 无法打开诊断仪侧 CAN 接口: {exc}")
        return 3
    print(f"  ✅ 诊断仪侧已打开: {tester_reader!r}")

    if args.loopback:
        # ECU 侧用同一个 channel：python-can 的 virtual 接口按 channel 名组成总线，
        # 同名 channel 的两个 Bus 互相可见。实车模式下这段不会执行。
        ecu_reader = CANBusReader(interface=args.interface, channel=args.channel,
                                  bitrate=args.bitrate, recv_timeout=0.05,
                                  duration=args.duration)
        try:
            ecu_reader.open()
        except (ImportError, ValueError, RuntimeError) as exc:
            print(f"❌ 无法打开 ECU 侧 CAN 接口: {exc}")
            tester_reader.close()
            return 3
        ecu_node = UdsEcuCanNode(CanBusReaderLink(ecu_reader), EcuSimulator(), cfg)
        print(f"  ✅ ECU 侧已打开: {ecu_node!r}")

        def serve() -> None:
            try:
                ecu_node.serve(stop_event=stop_event)
            except Exception as exc:  # noqa: BLE001
                print(f"  ⚠️ ECU 侧节点异常退出: {type(exc).__name__}: {exc}")

        ecu_thread = threading.Thread(target=serve, daemon=True, name="uds-ecu-node")
        ecu_thread.start()
        # virtual 总线是异步的，稍等一拍让 ECU 侧线程真正进入 serve 循环，
        # 否则第一个请求可能在 ECU 还没开始收之前就发出去了
        time.sleep(0.3)

    transport = UdsCanTransport(CanBusReaderLink(tester_reader), cfg, p2_timeout=5.0)
    client = UdsClient(transport)

    started = time.monotonic()
    try:
        results = run_demo(client, transport, tx_id, rx_id, args.quiet_wire)
    finally:
        elapsed = time.monotonic() - started
        # 顺序：先叫停 ECU 侧线程，再关两条总线。反过来会让 serve 循环在
        # 已关闭的 bus 上 recv，python-can 会打 "VirtualBus was not properly shut down"
        stop_event.set()
        if ecu_thread is not None:
            ecu_thread.join(timeout=5.0)
        if ecu_reader is not None:
            ecu_reader.close()
        tester_reader.close()

    banner("汇总")
    ok_count = sum(1 for r in results.values() if r["ok"])
    # virtual 总线是纯内存队列，一次往返不到 1ms，用秒显示会全是 0.00
    print(f"  成功 {ok_count}/{len(results)} 个诊断请求，耗时 {elapsed * 1000:.1f}ms")
    print(f"  诊断仪侧: {transport.stats}")
    reader_stats = tester_reader.stats
    print(
        f"  CAN 读帧: {reader_stats['frames_read']}  "
        f"错误: {reader_stats['errors']}"
    )
    if ecu_node is not None:
        print(f"  ECU 侧  : {ecu_node.stats}")

    if not args.quiet_wire:
        banner("这次演示说明了什么")
        print("  1. 读 VIN 的响应报文共 21 字节（0x62 + DID 0xF190 + 17 字节 VIN），")
        print("     超过经典 CAN 单帧 7 字节的容量，线上被切成 FF(6B) + CF(7B) + CF(7B) + CF(1B)")
        print("     接收方每收到 FF 就回一个 FC(CTS)，告诉对方「继续发，BS/STmin 如下」")
        print("  2. TesterPresent 只有 2 字节，走单帧 SF，一个来回就结束")
        print("  3. UdsClient 完全不知道底下是 CAN 还是进程内直连——")
        print("     它只认 process_request(raw: bytes) -> bytes 这一个方法（UdsTransport 协议）")
        print("  4. 换成实车只要改 --interface/--channel，协议层一行都不用动")

    return 0 if ok_count == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
