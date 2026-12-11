"""v1.1-④ SOC 荷电状态估计演示：安时积分 + OCV-SOC 查表 + 标量 EKF 融合

一段 101 帧（10s/帧）的驾驶循环，复现真实工况下 SOC 估计的核心难点：

    静置(OCV 锚定) → 城市走走停停(含回馈制动) → 高速恒流 → 快充 → 再静置

关键演示：**电流传感器有 +2A 系统偏差**时，纯安时积分会一路漂移，
而 EKF 用 OCV-SOC 观测周期性把它拉回真值。这正是「为什么不能只靠库仑计数」。

三个 v1.1-④ 能力：
1. 安时积分预测步  —— 电流符号按 discharge_negative 约定，SOH×温度修正有效容量
2. OCV-SOC 观测更新 —— IR 压降修正(端电压→OCV) + 大电流自动降权(方差膨胀)
3. 标量 EKF 融合   —— K=P/(P+r) 加权预测与观测，过程噪声随积分时长增长

纯逻辑演示（SocEstimator 同步调用），零外部依赖、零异步，秒级跑完：
    python scripts/soc_drive_cycle_demo.py

接入生产链路只需一行（详见 README「SOC 荷电状态估计」）：
    pipeline.enable_soc_estimation(rated_capacity_ah=100.0)
"""

import math
import sys
from pathlib import Path

# Windows 控制台默认 GBK/CP936，直接 print ✅ ▶ ⚠ 等字符会抛 UnicodeEncodeError，
# 统一切到 UTF-8 + replace 兜底
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from anomaly_detection.soc_estimator import OcvLookup, SocEstimator  # noqa: E402

RATED_AH = 100.0          # 额定容量
DT = 10.0                 # 帧间隔 s
CURRENT_BIAS = 2.0        # 电流传感器系统偏差 A（测量值 = 真值 + 偏差）
CELL_R_MOHM = 1.0         # 单体直流内阻 mΩ
START_SOC = 80.0          # 真实起始 SOC %


def build_cycle():
    """驾驶循环：返回 [(t, phase, true_current)]，10s 一帧。

    电流符号：负=放电，正=充电（项目 DBC 夹具约定 discharge_negative=True）。
    """
    frames = []
    t = 0  # 帧序号

    def add(phase, n, currents):
        nonlocal t
        for k in range(n):
            i = currents[k % len(currents)]
            frames.append((t * DT, phase, i))  # ts 单位秒 = 帧号 × DT
            t += 1

    add("静置·OCV锚定", 6, [0.0])                       # 起步前静置，OCV 干净
    add("城市·走停", 40, [-40.0, -40.0, -40.0, 15.0])   # 加速放电 + 回馈制动
    add("高速·恒流", 20, [-60.0])                       # 持续放电
    add("快充", 25, [80.0])                             # 大电流充电
    add("静置·再锚定", 10, [0.0])                       # 充满静置，OCV 复核
    return frames


