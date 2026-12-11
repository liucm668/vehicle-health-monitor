"""车辆健康监控看板 (Streamlit)

启动方式: streamlit run dashboard/app.py

功能:
- 实时信号波形图 (支持多信号叠加)
- 统计面板 (min/max/avg/采样数)
- 🆕 P4 异常检测分析面板 (告警统计/规则命中分布/异常分数趋势)
- 告警时间线
- 数据导出 (CSV/Parquet)
- 信号选择器 (动态加载可用信号列表)
"""

import sys
import time
from pathlib import Path

# Add project root to path
project_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(project_root / "src"))

try:
    import streamlit as st
except ImportError:
    print("请安装 streamlit: pip install streamlit")
    print("然后运行: streamlit run dashboard/app.py")
    sys.exit(1)

from data_pipeline.query_api import DataQueryAPI

# ─── Page Config ──────────────────────────────────────────────
st.set_page_config(
    page_title="🚗 车辆健康监控平台",
    page_icon="🚗",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ─── Custom CSS ───────────────────────────────────────────────
st.markdown("""
<style>
    .metric-card {
        background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
        padding: 1.2rem;
        border-radius: 10px;
        color: white;
        text-align: center;
    }
    .alert-critical { border-left: 4px solid #ff4b4b; padding-left: 10px; }
    .alert-warning  { border-left: 4px solid #ffa500; padding-left: 10px; }
    .alert-info     { border-left: 4px solid #00cc00; padding-left: 10px; }
</style>
""", unsafe_allow_html=True)


# ─── Sidebar ──────────────────────────────────────────────────
st.sidebar.title("🔧 控制面板")

db_path = st.sidebar.text_input(
    "数据库路径",
    value="data/timeseries.db",
    help="SQLite数据库文件路径",
)

auto_refresh = st.sidebar.checkbox("自动刷新", value=False, help="每5秒自动刷新数据")
if auto_refresh:
    # Note: st.experimental_rerun is deprecated; use st.rerun in newer versions
    time.sleep(5)
    st.rerun()


# ─── Main Content ─────────────────────────────────────────────
st.title("🚗 车辆健康监控平台")
st.caption(
    "CAN总线数据采集 · 时序存储 · AI异常检测 · 报警生命周期 · 实时可视化 "
    "| Vehicle Health Monitor v1.1"
)

# Initialize query API
try:
    api = DataQueryAPI(db_path)
    api.open()
except Exception as e:
    st.error(f"❌ 无法连接数据库: {e}")
    st.info(
        "请先运行数据采集脚本生成数据: "
        "`python scripts/can_capture.py --source virtual --decode --duration 30`"
    )
    st.stop()

# ─── Available Signals ────────────────────────────────────────
available_signals = api.list_available_signals()

if not available_signals:
    st.warning("⚠️ 数据库中暂无数据。请先运行采集脚本。")
    api.close()
    st.stop()

signal_options = [f"{s['message_name']}.{s['signal_name']}" for s in available_signals]
signal_unit_map = {
    f"{s['message_name']}.{s['signal_name']}": s.get("unit", "")
    for s in available_signals
}

# ─── Signal Selector ──────────────────────────────────────────
selected_signals = st.sidebar.multiselect(
    "选择要显示的信号",
    options=signal_options,
    default=signal_options[:3] if len(signal_options) >= 3 else signal_options,
    help="选择一个或多个信号进行可视化",
)

# ─── Metrics Row ──────────────────────────────────────────────
st.subheader("📊 信号统计概览")

if selected_signals:
    cols = st.columns(min(len(selected_signals), 4))
    for i, sig_full_name in enumerate(selected_signals[:4]):
        msg_name, sig_name = sig_full_name.split(".", 1)
        summary = api.get_signal_summary(sig_name)
        unit = signal_unit_map.get(sig_full_name, "")

        with cols[i]:
            st.metric(
                label=f"{sig_name} ({unit})" if unit else sig_name,
                value=f"{summary.get('avg', 'N/A')}",
                delta=f"范围: {summary.get('min', '?')} ~ {summary.get('max', '?')}",
            )
            st.caption(
                f"采样数: {summary.get('sample_count', 0)} | "
                f"时长: {summary.get('duration_sec', 0)}s"
            )

# ─── Waveform Chart ───────────────────────────────────────────
st.subheader("📈 信号波形")

if selected_signals:
    try:
        import pandas as pd

        all_data = []
        for sig_full_name in selected_signals:
            msg_name, sig_name = sig_full_name.split(".", 1)
            rows = api.query_signals(signal_names=[sig_name], limit=5000)
            for r in rows:
                all_data.append({
                    "timestamp": r["timestamp"],
                    "signal": sig_full_name,
                    "value": r["value"],
                })

        if all_data:
            df = pd.DataFrame(all_data)
            # Pivot for multi-line chart
            pivot_df = df.pivot_table(
                index="timestamp", columns="signal", values="value", aggfunc="first"
            )
            pivot_df = pivot_df.sort_index()

            st.line_chart(pivot_df, use_container_width=True)
        else:
            st.info("所选信号暂无数据")
    except ImportError:
        st.warning("需要安装 pandas 以显示波形图: `pip install pandas`")

# ─── P4: Anomaly Detection Analytics Panel ────────────────────
st.subheader("🧠 AI异常检测分析")

all_alerts = api.query_alerts(limit=10000)

if all_alerts:
    # --- Metrics Row ---
    total_alerts = len(all_alerts)
    critical_alerts = [a for a in all_alerts if a.get("severity") == "critical"]
    warning_alerts = [a for a in all_alerts if a.get("severity") == "warning"]

    cols = st.columns(4)
    with cols[0]:
        st.metric("总告警数", total_alerts)
    with cols[1]:
        st.metric("🔴 CRITICAL", len(critical_alerts), delta_color="inverse")
    with cols[2]:
        st.metric("🟡 WARNING", len(warning_alerts))
    with cols[3]:
        # Unique signals with anomalies
        anomaly_signals = set()
        for a in all_alerts:
            details = a.get("details", {})
            if isinstance(details, dict):
                sig = details.get("signal", "")
                if sig:
                    anomaly_signals.add(sig)
        st.metric("异常信号种类", len(anomaly_signals))

    # --- Rule Hit Distribution (from alert_type) ---
    st.markdown("**规则命中分布**")
    try:
        from collections import Counter

        import pandas as pd

        alert_types = [a.get("alert_type", "unknown") for a in all_alerts]
        type_counts = Counter(alert_types)

        if type_counts:
            dist_df = pd.DataFrame({
                "告警类型": list(type_counts.keys()),
                "次数": list(type_counts.values()),
            }).sort_values("次数", ascending=False)
            st.bar_chart(dist_df.set_index("告警类型"), use_container_width=True)
    except ImportError:
        st.info("安装 pandas 以显示图表")

    # --- Anomaly Score Trend ---
    st.markdown("**异常分数趋势**")
    try:
        import pandas as pd

        score_data = []
        for a in all_alerts:
            details = a.get("details", {})
            if isinstance(details, dict) and "score" in details:
                score_data.append({
                    "timestamp": a["timestamp"],
                    "score": details["score"],
                    "severity": a.get("severity", "unknown"),
                })

        if score_data:
            score_df = pd.DataFrame(score_data).sort_values("timestamp")
            score_df["time_label"] = score_df["timestamp"].apply(
                lambda t: time.strftime("%H:%M:%S", time.localtime(t))
            )
            pivot_score = score_df.pivot_table(
                index="time_label", columns="severity", values="score", aggfunc="mean"
            )
            st.line_chart(pivot_score, use_container_width=True)
        else:
            st.info("告警数据中无异常分数信息")
    except ImportError:
        st.info("安装 pandas 以显示趋势图")

    # --- Top Anomalous Signals ---
    st.markdown("**高频异常信号 TOP5**")
    try:
        import pandas as pd

        signal_counts = Counter()
        for a in all_alerts:
            details = a.get("details", {})
            if isinstance(details, dict):
                sig = details.get("signal", a.get("alert_type", "?"))
                signal_counts[sig] += 1

        if signal_counts:
            top5 = signal_counts.most_common(5)
            top_df = pd.DataFrame({"信号": [t[0] for t in top5], "告警次数": [t[1] for t in top5]})
            st.table(top_df)
    except ImportError:
        pass

else:
    st.success("✅ 暂无异常告警 — 所有检测通过")

# ─── v1.1: Active Alarms (报警生命周期) ───────────────────────
st.subheader("🔥 活跃报警（未恢复）")

# query_alerts 已返回 status/alarm_id/clear_time（v1.1 schema），直接本地过滤，
# 不再多查一次库
active_alerts = [a for a in all_alerts if a.get("status") == "active"]
if active_alerts:
    now_ts = time.time()
    st.error(f"{len(active_alerts)} 条报警进行中 — 已通过去抖确认触发且尚未恢复")
    for alert in active_alerts:
        severity = alert.get("severity", "warning")
        css_class = (
            f"alert-{severity}" if severity in ("critical", "warning", "info") else "alert-info"
        )
        icon = {"critical": "🔴", "warning": "🟡", "info": "🔵"}.get(severity, "⚪")
        elapsed = max(0.0, now_ts - alert["timestamp"])
        details = alert.get("details")
        details = details if isinstance(details, dict) else {}
        reasons = details.get("reasons") or []
        extra = f"score={details['score']}" if details.get("score") is not None else ""
        if reasons:
            extra += f" | {'; '.join(str(r) for r in reasons[:2])}"
        st.markdown(
            f'<div class="{css_class}">{icon} <b>{alert["alert_type"]}</b> ({severity}) '
            f"· 已持续 {elapsed:.0f}s · {extra}</div>",
            unsafe_allow_html=True,
        )
else:
    st.success("✅ 无活跃报警 — 所有触发的报警均已恢复，或尚未触发")

# ─── Alerts Detail Panel ──────────────────────────────────────
st.subheader("🚨 告警详情 (最近20条)")

recent_alerts = all_alerts[:20] if all_alerts else []

if recent_alerts:
    for alert in recent_alerts:
        severity = alert.get("severity", "info")
        css_class = (
            f"alert-{severity}" if severity in ("critical", "warning", "info") else "alert-info"
        )
        ts_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(alert["timestamp"]))

        icon = {"critical": "🔴", "warning": "🟡", "info": "🟢"}.get(severity, "⚪")
        details = alert.get("details", {})
        # Format details nicely
        if isinstance(details, dict):
            reasons = details.get("reasons", [])
            score = details.get("score", "")
            detail_str = f"score={score}" if score else ""
            if reasons:
                detail_str += f" | {'; '.join(reasons[:2])}"
        else:
            detail_str = str(details)

        # v1.1: 生命周期状态徽标（instant = 旧版逐帧告警，无徽标）
        status = alert.get("status", "instant")
        if status == "active":
            badge = " 🔥活跃"
        elif status == "cleared":
            clear_time = alert.get("clear_time")
            dur = f"{clear_time - alert['timestamp']:.0f}s" if clear_time else "?"
            badge = f" ✅已恢复(持续{dur})"
        else:
            badge = ""

        st.markdown(
            f'<div class="{css_class}">{icon} <b>[{ts_str}]</b> '
            f'{alert["alert_type"]} ({severity}){badge}: {detail_str}</div>',
            unsafe_allow_html=True,
        )
