#!/usr/bin/env python3
"""P3 异常检测端到端演示

将 P1虚拟ECU → P2数据管道 → P3异常检测 串联为完整流程。

演示内容:
1. 正常工况数据采集 + 规则检测
2. 故障注入后异常检出
3. 规则引擎 vs ML模型对比（如sklearn可用）
4. 融合评分 + 告警分级输出

用法:
    python scripts/anomaly_detection_demo.py
    python scripts/anomaly_detection_demo.py --duration 10 --fault-after 5
"""

import argparse
import sys
import time
from pathlib import Path

project_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(project_root / "src"))

from anomaly_detection.anomaly_scorer import AlertLevel, AnomalyScorer
from anomaly_detection.feature_engine import SlidingWindowFeatureEngine
from anomaly_detection.rule_engine import RateOfChangeRule, RuleEngine, ThresholdRule
from can_capture.virtual_ecu import VirtualECU
from can_parser.can_decoder import CANDecoder
from can_parser.dbc_parser import DBCParser

# Windows 控制台默认 GBK/CP936，直接 print ✅ ▶ 💾 等字符会抛 UnicodeEncodeError，
# 所以入口处统一把标准输出切到 UTF-8。
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def build_bms_rule_engine() -> RuleEngine:
    """构建BMS专用规则引擎

    规则来源: GB/T 38661-2020 电动汽车用电池管理系统技术条件
    """
    engine = RuleEngine()

    # 电芯电压阈值 (GB/T 38661: 单体过压≥4.2V为三级报警)
    engine.add_rule(ThresholdRule("MaxCellVoltage", upper=4.2))
    engine.add_rule(ThresholdRule("MinCellVoltage", lower=2.5))

    # Pack电压合理范围 (96串 × 2.5~4.2V, 放宽上限适配仿真数据)
    engine.add_rule(ThresholdRule("PackVoltage", lower=240.0, upper=440.0))

    # SOC合理范围
    engine.add_rule(ThresholdRule("SOC_Display", lower=0.0, upper=100.0))

    # 温度阈值 (GB/T 38661: ≥55°C为二级报警)
    engine.add_rule(ThresholdRule("BatteryTemp", upper=55.0))

    # SOC变化率 (正常充电/放电不应超过5%/s)
    engine.add_rule(RateOfChangeRule("SOC_Display", max_rate=5.0))

    # 电压变化率 (防止短路/断路, 仿真数据波动较大适当放宽)
    engine.add_rule(RateOfChangeRule("PackVoltage", max_rate=200.0))

    return engine


