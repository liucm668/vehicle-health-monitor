#!/usr/bin/env python3
"""v1.1-③ SOH 健康度评估演示：一辆车从出厂到寿终的退化时间线

直接运行（纯估计器，分段评估，数字可手算复核）:
    python scripts/soh_degradation_demo.py

接入生产链路（PipelineOrchestrator + InProcessBroker，看 MQTT 快照发布与告警落库）:
    python scripts/soh_degradation_demo.py --pipeline

Windows 控制台若报 GBK 编码错误，设置 PYTHONIOENCODING=utf-8 后重跑。

四个生命阶段的特征量（400V 级乘用车包，基线 SohBaseline 默认值）:
    出厂        内阻150mΩ   循环50    压差0.01V  温差1°C  绝缘20MΩ
    1年         内阻165mΩ   循环300   压差0.02V  温差2°C  绝缘8MΩ
    3年         内阻210mΩ   循环900   压差0.05V  温差4°C  绝缘2.5MΩ
    5年(近寿终) 内阻300mΩ   循环1800  压差0.09V  温差7°C  绝缘0.6MΩ
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from anomaly_detection.soh_estimator import SohEstimator  # noqa: E402

# (阶段名, 车龄, 内阻Ω, 循环数, 单体压差V, 温差°C, 绝缘kΩ)
STAGES = [
    ("出厂",       "0年", 0.150,   50.0, 0.01, 1.0, 20000.0),
    ("正常使用",   "1年", 0.165,  300.0, 0.02, 2.0,  8000.0),
    ("中年退化",   "3年", 0.210,  900.0, 0.05, 4.0,  2500.0),
    ("接近寿终",   "5年", 0.300, 1800.0, 0.09, 7.0,   600.0),
]

GRADE_ICON = {"healthy": "✅", "attention": "🟡", "degraded": "⚠️", "replace": "🔥"}


def feed_stage(est: SohEstimator, stage, ts_base: float, n_frames: int = 20) -> None:
    """向估计器喂一个阶段的观测帧（每帧 8 信号，时间戳同帧对齐）"""
    _, _, r_ohm, cycles, cell_spread, temp_spread, insulation = stage
    for k in range(n_frames):
        i = -60.0 + k * 10.0  # 电流 -60..130A，跨度 190A 足够拟合
        ts = ts_base + k
        est.observe("PackVoltage", 400.0 - r_ohm * i, ts)
        est.observe("PackCurrent", i, ts)
        est.observe("MaxCellVoltage", 3.85, ts)
        # round 消除 3.85-x 的二进制余数，防止 0.02 压差被算成 0.020000000000000018
        # 而误触「超过健康值」的 reason（真实数据不会恰好踩在边界上）
        est.observe("MinCellVoltage", round(3.85 - cell_spread, 3), ts)
        est.observe("MaxBatteryTemp", 25.0 + temp_spread, ts)
        est.observe("MinBatteryTemp", 25.0, ts)
        est.observe("InsulationResistance", insulation, ts)
        est.observe("BatteryCycleCount", cycles, ts)


def run_estimator_demo() -> None:
    print("=" * 88)
    print("SOH 健康度评估演示：分段评估一辆车的退化时间线")
    print("=" * 88)
    header = (
        f"{'阶段':<8}{'车龄':<6}{'内阻mΩ':>8}{'循环':>7}"
        f"{'SOH':>8}  {'等级':<10}{'内阻':>6}{'循环':>6}{'压差':>6}{'温差':>6}{'绝缘':>6}"
    )
    print(header)
    print("-" * 88)
    last_score = None
    last_est = None
    for idx, stage in enumerate(STAGES):
        name, age, r_ohm, cycles, _, _, _ = stage
        est = SohEstimator(min_interval_sec=0.0)  # 每段独立评估（近似"用近期数据重估"）
        feed_stage(est, stage, ts_base=1000.0 * (idx + 1))
        score = est.evaluate(1000.0 * (idx + 1) + 100)
        last_score, last_est = score, est
        c = score.components
        icon = GRADE_ICON.get(score.grade, "")
        print(
            f"{name:<8}{age:<6}{r_ohm * 1000:>8.0f}{cycles:>7.0f}"
            f"{score.soh:>8.3f}  {icon} {score.grade:<8}"
            f"{c.get('resistance', float('nan')):>6.2f}"
            f"{c.get('cycles', float('nan')):>6.2f}"
            f"{c.get('cell_consistency', float('nan')):>6.2f}"
            f"{c.get('temp_consistency', float('nan')):>6.2f}"
            f"{c.get('insulation', float('nan')):>6.2f}"
        )
        if score.reasons:
            for reason in score.reasons[:3]:
                print(f"{'':>44}↳ {reason}")

    print("-" * 88)
    print("要点：")
    print("  1. 五个子项独立打分再加权（内阻0.35/循环0.30/压差0.20/温差0.05/绝缘0.10），")
    print("     缺失子项自动重归一化——传感器少装一个，评估照样能跑")
    print("  2. 内阻不看单帧 V/I，用 200 点窗口最小二乘拟合 V=b+m·I，R=-m，")
    print("     电流跨度<10A 或样本<8 时拒绝出数（宁缺毋滥）")
    print("  3. 等级门限 0.9/0.8/0.7：degraded→warning 告警，replace→critical 告警")

    alert = last_est.to_alert(last_score)
    if alert is not None:
        severity, details = alert
        print()
        print(f"最后阶段触发告警: [{severity}] soh_degradation")
        print(f"  soh={details['soh']}  grade={details['grade']}")
    print()
    print("✅ 演示结束：接入生产链路 → pipeline.enable_soh_estimation()")


def run_pipeline_demo() -> None:
    from data_pipeline.mqtt_bridge import InProcessBroker, MqttSubscriber
    from data_pipeline.pipeline_orchestrator import PipelineOrchestrator
    from data_pipeline.time_series_store import TimeSeriesStore

    print("=" * 88)
    print("SOH 演示（--pipeline）：接入 PipelineOrchestrator 生产链路")
    print("=" * 88)
    broker = InProcessBroker()
    store = TimeSeriesStore(":memory:")
    pipeline = PipelineOrchestrator(broker=broker, store=store, vehicle_id="demo_soh")
    pipeline.enable_soh_estimation(min_interval_sec=0.0)  # 演示用：不节流
    pipeline.start()

    snapshots: list = []
    sub = MqttSubscriber(
        broker, "vehicle/demo_soh/soh", lambda m: snapshots.append(m.payload)
    )
    sub.start()

    # 喂"接近寿终"阶段的帧（走真实解码后入口 on_decoded_frame）
    stage = STAGES[-1]
    _, _, r_ohm, cycles, cell_spread, temp_spread, insulation = stage
    for k in range(8):
        i = 10.0 + k * 10.0
        ts = 5000.0 + k
        pipeline.on_decoded_frame("BMS_VOLTAGE_01", {
            "PackVoltage": {"value": 400.0 - r_ohm * i, "unit": "V", "raw": 0},
            "PackCurrent": {"value": i, "unit": "A", "raw": 0},
        }, timestamp=ts)
        pipeline.on_decoded_frame("BMS_STATUS_01", {
            "MaxCellVoltage": {"value": 3.85, "unit": "V", "raw": 0},
            "MinCellVoltage": {"value": round(3.85 - cell_spread, 3), "unit": "V", "raw": 0},
            "InsulationResistance": {"value": insulation, "unit": "kohm", "raw": 0},
            "BatteryCycleCount": {"value": cycles, "unit": "", "raw": 0},
        }, timestamp=ts)
        pipeline.on_decoded_frame("BMS_TEMP_01", {
            "MaxBatteryTemp": {"value": 25.0 + temp_spread, "unit": "C", "raw": 0},
            "MinBatteryTemp": {"value": 25.0, "unit": "C", "raw": 0},
        }, timestamp=ts)

    deadline = time.time() + 3.0
    while time.time() < deadline and not snapshots:
        time.sleep(0.02)

    print(f"\n收到 {len(snapshots)} 条 MQTT 快照 (topic: vehicle/demo_soh/soh)")
    if snapshots:
        last = snapshots[-1]
        icon = GRADE_ICON.get(last["grade"], "")
        print(f"最新快照: soh={last['soh']:.3f} {icon} grade={last['grade']}")
        print("  components: " + ", ".join(
            f"{k}={v:.2f}" for k, v in sorted(last["components"].items())
        ))

    alerts = [
        h for h in store.get_alert_history() if h["alert_type"] == "soh_degradation"
    ]
    print(f"\n落库退化告警: {len(alerts)} 条")
    if alerts:
        a = alerts[-1]
        print(f"  [{a['severity']}] soh={a['details']['soh']} grade={a['details']['grade']}")

    print(f"\npipeline.stats['soh'] = {pipeline.stats.get('soh')}")
    pipeline.stop()
    print("\n✅ 演示结束：SOH 快照走 MQTT、退化告警走与异常检测同一条落库路径")


def main() -> int:
    parser = argparse.ArgumentParser(description="SOH 健康度评估演示")
    parser.add_argument(
        "--pipeline", action="store_true",
        help="接入 PipelineOrchestrator 生产链路（InProcessBroker 内存代理）",
    )
    args = parser.parse_args()
    if args.pipeline:
        run_pipeline_demo()
    else:
        run_estimator_demo()
    return 0


if __name__ == "__main__":
    sys.exit(main())
