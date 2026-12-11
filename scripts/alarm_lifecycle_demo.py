"""v1.1 报警生命周期演示：去抖 → 升级 → 恢复 → 冷却抑制 → 再触发

模拟一段 MaxCellVoltage 的连续观测时间线（29 帧，帧间隔 1s），
逐帧喂给 AlarmManager，打印每个事件与状态迁移，
演示「帧级异常判定」如何被生命周期状态机驯成「一条有始有终的记录」。

对比：同样的 16 帧越限，旧版逐帧告警会落库 16 条几乎相同的记录；
生命周期模式只产生 2 条（每条带触发/恢复/持续时长/峰值严重级）。

纯逻辑演示，零外部依赖，秒级跑完：
    python scripts/alarm_lifecycle_demo.py
"""

import sys
from pathlib import Path

# Windows 控制台默认 GBK/CP936，直接 print ✅ ▶ 💾 等字符会抛 UnicodeEncodeError，
# 统一切到 UTF-8 + replace 兜底
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from anomaly_detection.alarm_manager import (  # noqa: E402
    AlarmManager,
    AlarmPolicy,
)

KEY = "MaxCellVoltage"
THRESHOLD = 4.2        # 与默认规则集 ThresholdRule("MaxCellVoltage", upper=4.2) 一致
CRITICAL_AT = 8.4      # 超出 100% → 规则分 1.0 → CRITICAL

EVENT_ICON = {"triggered": "🔔", "escalated": "⬆️", "cleared": "✅"}

# (t, 电压, 阶段说明)：29 帧时间线（t25-t29 静默期省略）
TIMELINE = [
    (0, 4.10, "正常巡航"), (1, 4.12, "正常巡航"), (2, 4.08, "正常巡航"),
    (3, 4.11, "正常巡航"), (4, 4.09, "正常巡航"),
    (5, 6.00, "轻度越限"), (6, 6.05, "轻度越限"), (7, 5.98, "轻度越限"),
    (8, 6.02, "轻度越限"), (9, 6.00, "轻度越限"),
    (10, 9.00, "严重越限"), (11, 9.10, "严重越限"), (12, 9.05, "严重越限"),
    (13, 4.05, "恢复中"), (14, 4.02, "恢复中"), (15, 4.08, "恢复中"),
    (16, 4.10, "恢复中"),
    (17, 6.00, "冷却期抖动"), (18, 6.10, "冷却期抖动"), (19, 5.95, "冷却期抖动"),
    (20, 6.05, "冷却期抖动"),
    (21, 4.10, "彻底恢复"), (22, 4.08, "彻底恢复"), (23, 4.11, "彻底恢复"),
    (24, 4.09, "彻底恢复"),
    (30, 6.20, "冷却过期后再越限"), (31, 6.15, "冷却过期后再越限"),
    (32, 6.25, "冷却过期后再越限"), (33, 6.18, "冷却过期后再越限"),
]


def score_of(value: float) -> float:
    """镜像 ThresholdRule 的打分：超出量/阈值，封顶 1.0"""
    return min(1.0, abs(value - THRESHOLD) / THRESHOLD)


def severity_of(value: float) -> str:
    return "critical" if value >= CRITICAL_AT else "warning"


def main() -> None:
    mgr = AlarmManager(
        default_policy=AlarmPolicy(confirm_frames=3, clear_frames=2, cooldown_sec=15.0)
    )
    print("=" * 78)
    print("报警生命周期演示：AlarmManager(confirm=3, clear=2, cooldown=15s)")
    print(f"信号: {KEY}（阈值 {THRESHOLD} V，≥{CRITICAL_AT} V 判 critical）")
    print("=" * 78)
    print(f"{'t':>4} {'电压':>7} {'越限':>4} {'阶段':<12} {'状态(帧后)':<12} 事件")
    print("-" * 78)

    violation_frames = 0
    for t, value, phase in TIMELINE:
        violated = value > THRESHOLD
        if violated:
            violation_frames += 1
        ev = mgr.update(
            KEY,
            violated,
            float(t),
            severity=severity_of(value),
            score=score_of(value),
            reason=f"{KEY}={value:.2f}V 超过 {THRESHOLD}V" if violated else "",
            value=value,
        )
        if ev is None:
            print(f"{t:>4} {value:>6.2f}V {'⚡' if violated else '  ':>4} "
                  f"{phase:<12} {mgr.channel_state(KEY):<12} -")
        else:
            icon = EVENT_ICON.get(ev.event, "•")
            extra = ""
            if ev.event == "cleared":
                extra = (f"（持续 {ev.details['duration_sec']:.0f}s，"
                         f"越限 {ev.details['violation_frames']} 帧，"
                         f"峰值分 {ev.details['peak_score']:.2f}）")
            elif ev.event == "escalated":
                extra = f"（{ev.details['from']} → {ev.details['to']}）"
            print(f"{t:>4} {value:>6.2f}V {'⚡' if violated else '  ':>4} "
                  f"{phase:<12} {mgr.channel_state(KEY):<12} "
                  f"{icon} {ev.event} [{ev.severity}] {ev.alarm_id}{extra}")

    stats = mgr.stats
    print("-" * 78)
    print(f"观测 {stats['observations']} 帧 | 越限 {violation_frames} 帧 | "
          f"触发 {stats['triggered']} | 升级 {stats['escalated']} | "
          f"闭环 {stats['cleared']} | 冷却期抑制 {stats['suppressed']}")
    print()
    print("对比：")
    print(f"  旧版逐帧告警  → 落库 {violation_frames} 条几乎相同的记录，"
          "没有恢复时间、没有持续时长")
    print(f"  v1.1 生命周期 → 落库 {stats['triggered']} 条有始有终的记录，"
          "每条带触发/恢复/持续时长/峰值严重级")
    print()
    print("✅ 演示结束：报警不是帧的属性，是事件的属性。")


if __name__ == "__main__":
    main()