def main():
    parser = argparse.ArgumentParser(description="车辆异常检测演示")
    parser.add_argument("--duration", type=float, default=8.0, help="采集时长(秒)")
    parser.add_argument("--fault-after", type=float, default=4.0, help="故障注入延迟(秒)")
    parser.add_argument(
        "--scenario", default="mixed", choices=["idle", "accel", "decel", "charge", "mixed"]
    )
    args = parser.parse_args()

    print("=" * 70)
    print("  Vehicle Health Monitor - P3 AI Anomaly Detection Demo")
    print("=" * 70)

    # 1. Initialize components
    dbc_path = project_root / "data" / "dbc_files" / "sample_powertrain.dbc"
    dbc = DBCParser(str(dbc_path))
    decoder = CANDecoder(dbc)
    ecu = VirtualECU(scenario=args.scenario)
    ecu.open()

    rule_engine = build_bms_rule_engine()
    feature_engine = SlidingWindowFeatureEngine(window_size=30, step_size=10)
    scorer = AnomalyScorer(rule_weight=0.6, ml_weight=0.4)

    print(f"[OK] Rule engine: {rule_engine.rule_count} rules loaded")
    print(
        f"[OK] Feature engine: window={feature_engine.window_size}, "
        f"step={feature_engine.step_size}"
    )
    print(f"[OK] Virtual ECU: scenario={args.scenario}")
    print(f"[OK] Fault injection at t={args.fault_after}s")
    print()

    # 2. Try to load ML detector
    ml_available = False
    try:
        from anomaly_detection.ml_detector import IsolationForestDetector
        ml_detector = IsolationForestDetector(contamination=0.05)
        print("[INFO] scikit-learn available, ML detector enabled")
        ml_available = True
    except ImportError:
        print("[INFO] scikit-learn not installed, using rule-only mode")
        print("       Install with: pip install scikit-learn")

    # 3. Data collection + anomaly detection loop
    print(f"\n{'─' * 70}")
    print(f"  Collecting data for {args.duration}s...")
    print(f"{'─' * 70}\n")

    start_time = time.time()
    frame_count = 0
    anomaly_count = 0
    warning_count = 0
    critical_count = 0
    fault_injected = False
    all_features = []  # For ML training if available

    try:
        for frame in ecu.stream():
            elapsed = time.time() - start_time
            if elapsed >= args.duration:
                break

            # Fault injection
            if not fault_injected and elapsed >= args.fault_after:
                ecu._inject_fault()
                fault_injected = True
                print(f"  >>> FAULT INJECTED at t={elapsed:.1f}s: cell_overvolt <<<\n")

            # Decode CAN frame
            decoded = decoder.decode(frame.frame_id, frame.data, timestamp=frame.timestamp)
            if not decoded:
                continue

            frame_count += 1

            # Process each signal through anomaly detection
            for sig_name, sig_obj in decoded.signals.items():
                value = sig_obj.physical_value
                ts = decoded.timestamp

                # Rule-based detection
                rule_results = rule_engine.evaluate(sig_name, value, ts)

                # Feature engineering
                fv = feature_engine.update(sig_name, value, ts)
                ml_score = None

                if fv is not None and ml_available and ml_detector.is_fitted:
                    pred = ml_detector.predict(fv.to_list(IsolationForestDetector.FEATURE_NAMES))
                    ml_score = pred["anomaly_score"]

                if fv is not None:
                    all_features.append(fv.to_list(SlidingWindowFeatureEngine.FEATURE_NAMES))

                # Fuse scores
                fused = scorer.fuse(sig_name, ts, rule_results, ml_score)

                if fused.is_anomalous:
                    anomaly_count += 1
                    if fused.alert_level == AlertLevel.CRITICAL:
                        critical_count += 1
                        print(f"  [CRITICAL] t={elapsed:.1f}s {fused.summary()}")
                    elif fused.alert_level == AlertLevel.WARNING:
                        warning_count += 1
                        if warning_count <= 10:  # Limit warning output
                            print(f"  [WARNING]  t={elapsed:.1f}s {fused.summary()}")

    except KeyboardInterrupt:
        print("\n  User interrupted")

    # 4. Train ML model on collected data (if available)
    if ml_available and len(all_features) > 50:
        print(f"\n[ML] Training Isolation Forest on {len(all_features)} feature vectors...")
        ml_detector.fit(all_features)
        print(f"[ML] Model fitted (contamination={ml_detector.contamination})")

    # 5. Summary
    ecu.close()

    print(f"\n{'=' * 70}")
    print("  ANOMALY DETECTION SUMMARY")
    print(f"{'=' * 70}")
    print(f"  Frames processed:  {frame_count}")
    print(f"  Total anomalies:   {anomaly_count}")
    print(f"    CRITICAL:        {critical_count}")
    print(f"    WARNING:         {warning_count}")
    print(f"  Rules active:      {rule_engine.rule_count}")
    print(f"  ML available:      {'Yes' if ml_available else 'No'}")
    print(f"  Fault injected:    {'Yes' if fault_injected else 'No'}")
    print(f"{'=' * 70}")

    if anomaly_count == 0 and fault_injected:
        print("\n  Note: Fault was injected but may not have triggered alerts")
        print("  within the short demo window. Try --duration 15 for more data.")
    elif critical_count > 0:
        print(f"\n  Successfully detected {critical_count} CRITICAL anomalies!")
        print("  This demonstrates the rule engine catching cell overvoltage.")


if __name__ == "__main__":
    main()