def main():
    frames = build_cycle()
    ocv = OcvLookup()

    # 真值模型：理想库仑积分（无偏差、无噪声），作为 ground truth
    true_soc = START_SOC
    # 纯库仑基线：只积分「带偏差的测量电流」，从不看电压 → 一路漂移
    coulomb = SocEstimator(
        rated_capacity_ah=RATED_AH, initial_soc=START_SOC, max_step_sec=1e9
    )
    # EKF：冷启动，靠 OCV 观测初始化，之后安时积分预测 + 电压观测融合
    ekf = SocEstimator(
        rated_capacity_ah=RATED_AH,
        cell_resistance_mohm=CELL_R_MOHM,
        max_step_sec=1e9,
    )

    print("=" * 92)
    print("v1.1-④ SOC 估计演示：驾驶循环 + 电流传感器 +2A 系统偏差")
    print(f"额定 {RATED_AH:.0f}Ah，起始真值 {START_SOC:.0f}%，帧间隔 {DT:.0f}s，"
          f"内阻 {CELL_R_MOHM}mΩ")
    print("=" * 92)
    print(f"{'t':>4} {'阶段':<14} {'真流A':>6} {'真值%':>7} "
          f"{'纯库仑%':>8} {'EKF%':>7} {'σ':>5} {'库仑err':>7} {'EKFerr':>7}")
    print("-" * 92)

    coulomb_sq, ekf_sq = [], []
    prev_phase = None
    for (ts, phase, true_i) in frames:
        if phase != prev_phase:
            print(f"  ▶ {phase}")
            prev_phase = phase

        measured_i = true_i + CURRENT_BIAS          # 传感器偏差
        # 端电压 = OCV(真值SOC) + I×R（放电 I<0 拉低端电压）+ 确定性微噪声
        v_terminal = ocv.ocv_from_soc(true_soc) + true_i * CELL_R_MOHM * 1e-3
        v_terminal += 0.003 * math.sin(ts * 0.7)    # ±3mV 量测抖动

        # 两个估计器都只拿到「带偏差的测量电流」
        coulomb.observe_current(measured_i, ts)
        ekf.observe_current(measured_i, ts)
        # EKF 额外拿到端电压观测（IR 修正后映射 OCV-SOC）
        ekf.observe_cell_voltage(v_terminal, ts, current_a=measured_i)

        c_err = coulomb.soc - true_soc
        e_err = (ekf.soc or START_SOC) - true_soc
        coulomb_sq.append(c_err ** 2)
        ekf_sq.append(e_err ** 2)

        # 每 5 帧打一行（ts 每帧 +10s，故 ts%50==0 即每 5 帧）
        if int(ts) % 50 == 0:
            print(f"{int(ts // 10):>4} {phase:<14} {true_i:>6.0f} {true_soc:>7.2f} "
                  f"{coulomb.soc:>8.2f} {ekf.soc:>7.2f} {ekf.sigma:>5.2f} "
                  f"{c_err:>+7.2f} {e_err:>+7.2f}")

        # 真值前进一步（理想库仑，无偏差）
        true_soc += true_i * DT / (RATED_AH * 3600.0) * 100.0
        true_soc = max(0.0, min(100.0, true_soc))

    coulomb_rmse = math.sqrt(sum(coulomb_sq) / len(coulomb_sq))
    ekf_rmse = math.sqrt(sum(ekf_sq) / len(ekf_sq))

    print("-" * 92)
    print(f"全程 RMSE：纯库仑 {coulomb_rmse:.2f}%   EKF 融合 {ekf_rmse:.2f}%   "
          f"改善 {coulomb_rmse / max(ekf_rmse, 1e-6):.1f}×")
    print(f"终点误差：纯库仑 {abs(coulomb.soc - true_soc):.2f}%   "
          f"EKF {abs((ekf.soc or 0.0) - true_soc):.2f}%")
    print()
    print("要点：")
    print("  1. 纯库仑积分对 +2A 传感器偏差毫无抵抗——本循环仅 ~17 分钟就漂出")
    print("     0.56%，按数小时行程外推即达数个百分点，且它永远不知道自己错了")
    print("     （对比单元测试里 2 小时恒流场景：纯库仑 RMSE 2.3% vs EKF 0.5%）")
    print("  2. EKF 每次拿到端电压就用 OCV-SOC 查表做观测更新，把漂移拉回；")
    print("     大电流(城市/高速/快充)时观测方差自动膨胀降权(极化电压污染 OCV)，")
    print("     静置小电流时观测干净、增益大、修正强——这正是人工调好的权重调度")
    print("  3. IR 修正(端电压→OCV)让带载时的电压也能反推真实 OCV，")
    print("     否则放电时端电压被拉低会把 SOC 估低")
    print("  4. 有效容量按 SOH×温度因子修正：老化/低温电池同样电流掉得更多，")
    print("     联动 v1.1-③ 的 SOH 估计后容量自动缩水，SOC 不再乐观")
    print()
    print("✅ 演示结束：接入生产链路 → pipeline.enable_soc_estimation()")


if __name__ == "__main__":
    main()
