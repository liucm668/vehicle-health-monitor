"""v1.1-② 热失控前兆预警演示：dT/dt + 电压骤降 + 绝缘趋势 + 复合判定

41 帧时间线（1s 间隔）复现内短路发展的完整前兆链：

    绝缘电阻持续下降(TrendRule) → 温升加速(RateOfChangeRule)
    → 单体电压骤降(PlungeRule) → 「温升快 + 压差大」同时满足(CompositeRule)
    → thermal_runaway_precursor 触发即 CRITICAL

演示三个 v1.1-② 新能力：
1. PlungeRule   —— 带方向的骤降检测（RateOfChangeRule 用 abs() 涨跌都报，
                   内短路特征是**只跌**）
2. TrendRule    —— 滑窗最小二乘斜率 + R² 门槛：单点都在范围内、帧间差都很小的
                   缓慢劣化，只有拉出窗口拟合才看得见
3. CompositeRule—— 单看都是 warning 的两个条件在关联窗内同时成立 → critical

纯逻辑演示（RuleEngine + AnomalyScorer 同步调用），零外部依赖、零异步，秒级跑完：
    python scripts/thermal_runaway_demo.py

接入生产链路只需一行（详见 README「热失控前兆预警」）：
    pipeline.enable_thermal_protection()
"""

import sys
from pathlib import Path

# Windows 控制台默认 GBK/CP936，直接 print ✅ ▶ ⚠ 等字符会抛 UnicodeEncodeError，
# 统一切到 UTF-8 + replace 兜底
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from anomaly_detection.anomaly_scorer import AlertLevel, AnomalyScorer  # noqa: E402
from anomaly_detection.rule_engine import RuleEngine  # noqa: E402
from anomaly_detection.thermal_rules import default_thermal_rules  # noqa: E402

SEV_ICON = {"warning": "⚠️ ", "critical": "🔥"}

# 信号评估顺序：MinCellVoltage 先于 MaxCellVoltage，保证复合规则内
# ConsistencyRule 的参考值在同一帧内先被转发更新（与 orchestrator 链路一致）
SIGNAL_ORDER = [
    "BatteryTemp", "MinCellVoltage", "MaxCellVoltage", "InsulationResistance",
]


def build_timeline():
    """41 帧：(t, 阶段, {信号: 值})

    t0-9   正常浮充     25.0°C / 3.88-3.90V / 绝缘 5000 kΩ
    t10-29 绝缘缓慢劣化  IR 以 -1.2 kΩ/s 线性下降（每帧差值极小，阈值规则看不见）
    t30    内短路征兆    温升 +1.5°C/s 启动；MinCellVoltage 一帧跳水 0.33V
    t31-40 热失控发展    温度持续爬升、单体持续下探、压差越拉越大
    """
    frames = []
    temp, min_cell, ir = 25.0, 3.88, 5000.0
    for t in range(41):
        if t < 10:
            phase = "正常浮充"
        elif t < 30:
            phase = "绝缘缓慢劣化"
            ir -= 1.2
        elif t == 30:
            phase = "内短路征兆"
            temp += 1.5
            min_cell = 3.55
            ir -= 1.2
        else:
            phase = "热失控发展"
            temp += 1.5
            min_cell -= 0.05
            ir -= 1.2
        signals = {
            "BatteryTemp": round(temp, 2),
            "MinCellVoltage": round(min_cell, 3),
            "MaxCellVoltage": 3.90,
            "InsulationResistance": round(ir, 1),
        }
        frames.append((t, phase, signals))
    return frames


