#!/usr/bin/env python3
"""P2+P4 数据管道端到端演示 (含AI异常检测)

将P1虚拟ECU采集 → P3异常检测 → P2 MQTT发布 → 时序存储 → 查询验证 串联为完整流程。

用法:
    python scripts/data_pipeline_demo.py                  # 默认运行15秒 (含异常检测)
    python scripts/data_pipeline_demo.py --duration 30    # 运行30秒
    python scripts/data_pipeline_demo.py --fault          # 额外注入过压故障
    python scripts/data_pipeline_demo.py --no-anomaly     # 禁用异常检测

运行后可启动看板查看数据:
    streamlit run dashboard/app.py
"""

import argparse
import sys
import time
from pathlib import Path

# Add src to path
project_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(project_root / "src"))

from can_capture.virtual_ecu import VirtualECU
from can_parser.can_decoder import CANDecoder
from can_parser.dbc_parser import DBCParser
from data_pipeline.pipeline_orchestrator import PipelineOrchestrator
from data_pipeline.query_api import DataQueryAPI

# Windows 控制台默认 GBK/CP936，直接 print ✅ ▶ 💾 等字符会抛 UnicodeEncodeError，
# 所以入口处统一把标准输出切到 UTF-8。
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def main():
    parser = argparse.ArgumentParser(description="车辆健康监控 - 数据管道演示")
    parser.add_argument("--duration", type=float, default=15.0, help="采集时长(秒)")
    parser.add_argument(
        "--scenario", default="mixed", choices=["idle", "accel", "decel", "charge", "mixed"]
    )
    parser.add_argument("--fault", action="store_true", help="在采集中途注入过压故障")
    parser.add_argument("--fault-after", type=float, default=5.0, help="故障注入延迟(秒)")
    parser.add_argument("--db-path", default="data/timeseries.db", help="数据库路径")
    parser.add_argument("--sample-interval", type=float, default=0.1, help="采样间隔(秒)")
    parser.add_argument("--no-anomaly", action="store_true", help="禁用AI异常检测")
    args = parser.parse_args()

    print("=" * 60)
    print("🚗 车辆健康监控平台 - P4 数据管道 + AI异常检测演示")
    print("=" * 60)

    # 1. 初始化DBC解析器和解码器
    dbc_path = project_root / "data" / "dbc_files" / "sample_powertrain.dbc"
    dbc = DBCParser(str(dbc_path))
    decoder = CANDecoder(dbc)
    print(
        f"✅ DBC加载完成: {len(dbc.messages)} 条消息, "
        f"{sum(len(m.signals) for m in dbc.messages.values())} 个信号"
    )

    # 2. 初始化虚拟ECU
    ecu = VirtualECU(scenario=args.scenario)
    ecu.open()
    print(f"✅ 虚拟ECU启动: 场景={args.scenario}")

    # 3. 初始化数据管道 + P4异常检测
    pipeline = PipelineOrchestrator(vehicle_id="demo_veh001")
    pipeline.store.db_path = Path(args.db_path)

    if not args.no_anomaly:
        pipeline.enable_anomaly_detection()
        print("✅ AI异常检测已启用 (7条BMS规则 + 滑动窗口特征工程)")
    else:
        print("ℹ️  AI异常检测已禁用")

    pipeline.start()
    print(f"✅ 数据管道启动: DB={args.db_path}")

    # 4. 采集循环 (使用 stream() 生成器)
    print(f"\n📡 开始采集 ({args.duration}s)...")
    start_time = time.time()
    frame_count = 0
    fault_injected = False

    try:
        for frame in ecu.stream():
            elapsed = time.time() - start_time
            if elapsed >= args.duration:
                break

            # 故障注入
            if args.fault and not fault_injected and elapsed >= args.fault_after:
                ecu._inject_fault()
                pipeline.on_alert(
                    alert_type="cell_overvolt",
                    details={"message": "电芯过压告警触发", "elapsed_sec": round(elapsed, 1)},
                    severity="critical",
                )
                print(f"  ⚠️  [{elapsed:.1f}s] 故障注入: cell_overvolt")
                fault_injected = True

            # 解码
            decoded = decoder.decode(frame.frame_id, frame.data, timestamp=frame.timestamp)
            if decoded:
                signals = {}
                for sig_name, sig_obj in decoded.signals.items():
                    signals[sig_name] = {
                        "value": sig_obj.physical_value,
                        "unit": sig_obj.unit,
                        "raw": sig_obj.raw_value,
                    }

                # 通过管道发布
                pipeline.on_decoded_frame(
                    decoded.message_name, signals, timestamp=decoded.timestamp
                )
                frame_count += 1

    except KeyboardInterrupt:
        print("\n⏹️  用户中断")

    # 5. 停止并flush
    time.sleep(0.5)  # Wait for async processing
    pipeline.store.flush()
    pipeline.stop()
    ecu.close()

    # 6. 打印统计
    stats = pipeline.stats
    print(f"\n{'=' * 60}")
    print("📊 采集统计:")
    print(f"   总帧数: {frame_count}")
    print(f"   信号记录: {stats['store']['total_signals']}")
    print(f"   告警记录: {stats['store']['total_alerts']}")
    print(f"   MQTT发布: {stats['publisher_messages']}")
    print(f"   MQTT接收: {stats['subscriber_messages']}")
    print(f"   Flush次数: {stats['store']['flush_count']}")
    if "anomaly_detection" in stats:
        ad = stats["anomaly_detection"]
        print(
            f"   🧠 异常检测: 评估={ad['evaluated']}, "
            f"WARNING={ad.get('warnings', 0)}, CRITICAL={ad.get('criticals', 0)}"
        )
    print(f"   数据库: {args.db_path}")

    # 7. 查询验证
    print("\n🔍 数据验证:")
    api = DataQueryAPI(args.db_path)
    api.open()

    available = api.list_available_signals()
    print(f"   可用信号: {len(available)} 个")
    for s in available[:5]:
        summary = api.get_signal_summary(s["signal_name"])
        print(f"     - {s['message_name']}.{s['signal_name']}: "
              f"min={summary.get('min', '?')}, max={summary.get('max', '?')}, "
              f"avg={summary.get('avg', '?')}, samples={summary.get('sample_count', 0)}")

    alerts = api.query_alerts()
    if alerts:
        print(f"   告警: {len(alerts)} 条")
        for a in alerts:
            print(f"     - [{a['severity']}] {a['alert_type']}: {a.get('details', {})}")

    api.close()

    print("\n💡 下一步: 运行 `streamlit run dashboard/app.py` 查看可视化看板")
    print(f"{'=' * 60}")


if __name__ == "__main__":
    main()
