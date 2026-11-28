"""车辆健康监控看板 (Streamlit)

启动方式: streamlit run dashboard/app.py

功能:
- 实时信号波形图 (支持多信号叠加)
- 统计面板 (min/max/avg/采样数)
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
    import streamlit.components.v1 as components
    # Note: st.experimental_rerun is deprecated; use st.rerun in newer versions
    time.sleep(5)
    st.rerun()


# ─── Main Content ─────────────────────────────────────────────
st.title("🚗 车辆健康监控平台")
st.caption("CAN总线数据采集 · 时序存储 · 实时可视化 | Vehicle Health Monitor v0.2")

# Initialize query API
try:
    api = DataQueryAPI(db_path)
    api.open()
except Exception as e:
    st.error(f"❌ 无法连接数据库: {e}")
    st.info("请先运行数据采集脚本生成数据: `python scripts/can_capture.py --source virtual --decode --duration 30`")
    st.stop()

# ─── Available Signals ────────────────────────────────────────
available_signals = api.list_available_signals()

if not available_signals:
    st.warning("⚠️ 数据库中暂无数据。请先运行采集脚本。")
    api.close()
    st.stop()

signal_options = [f"{s['message_name']}.{s['signal_name']}" for s in available_signals]
signal_unit_map = {f"{s['message_name']}.{s['signal_name']}": s.get("unit", "") for s in available_signals}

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
            st.caption(f"采样数: {summary.get('sample_count', 0)} | 时长: {summary.get('duration_sec', 0)}s")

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
            pivot_df = df.pivot_table(index="timestamp", columns="signal", values="value", aggfunc="first")
            pivot_df = pivot_df.sort_index()

            st.line_chart(pivot_df, use_container_width=True)
        else:
            st.info("所选信号暂无数据")
    except ImportError:
        st.warning("需要安装 pandas 以显示波形图: `pip install pandas`")

# ─── Alerts Panel ─────────────────────────────────────────────
st.subheader("🚨 告警记录")

alerts = api.query_alerts(limit=20)

if alerts:
    for alert in alerts:
        severity = alert.get("severity", "info")
        css_class = f"alert-{severity}" if severity in ("critical", "warning", "info") else "alert-info"
        ts_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(alert["timestamp"]))

        icon = {"critical": "🔴", "warning": "🟡", "info": "🟢"}.get(severity, "⚪")
        st.markdown(
            f'<div class="{css_class}">{icon} <b>[{ts_str}]</b> '
            f'{alert["alert_type"]} ({severity}): {alert.get("details", {})}</div>',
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
    "🛠️ Vehicle Health Monitor P2 | "
    f"数据库: {db_path} | "
    f"可用信号: {len(signal_options)} | "
    "Powered by SQLite + Streamlit"
)

api.close()