def main() -> None:
    engine = RuleEngine()
    rules = default_thermal_rules()
    for rule in rules:
        engine.add_rule(rule)
    scorer = AnomalyScorer()

    print("=" * 86)
    print("热失控前兆预警演示：default_thermal_rules() 四条规则 (GB 38031 报警场景)")
    print("=" * 86)
    for rule in rules:
        print(f"  · {rule.name}")
    print("-" * 86)
    print(f"{'t':>3} {'阶段':<8} {'温度°C':>7} {'单体min':>8} {'压差':>6} "
          f"{'绝缘kΩ':>8}  触发")
    print("-" * 86)

    # burst 折叠：同一 rule_name 连续帧触发只播报首帧，结束时汇总持续帧数
    bursts = {}          # rule_name -> {"start", "end", "sev", "signal", "reason", "n"}
    burst_order = []

    for t, phase, signals in build_timeline():
        # 每帧按 rule_name 去重（复合规则会在多个信号的评估上各触发一次），
        # 严重级按规则自身分数判定（与「单看是 warning」的叙事一致）
        fired = {}  # rule_name -> (sev, signal, reason)
        for name in SIGNAL_ORDER:
            results = engine.evaluate(name, signals[name], float(t))
            if not results:
                continue
            fused = scorer.fuse(name, float(t), results)
            if not fused.is_anomalous:
                continue
            for r in results:
                if r.rule_name not in fired:
                    fired[r.rule_name] = (
                        AlertLevel.from_score(r.score).value, name, r.reason
                    )

        # burst 记账：连续帧触发折叠成一条事件流
        for rule_name, (sev, sig, reason) in fired.items():
            if rule_name in bursts and bursts[rule_name]["end"] == t - 1:
                bursts[rule_name]["end"] = t
                bursts[rule_name]["n"] += 1
            else:
                bursts[rule_name] = {
                    "start": t, "end": t, "n": 1,
                    "sev": sev, "signal": sig, "reason": reason,
                }
                burst_order.append(rule_name)

        diff = signals["MaxCellVoltage"] - signals["MinCellVoltage"]
        marks = " ".join(
            f"{SEV_ICON.get(sev, '•')}[{sev}]{rule_name}"
            for rule_name, (sev, _sig, _reason) in fired.items()
            if bursts[rule_name]["start"] == t  # 只播报 burst 首帧
        )
        continuing_critical = any(
            sev == "critical" and bursts[rule_name]["start"] != t
            for rule_name, (sev, _sig, _reason) in fired.items()
        )
        if continuing_critical:
            suffix = "🔥critical 持续中"
            marks = f"{marks}  {suffix}" if marks else suffix
        print(f"{t:>3} {phase:<8} {signals['BatteryTemp']:>7.1f} "
              f"{signals['MinCellVoltage']:>8.3f} {diff:>6.3f} "
              f"{signals['InsulationResistance']:>8.1f}  {marks}")

    print("-" * 86)
    seen = list(dict.fromkeys(burst_order))
    print(f"观测 41 帧，共 {len(seen)} 个告警事件流（burst）：")
    for rule_name in seen:
        b = bursts[rule_name]
        span = f"t{b['start']}" if b["n"] == 1 else f"t{b['start']}~t{b['end']} ×{b['n']}帧"
        print(f"  {SEV_ICON.get(b['sev'], '•')} [{b['sev']:<8}] {rule_name}")
        print(f"      信号={b['signal']}  {span}")
        print(f"      首因: {b['reason']}")
    print()
    print("要点：")
    print("  1. 绝缘劣化期任何单点都在范围内、帧间差 1.2kΩ 也不显眼——")
    print("     TrendRule 拉 20 点窗口做最小二乘才看见「它在持续变坏」")
    print("  2. 温升 1.5°C/s 单看是 warning（可能是快充）；压差 0.35V 单看也是")
    print("     warning（可能是一致性老化）；两者 10s 内同时成立 = 内短路发展画像")
    print("     → CompositeRule 触发即 critical（热失控前兆没有温和档）")
    print("  3. PlungeRule 只在跳水那一刻报一次（骤降是事件不是状态），")
    print("     之后的持续下探由复合规则接力盯住")
    print()
    print("✅ 演示结束：接入生产链路 → pipeline.enable_thermal_protection()")


if __name__ == "__main__":
    main()
