#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""live_monitor.py - 实时车端电池健康监控控制台看板 (v1.1-⑤)。

把前面四步成果串成一条「看得见」的实时链路：

    CAN 数据源 → DBC 解码 → PipelineOrchestrator → MQTT 总线 → 控制台看板
    (virtual/       (CANDecoder)   (SOC/SOH/热失控/告警)   (4 主题)    (本脚本渲染)
     replay/real)

四种数据源（--source）：
    virtual  VirtualBms 合成工况（默认，零硬件即可演示）
    replay   回放 CAN 日志（--input 指定 .csv）
    real     真实 USB-CAN 适配器（--interface/--channel/--bitrate）

看板分区（纯函数 render_dashboard，可单测）：
    头部 / SOC 面板 / SOH 面板 / 关键信号 / 告警流 / 统计脚注

用法：
    python scripts/live_monitor.py
    python scripts/live_monitor.py --scenario charge --duration 120
    python scripts/live_monitor.py --fault-after 30 --fault-type thermal_runaway
    python scripts/live_monitor.py --source replay --input data/can_logs/x.csv
    python scripts/live_monitor.py --no-color
    python scripts/live_monitor.py --db data/live_monitor.db

Ctrl+C 优雅退出并打印运行汇总。
"""

from __future__ import annotations

import argparse
import signal
import sys
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Windows 控制台默认 GBK，看板含大量 Unicode/emoji，强制 UTF-8 否则崩溃
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from can_capture.virtual_bms import VirtualBms  # noqa: E402
from can_parser.can_decoder import CANDecoder  # noqa: E402
from can_parser.dbc_parser import DBCParser  # noqa: E402
from data_pipeline.mqtt_bridge import MqttSubscriber  # noqa: E402
from data_pipeline.pipeline_orchestrator import PipelineOrchestrator  # noqa: E402
from data_pipeline.time_series_store import TimeSeriesStore  # noqa: E402

DEFAULT_DBC = PROJECT_ROOT / "data" / "dbc_files" / "sample_bms_gbt38661.dbc"

# ANSI 颜色（use_color=False 时全部退化为空串）
RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
RED = "\033[1;31m"
YELLOW = "\033[1;33m"
GREEN = "\033[1;32m"
CYAN = "\033[1;36m"
BLUE = "\033[1;34m"
MAGENTA = "\033[1;35m"


def _c(use_color: bool, code: str, text: str) -> str:
    """条件着色：关色时返回纯文本。"""
    return f"{code}{text}{RESET}" if use_color else text


# --------------------------------------------------------------------------- #
# 监控状态容器（纯数据，render_dashboard 据此渲染，不含 I/O）
# --------------------------------------------------------------------------- #
@dataclass
class MonitorState:
    vehicle_id: str = "unknown"
    source_info: str = ""
    fault_info: str = ""

    signals: dict[str, float] = field(default_factory=dict)

    # SOC / SOH 最新快照（dict 或 None）
    soc: dict[str, Any] | None = None
    soh: dict[str, Any] | None = None

    alerts: deque = field(default_factory=lambda: deque(maxlen=8))

    frames: int = 0
    decoded: int = 0
    alerts_warn: int = 0
    alerts_crit: int = 0
    soc_updates: int = 0
    soh_updates: int = 0

    start_ts: float = field(default_factory=time.time)
    last_update: float = field(default_factory=time.time)
    running: bool = True


# --------------------------------------------------------------------------- #
# 看板渲染（纯函数：state -> str，无 I/O，可单测）
# --------------------------------------------------------------------------- #
def _bar(value: float, width: int = 20, lo: float = 0.0, hi: float = 100.0,
         fill: str = "█", empty: str = "░") -> str:
    ratio = 0.0 if hi <= lo else max(0.0, min(1.0, (value - lo) / (hi - lo)))
    n = int(round(ratio * width))
    return fill * n + empty * (width - n)


def _fmt(value: float | None, spec: str = ".1f", suffix: str = "") -> str:
    if value is None:
        return "—"
    return f"{value:{spec}}{suffix}"


def _visible_len(s: str) -> str:
    return s


def render_dashboard(state: MonitorState, width: int = 100,
                     use_color: bool = True) -> str:
    """把 MonitorState 渲染成多行字符串（纯函数，无副作用）。

    use_color=False 时无任何 ANSI 转义。每行可见长度尽量 <= width
    （CJK/emoji 宽度不精确计，以字符数为准）。
    """
    sig = state.signals
    lines: list[str] = []

    def rule(char: str = "─") -> str:
        return char * width

    # --- 头部 ---
    elapsed = max(0.0, time.time() - state.start_ts)
    head_l = f"🔋 电池健康实时监控  veh={state.vehicle_id}  src={state.source_info}"
    head_r = f"⏱ {elapsed:6.1f}s"
    pad = max(1, width - len(head_l) - len(head_r))
    lines.append(_c(use_color, BOLD + CYAN, head_l + " " * pad + head_r))
    if state.fault_info:
        lines.append(_c(use_color, RED, f"⚠ 故障注入: {state.fault_info}"))
    lines.append(_c(use_color, DIM, rule("═")))

    # --- SOC 面板 ---
    soc = state.soc
    lines.append(_c(use_color, BOLD, "  SOC 荷电状态"))
    if not soc:
        lines.append("    待数据…")
    else:
        soc_pct = soc.get("soc")
        soc_disp = soc.get("soc_display")
        soc_ocv = soc.get("soc_ocv")
        sigma = soc.get("sigma")
        gain = soc.get("kalman_gain")
        bar = _bar(soc_pct or 0.0, width=24)
        bar_c = GREEN if (soc_pct or 0) > 20 else (YELLOW if (soc_pct or 0) > 10 else RED)
        lines.append(
            "    " + _c(use_color, bar_c, bar)
            + f" {_fmt(soc_pct,'.1f','%'):>6}"
        )
        detail = (f"    BMS自报={_fmt(soc_disp,'.1f','%')}  "
                  f"OCV映射={_fmt(soc_ocv,'.1f','%')}  "
                  f"σ={_fmt(sigma,'.2f')}  K={_fmt(gain,'.2f')}")
        lines.append(_c(use_color, DIM, detail))

    # --- SOH 面板 ---
    soh = state.soh
    lines.append(_c(use_color, BOLD, "  SOH 健康度"))
    if not soh:
        lines.append("    待数据…")
    else:
        soh_raw = soh.get("soh")
        soh_pct = (soh_raw * 100.0) if isinstance(soh_raw, (int, float)) else None
        grade = soh.get("grade", "—")
        grade_c = {"healthy": GREEN, "attention": YELLOW,
                   "degraded": YELLOW, "replace": RED}.get(grade, DIM)
        bar = _bar(soh_pct or 0.0, width=24)
        lines.append(
            "    " + _c(use_color, BLUE, bar)
            + f" {_fmt(soh_pct,'.1f','%'):>6}  "
            + _c(use_color, grade_c + BOLD, f"[{grade}]")
        )
        comp = soh.get("components", {}) or {}
        comp_txt = "  ".join(
            f"{k}={_fmt(v*100 if isinstance(v,(int,float)) else None,'.0f','')}"
            for k, v in list(comp.items())[:4]
        )
        lines.append(_c(use_color, DIM, f"    子项: {comp_txt}"))

    lines.append(_c(use_color, DIM, rule("─")))

    # --- 关键信号 ---
    lines.append(_c(use_color, BOLD, "  关键信号"))
    pairs = [
        ("PackVoltage", "总电压", ".1f", "V"),
        ("PackCurrent", "总电流", ".1f", "A"),
        ("BatteryTemp", "电池温度", ".1f", "°C"),
        ("MaxCellVoltage", "最高单体", ".3f", "V"),
        ("MinCellVoltage", "最低单体", ".3f", "V"),
        ("InsulationResistance", "绝缘电阻", ".0f", "kΩ"),
    ]
    col_w = (width - 4) // 2
    for i in range(0, len(pairs), 2):
        left = pairs[i]
        right = pairs[i + 1] if i + 1 < len(pairs) else None
        l_txt = f"  {left[1]:<8}{_fmt(sig.get(left[0]), left[2], left[3]):>12}"
        r_txt = ""
        if right:
            r_txt = f"  {right[1]:<8}{_fmt(sig.get(right[0]), right[2], right[3]):>12}"
        pad = max(1, col_w - len(l_txt))
        lines.append(l_txt + " " * pad + r_txt)

    lines.append(_c(use_color, DIM, rule("─")))

    # --- 告警流 ---
    lines.append(_c(use_color, BOLD, "  告警流（最近 8 条）"))
    if not state.alerts:
        lines.append(_c(use_color, GREEN, "    ✓ 无告警"))
    else:
        for a in reversed(state.alerts):
            sev = a.get("severity", "warning")
            atype = a.get("alert_type", "?")
            msg = _alert_message(a)
            code = RED if sev == "critical" else YELLOW
            icon = "🔥" if sev == "critical" else "⚠️"
            lines.append(_c(use_color, code,
                            f"    {icon} [{sev}] {atype}: {msg}"))

    # --- 统计脚注 ---
    lines.append(_c(use_color, DIM, rule("═")))
    decode_rate = (state.decoded / state.frames * 100) if state.frames else 0.0
    foot = (f"frames={state.frames}  decoded={state.decoded}({decode_rate:.0f}%)  "
            f"soc_upd={state.soc_updates}  soh_upd={state.soh_updates}  "
            f"alerts={state.alerts_warn}warn/{state.alerts_crit}crit")
    lines.append(_c(use_color, DIM, "  " + foot))

    return "\n".join(lines)


def _alert_message(alert: dict) -> str:
    """从 alert payload 拼一句人话消息。"""
    details = alert.get("details", {}) or {}
    reasons = details.get("reasons")
    if isinstance(reasons, list) and reasons:
        return str(reasons[0])
    sig = details.get("signal")
    val = details.get("value")
    if sig is not None and val is not None:
        return f"{sig}={val}"
    if isinstance(reasons, str):
        return reasons
    return alert.get("alert_type", "")


# --------------------------------------------------------------------------- #
# pipeline 接线
# --------------------------------------------------------------------------- #
def build_pipeline(vehicle_id: str, db_path: str,
                   store: TimeSeriesStore | None = None,
                   broker: Any = None) -> dict[str, Any]:
    """构建 orchestrator 并启用全部检测，返回组件字典（未 start）。

    store/broker 可注入（测试用 :memory: / InProcessBroker）。
    """
    if store is None:
        store = TimeSeriesStore(db_path)
    orch = PipelineOrchestrator(broker=broker, store=store,
                                vehicle_id=vehicle_id)
    orch.enable_anomaly_detection()
    orch.enable_alarm_lifecycle()
    orch.enable_thermal_protection()
    orch.enable_soh_estimation(min_interval_sec=30.0)
    orch.enable_soc_estimation()
    return {
        "orchestrator": orch,
        "store": store,
        "soc_estimator": orch._soc_estimator,
        "soh_estimator": orch._soh_estimator,
        "alert_manager": orch._alarm_manager,
    }


def _wire_state(orch: PipelineOrchestrator, state: MonitorState) -> list:
    """外部订阅 4 主题，把 payload 搬进 state。返回 subscriber 列表（保活）。"""
    prefix = f"vehicle/{state.vehicle_id}"
    subs: list[MqttSubscriber] = []

    def on_decoded(msg) -> None:
        payload = msg.payload
        for name, s in (payload.get("signals", {}) or {}).items():
            val = s.get("value") if isinstance(s, dict) else s
            if isinstance(val, (int, float)):
                state.signals[name] = float(val)
        state.last_update = time.time()

    def on_soc(msg) -> None:
        state.soc = msg.payload
        state.soc_updates += 1

    def on_soh(msg) -> None:
        state.soh = msg.payload
        state.soh_updates += 1

    def on_alert(msg) -> None:
        payload = msg.payload
        # cleared/escalated 是生命周期事件，不进滚动告警流（避免刷屏）
        if payload.get("lifecycle") in ("cleared", "escalated"):
            return
        state.alerts.append(payload)
        if payload.get("severity") == "critical":
            state.alerts_crit += 1
        else:
            state.alerts_warn += 1

    for topic, cb in (
        (f"{prefix}/can/decoded", on_decoded),
        (f"{prefix}/soc", on_soc),
        (f"{prefix}/soh", on_soh),
        (f"{prefix}/alert", on_alert),
    ):
        sub = MqttSubscriber(orch.broker, topic, cb)
        sub.start()
        subs.append(sub)
    return subs


def build_source(args: argparse.Namespace) -> Any:
    """按 --source 返回一个 DataSource（有 .stream() 产出 CANFrame）。"""
    dbc = str(Path(args.dbc) if args.dbc else DEFAULT_DBC)
    if args.source == "virtual":
        return VirtualBms(
            dbc_path=dbc,
            scenario=args.scenario,
            realtime=not args.no_realtime,
            cycle_sec=1.0 / args.hz if args.hz else 0.1,
            duration=args.duration,
            seed=args.seed,
            fault_after=args.fault_after,
            fault_type=args.fault_type,
        )
    if args.source == "replay":
        from can_capture.log_replayer import CanLogReader
        return CanLogReader(args.input, realtime=not args.no_realtime,
                            speed=args.speed)
    if args.source == "real":
        from can_capture.can_bus_reader import CANBusReader
        return CANBusReader(interface=args.interface, channel=args.channel,
                            bitrate=args.bitrate, recv_timeout=args.recv_timeout)
    raise ValueError(f"未知数据源: {args.source}")


# --------------------------------------------------------------------------- #
# 主循环
# --------------------------------------------------------------------------- #
def run_monitor(args: argparse.Namespace) -> int:
    state = MonitorState(vehicle_id=args.vehicle_id)
    state.source_info = f"{args.source}/{args.scenario}"
    if args.fault_type:
        state.fault_info = f"{args.fault_type}@{args.fault_after}s"

    dbc = str(Path(args.dbc) if args.dbc else DEFAULT_DBC)
    parser = DBCParser(dbc)
    decoder = CANDecoder(parser)

    components = build_pipeline(args.vehicle_id, args.db)
    orch = components["orchestrator"]
    orch.start()
    subs = _wire_state(orch, state)  # noqa: F841  保活引用

    source = build_source(args)
    use_tty = sys.stdout.isatty() and not args.quiet
    refresh_interval = 1.0 / args.refresh_hz if args.refresh_hz else 0.5
    last_render = 0.0
    log_every = max(1, int((args.refresh_hz or 2.0) * 10))

    def _sigint(signum, frame):  # noqa: ARG001
        state.running = False

    signal.signal(signal.SIGINT, _sigint)

    try:
        source.open()
        for frame in source.stream():
            if not state.running:
                break
            state.frames += 1
            decoded = decoder.decode(frame.frame_id, frame.data, frame.timestamp)
            if decoded is None:
                continue
            state.decoded += 1
            signals = {
                n: {"value": s.physical_value, "unit": s.unit, "raw": s.raw_value}
                for n, s in decoded.signals.items()
            }
            orch.on_decoded_frame(decoded.message_name, signals, frame.timestamp)

            now = time.time()
            if use_tty and (now - last_render) >= refresh_interval:
                sys.stdout.write("\033[2J\033[H")
                sys.stdout.write(render_dashboard(state, args.width,
                                                  not args.no_color))
                sys.stdout.write("\n")
                sys.stdout.flush()
                last_render = now
            elif not use_tty and state.frames % log_every == 0:
                soc_pct = state.soc.get("soc") if state.soc else None
                print(f"[{state.frames:>5}] SOC={_fmt(soc_pct,'.1f','%')} "
                      f"alerts={state.alerts_warn}w/{state.alerts_crit}c",
                      flush=True)
    finally:
        try:
            source.close()
        except Exception:  # noqa: BLE001
            pass
        orch.stop()

    _print_summary(state, args)
    return 0


def _print_summary(state: MonitorState, args: argparse.Namespace) -> None:
    nc = not args.no_color
    print()
    print(_c(nc, BOLD, "═" * args.width))
    print(_c(nc, BOLD, "本次运行汇总"))
    print(f"  车辆ID    : {state.vehicle_id}")
    print(f"  数据源    : {state.source_info}")
    print(f"  运行时长  : {time.time() - state.start_ts:.1f}s")
    print(f"  收帧/解码 : {state.frames} / {state.decoded}")
    print(f"  SOC 更新  : {state.soc_updates} 次")
    print(f"  SOH 更新  : {state.soh_updates} 次")
    print(f"  告警      : {state.alerts_warn} warning / {state.alerts_crit} critical")
    if state.soc:
        print(f"  最终 SOC  : {_fmt(state.soc.get('soc'),'.1f','%')}")
    if state.soh:
        soh_pct = state.soh.get("soh")
        soh_pct = soh_pct * 100 if isinstance(soh_pct, (int, float)) else None
        print(f"  最终 SOH  : {_fmt(soh_pct,'.1f','%')} "
              f"[{state.soh.get('grade','—')}]")
    print(_c(nc, BOLD, "═" * args.width))


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="实时车端电池健康监控控制台看板 (v1.1-⑤)",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    src = p.add_argument_group("数据源")
    src.add_argument("--source", choices=["virtual", "replay", "real"],
                     default="virtual")
    src.add_argument("--dbc", default=None)
    src.add_argument("--scenario", default="drive",
                     choices=["drive", "charge", "idle", "mixed"])
    src.add_argument("--duration", type=float, default=None)
    src.add_argument("--hz", type=float, default=10.0)
    src.add_argument("--seed", type=int, default=None)
    src.add_argument("--speed", type=float, default=1.0)
    src.add_argument("--input", default=None)
    src.add_argument("--interface", default="slcan")
    src.add_argument("--channel", default="COM3")
    src.add_argument("--bitrate", type=int, default=500000)
    src.add_argument("--recv-timeout", type=float, default=0.1)
    rt = src.add_mutually_exclusive_group()
    rt.add_argument("--realtime", dest="no_realtime", action="store_false")
    rt.add_argument("--no-realtime", dest="no_realtime", action="store_true")
    src.set_defaults(no_realtime=False)

    inj = p.add_argument_group("故障注入（仅 virtual）")
    inj.add_argument("--fault-after", type=float, default=None)
    inj.add_argument("--fault-type", default=None,
                     choices=["thermal_runaway", "cell_overvolt",
                              "degradation", "sensor_fault"])

    ui = p.add_argument_group("看板")
    ui.add_argument("--vehicle-id", default="veh001")
    ui.add_argument("--db", default="data/live_monitor.db")
    ui.add_argument("--refresh-hz", type=float, default=2.0)
    ui.add_argument("--width", type=int, default=100)
    ui.add_argument("--no-color", action="store_true")
    ui.add_argument("--quiet", action="store_true")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    return run_monitor(args)


if __name__ == "__main__":
    raise SystemExit(main())