else:
    st.success("✅ 暂无告警记录")

# ─── Data Export ──────────────────────────────────────────────
st.subheader("💾 数据导出")

col1, col2 = st.columns(2)

with col1:
    if st.button("导出信号数据 (CSV)"):
        try:
            import pandas as pd
            rows = api.query_signals(limit=50000)
            df = pd.DataFrame(rows)
            csv = df.to_csv(index=False).encode("utf-8-sig")
            st.download_button("📥 下载 CSV", csv, "signals_export.csv", "text/csv")
        except ImportError:
            st.warning("需要安装 pandas")

with col2:
    if st.button("导出告警数据 (CSV)"):
        try:
            import pandas as pd
            alert_rows = api.query_alerts(limit=10000)
            df = pd.DataFrame(alert_rows)
            csv = df.to_csv(index=False).encode("utf-8-sig")
            st.download_button("📥 下载告警 CSV", csv, "alerts_export.csv", "text/csv")
        except ImportError:
            st.warning("需要安装 pandas")

# ─── Footer ───────────────────────────────────────────────────
st.divider()
st.caption(
    "🛠️ Vehicle Health Monitor v1.1 | "
    f"数据库: {db_path} | "
    f"可用信号: {len(signal_options)} | "
    "CAN解析 + 数据管道 + AI异常检测 + 报警生命周期 | Powered by SQLite + Streamlit"
)

api.close()
