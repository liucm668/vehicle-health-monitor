"""v1.1 报警生命周期测试

覆盖四层：
- AlarmPolicy 参数校验 / SEVERITY_ORDER
- AlarmManager 状态机：去抖触发、恢复闭环、冷却期抑制（含 deferred 去重）、
  严重级只升不降、peak_score/last_value 跟踪、按 key 策略覆盖
- TimeSeriesStore 生命周期列：insert(status=active) / clear_alert /
  update_alert_severity / get_active_alerts / get_alert_history +
  ensure_alerts_schema 旧库迁移（幂等、无表安全）
- PipelineOrchestrator 端到端：启用生命周期后 4 个连续越限帧只产生 1 条记录、
  升级原地改写、恢复闭环；对照组不启用时逐帧告警行为不变
"""

import sqlite3
import sys
import time
import unittest
from pathlib import Path

# 测试也要先把 src 加进 sys.path（E402 已在 pyproject per-file-ignores 豁免）
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from anomaly_detection.alarm_manager import (  # noqa: E402
    SEVERITY_ORDER,
    AlarmManager,
    AlarmPolicy,
    AlarmState,
)
from data_pipeline.mqtt_bridge import InProcessBroker  # noqa: E402
from data_pipeline.pipeline_orchestrator import PipelineOrchestrator  # noqa: E402
from data_pipeline.query_api import DataQueryAPI  # noqa: E402
from data_pipeline.time_series_store import (  # noqa: E402
    TimeSeriesStore,
    ensure_alerts_schema,
)

KEY = "MaxCellVoltage"
ALARM_ID = f"{KEY}@1000.000000"


def feed(mgr: AlarmManager, pattern, t0: float = 1000.0, dt: float = 0.1, **kw):
    """按 violated 布尔序列逐帧喂同一 key，返回产生的事件列表"""
    events = []
    for i, violated in enumerate(pattern):
        ev = mgr.update(KEY, violated, t0 + i * dt, **kw)
        if ev is not None:
            events.append(ev)
    return events


def make_mgr(confirm=1, clear=1, cooldown=0.0, **kw) -> AlarmManager:
    return AlarmManager(
        default_policy=AlarmPolicy(
            confirm_frames=confirm, clear_frames=clear, cooldown_sec=cooldown, **kw
        )
    )


def wait_until(pred, timeout: float = 3.0, interval: float = 0.02) -> bool:
    """InProcessBroker 是异步派发线程，轮询等待条件成立"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if pred():
            return True
        time.sleep(interval)
    return pred()


class TestPolicyValidation(unittest.TestCase):
    def test_defaults(self):
        p = AlarmPolicy()
        self.assertEqual(p.confirm_frames, 3)
        self.assertEqual(p.clear_frames, 3)
        self.assertEqual(p.cooldown_sec, 30.0)
        self.assertIsNone(p.severity)

    def test_invalid_confirm_frames(self):
        with self.assertRaises(ValueError):
            AlarmPolicy(confirm_frames=0)

    def test_invalid_clear_frames(self):
        with self.assertRaises(ValueError):
            AlarmPolicy(clear_frames=0)

    def test_invalid_cooldown(self):
        with self.assertRaises(ValueError):
            AlarmPolicy(cooldown_sec=-1.0)

    def test_severity_order(self):
        self.assertLess(SEVERITY_ORDER["info"], SEVERITY_ORDER["warning"])
        self.assertLess(SEVERITY_ORDER["warning"], SEVERITY_ORDER["critical"])


class TestDebounceTrigger(unittest.TestCase):
    def test_below_confirm_no_trigger(self):
        mgr = make_mgr(confirm=3)
        events = feed(mgr, [True, True])
        self.assertEqual(events, [])
        self.assertEqual(mgr.channel_state(KEY), AlarmState.PENDING)
        self.assertEqual(mgr.stats["observations"], 2)
        self.assertEqual(mgr.stats["triggered"], 0)

    def test_trigger_at_confirm(self):
        mgr = make_mgr(confirm=3)
        events = feed(mgr, [True, True, True])
        self.assertEqual(len(events), 1)
        ev = events[0]
        self.assertEqual(ev.event, "triggered")
        self.assertEqual(ev.key, KEY)
        # t0=1000.0, dt=0.1 → 第三帧 ts=1000.2
        self.assertEqual(ev.alarm_id, f"{KEY}@1000.200000")
        self.assertEqual(ev.severity, "warning")
        self.assertEqual(ev.details["confirm_frames"], 3)
        self.assertEqual(ev.details["violation_frames"], 3)
        self.assertEqual(mgr.channel_state(KEY), AlarmState.ACTIVE)
        alarm = mgr.active_alarms[KEY]
        self.assertEqual(alarm.violation_frames, 3)
        # trigger_ts 取触发确认那一刻的帧时间（与 alarm_id 一致），非首个越限帧
        self.assertEqual(alarm.trigger_ts, 1000.2)

    def test_streak_reset_by_normal(self):
        mgr = make_mgr(confirm=3)
        events = feed(mgr, [True, True, False, True, True])
        self.assertEqual(events, [])
        self.assertEqual(mgr.channel_state(KEY), AlarmState.PENDING)

    def test_all_normal_silent(self):
        mgr = make_mgr(confirm=2)
        events = feed(mgr, [False] * 4)
        self.assertEqual(events, [])
        self.assertEqual(mgr.channel_state(KEY), AlarmState.NORMAL)
        self.assertEqual(mgr.stats["observations"], 4)

    def test_policy_severity_forces_event_severity(self):
        mgr = AlarmManager(
            default_policy=AlarmPolicy(confirm_frames=1, severity="critical")
        )
        events = feed(mgr, [True], severity="warning")
        self.assertEqual(events[0].severity, "critical")

    def test_per_key_policy_override(self):
        mgr = AlarmManager(
            default_policy=AlarmPolicy(confirm_frames=5),
            policies={KEY: AlarmPolicy(confirm_frames=1)},
        )
        self.assertEqual(mgr.policy_for(KEY).confirm_frames, 1)
        self.assertEqual(mgr.policy_for("OtherSignal").confirm_frames, 5)
        # KEY 单帧即触发；其他 key 单帧仍在去抖
        self.assertIsNotNone(mgr.update(KEY, True, 0.0))
        self.assertIsNone(mgr.update("OtherSignal", True, 1.0))
        self.assertEqual(mgr.channel_state("OtherSignal"), AlarmState.PENDING)


class TestClearLifecycle(unittest.TestCase):
    def test_cleared_after_clear_frames(self):
        mgr = make_mgr(confirm=1, clear=3)
        events = feed(mgr, [True, False, False, False])
        self.assertEqual([e.event for e in events], ["triggered", "cleared"])
        cleared = events[1]
        self.assertEqual(cleared.details["violation_frames"], 1)
        self.assertEqual(cleared.details["clear_frames"], 3)
        # t0=1000.0 触发，t3=1000.3 闭环
        self.assertAlmostEqual(cleared.details["duration_sec"], 0.3, places=6)
        self.assertEqual(cleared.severity, "warning")
        self.assertEqual(mgr.channel_state(KEY), AlarmState.COOLDOWN)
        self.assertEqual(mgr.active_alarms, {})

    def test_recovery_interrupted_resets_norm_streak(self):
        mgr = make_mgr(confirm=1, clear=3)
        events = feed(mgr, [True, False, False, True, False, False, False])
        self.assertEqual([e.event for e in events], ["triggered", "cleared"])
        cleared = events[1]
        # t0 与 t3 两帧越限；恢复被 t3 打断后重新数满 3 帧正常
        self.assertEqual(cleared.details["violation_frames"], 2)
        self.assertAlmostEqual(cleared.details["duration_sec"], 0.6, places=6)
        self.assertEqual(mgr.channel_state(KEY), AlarmState.COOLDOWN)

    def test_recovering_state_visible_midway(self):
        mgr = make_mgr(confirm=1, clear=3)
        feed(mgr, [True, False, False])
        self.assertEqual(mgr.channel_state(KEY), AlarmState.RECOVERING)


class TestCooldown(unittest.TestCase):
    def test_suppressed_during_cooldown_then_retrigger(self):
        mgr = make_mgr(confirm=1, clear=1, cooldown=10.0)
        timeline = [
            (1000.0, True),   # 触发
            (1001.0, False),  # 1 帧即闭环，冷却至 1011
            (1002.0, True),   # 冷却期越限 → 抑制
            (1003.0, True),   # deferred 已置 → 不重复计数
            (1004.0, False),  # 正常 → deferred 复位
            (1005.0, False),
            (1011.0, True),   # ts >= until 边界 → 重新触发
        ]
        events = []
        for ts, violated in timeline:
            ev = mgr.update(KEY, violated, ts)
            if ev is not None:
                events.append((ts, ev))
        self.assertEqual([e.event for _, e in events], ["triggered", "cleared", "triggered"])
        first_id = events[0][1].alarm_id
        second_id = events[2][1].alarm_id
        self.assertNotEqual(first_id, second_id)
        self.assertEqual(second_id, f"{KEY}@1011.000000")
        stats = mgr.stats
        self.assertEqual(stats["triggered"], 2)
        self.assertEqual(stats["cleared"], 1)
        self.assertEqual(stats["suppressed"], 1)

    def test_deferred_reset_allows_second_suppression(self):
        mgr = make_mgr(confirm=1, clear=1, cooldown=10.0)
        mgr.update(KEY, True, 1000.0)
        mgr.update(KEY, False, 1001.0)   # cleared, until=1011
        mgr.update(KEY, True, 1002.0)    # 第 1 次抑制
        self.assertEqual(mgr.stats["suppressed"], 1)
        mgr.update(KEY, True, 1003.0)    # deferred → 不重复计
        self.assertEqual(mgr.stats["suppressed"], 1)
        mgr.update(KEY, False, 1004.0)   # 正常帧复位 deferred
        mgr.update(KEY, True, 1005.0)    # 新一轮抑制
        self.assertEqual(mgr.stats["suppressed"], 2)

    def test_zero_cooldown_retrigger_immediately(self):
        mgr = make_mgr(confirm=1, clear=1, cooldown=0.0)
        events = feed(mgr, [True, False, True])
        self.assertEqual([e.event for e in events], ["triggered", "cleared", "triggered"])
        self.assertEqual(mgr.stats["suppressed"], 0)


class TestSeverityEscalation(unittest.TestCase):
    def test_escalate_only_up(self):
        mgr = make_mgr(confirm=1, clear=1)
        timeline = [
            (1000.0, True, "warning"),
            (1000.1, True, "critical"),   # 升级
            (1000.2, True, "critical"),   # 同级 → 无事件
            (1000.3, True, "warning"),    # 只升不降 → 无事件
            (1000.4, False, "info"),      # 闭环，携带最高严重级
        ]
        events = []
        for ts, violated, sev in timeline:
            ev = mgr.update(KEY, violated, ts, severity=sev)
            if ev is not None:
                events.append(ev)
        self.assertEqual(
            [e.event for e in events], ["triggered", "escalated", "cleared"]
        )
        esc = events[1]
        self.assertEqual(esc.details["from"], "warning")
        self.assertEqual(esc.details["to"], "critical")
        self.assertEqual(mgr.stats["escalated"], 1)
        self.assertEqual(events[2].severity, "critical")

    def test_peak_score_and_last_value_tracking(self):
        mgr = make_mgr(confirm=1, clear=1)
        mgr.update(KEY, True, 1000.0, score=0.4, reason="首次越限", value=6.0)
        mgr.update(KEY, True, 1000.1, score=0.8, reason="", value=9.0)
        mgr.update(KEY, True, 1000.2, score=0.6, reason="回落但仍越限", value=7.0)
        alarm = mgr.active_alarms[KEY]
        self.assertAlmostEqual(alarm.peak_score, 0.8)
        self.assertEqual(alarm.last_value, 7.0)
        # reason 为空时不覆盖上一条
        self.assertEqual(alarm.last_reason, "回落但仍越限")
        ev = mgr.update(KEY, False, 1000.3)
        self.assertEqual(ev.event, "cleared")
        self.assertAlmostEqual(ev.details["peak_score"], 0.8)
        self.assertEqual(ev.details["violation_frames"], 3)


class TestStatsReset(unittest.TestCase):
    def test_reset_clears_channels_keeps_stats(self):
        mgr = make_mgr(confirm=1)
        feed(mgr, [True])
        self.assertEqual(mgr.channel_state(KEY), AlarmState.ACTIVE)
        before = dict(mgr.stats)
        mgr.reset()
        self.assertEqual(mgr.active_alarms, {})
        self.assertEqual(mgr.channel_state(KEY), AlarmState.NORMAL)
        # reset 只清通道状态，累计观测数保留
        self.assertEqual(mgr.stats, before)


class TestStoreLifecycle(unittest.TestCase):
    def setUp(self):
        self.store = TimeSeriesStore(":memory:")
        self.store.open()

    def tearDown(self):
        self.store.close()

    def test_insert_active_and_query(self):
        self.store.insert_alert(
            1000.0, "veh", f"anomaly_{KEY}", "warning",
            details={"signal": KEY}, alarm_id=ALARM_ID, status="active",
        )
        self.assertEqual(self.store.total_alerts, 1)
        active = self.store.get_active_alerts()
        self.assertEqual(len(active), 1)
        row = active[0]
        self.assertEqual(row["alarm_id"], ALARM_ID)
        self.assertEqual(row["status"], "active")
        self.assertEqual(row["details"], {"signal": KEY})
        self.assertIsNone(row["clear_time"])
        self.assertEqual(len(self.store.get_alert_history()), 1)

    def test_clear_alert_closes_loop(self):
        self.store.insert_alert(
            1000.0, "veh", f"anomaly_{KEY}", "warning",
            alarm_id=ALARM_ID, status="active",
        )
        affected = self.store.clear_alert(ALARM_ID, 1005.0)
        self.assertEqual(affected, 1)
        self.assertEqual(self.store.get_active_alerts(), [])
        hist = self.store.get_alert_history()
        self.assertEqual(hist[0]["status"], "cleared")
        self.assertEqual(hist[0]["clear_time"], 1005.0)
        # 幂等：已闭环的再 clear 影响 0 行
        self.assertEqual(self.store.clear_alert(ALARM_ID, 1006.0), 0)

    def test_clear_unknown_alarm_id(self):
        self.assertEqual(self.store.clear_alert("no-such@0.0", 1.0), 0)

    def test_update_alert_severity(self):
        self.store.insert_alert(
            1000.0, "veh", f"anomaly_{KEY}", "warning",
            alarm_id=ALARM_ID, status="active",
        )
        self.assertEqual(self.store.update_alert_severity(ALARM_ID, "critical"), 1)
        self.assertEqual(self.store.get_active_alerts()[0]["severity"], "critical")
        self.assertEqual(self.store.update_alert_severity("no-such@0.0", "x"), 0)

    def test_legacy_insert_defaults_to_instant(self):
        self.store.insert_alert(1000.0, "veh", "anomaly_SOC", "warning")
        self.assertEqual(self.store.get_active_alerts(), [])
        hist = self.store.get_alert_history()
        self.assertEqual(hist[0]["status"], "instant")
        self.assertIsNone(hist[0]["alarm_id"])

    def test_vehicle_filter(self):
        for vid in ("v1", "v2"):
            self.store.insert_alert(
                1000.0, vid, f"anomaly_{KEY}", "warning",
                alarm_id=f"{KEY}@{vid}", status="active",
            )
        rows = self.store.get_active_alerts(vehicle_id="v1")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["vehicle_id"], "v1")


class TestSchemaMigration(unittest.TestCase):
    """ensure_alerts_schema：旧库（无生命周期列）原地升级"""

    LEGACY_DDL = (
        "CREATE TABLE alerts ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "timestamp REAL NOT NULL, "
        "vehicle_id TEXT NOT NULL, "
        "alert_type TEXT NOT NULL, "
        "severity TEXT NOT NULL, "
        "details TEXT DEFAULT '{}')"
    )

    def test_migration_adds_columns_and_backfills(self):
        conn = sqlite3.connect(":memory:")
        conn.execute(self.LEGACY_DDL)
        conn.execute(
            "INSERT INTO alerts (timestamp, vehicle_id, alert_type, severity, details) "
            "VALUES (1.0, 'v', 't', 'warning', '{}')"
        )
        ensure_alerts_schema(conn)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(alerts)")}
        self.assertTrue({"alarm_id", "status", "clear_time"} <= cols)
        row = conn.execute("SELECT status, alarm_id FROM alerts").fetchone()
        self.assertEqual(row[0], "instant")
        self.assertIsNone(row[1])
        # 幂等：再调一次不报错
        ensure_alerts_schema(conn)
        conn.close()

    def test_migration_noop_without_table(self):
        conn = sqlite3.connect(":memory:")
        ensure_alerts_schema(conn)  # 不应抛异常
        tables = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='alerts'"
        ).fetchall()
        self.assertEqual(tables, [])
        conn.close()


class TestQueryApiStatusFilter(unittest.TestCase):
    def setUp(self):
        self.db_path = Path(__file__).parent / "_tmp_alarm_api.db"
        self.db_path.unlink(missing_ok=True)
        self.store = TimeSeriesStore(self.db_path)
        self.store.open()
        self.api = DataQueryAPI(self.db_path)
        self.api.open()

    def tearDown(self):
        self.api.close()
        self.store.close()
        self.db_path.unlink(missing_ok=True)

    def test_status_filter_and_active_shortcut(self):
        self.store.insert_alert(
            1000.0, "veh", f"anomaly_{KEY}", "warning",
            alarm_id=ALARM_ID, status="active",
        )
        self.store.insert_alert(1001.0, "veh", "anomaly_SOC", "warning")
        self.assertEqual(len(self.api.query_alerts(status="active")), 1)
        self.assertEqual(len(self.api.query_alerts(status="instant")), 1)
        self.assertEqual(len(self.api.get_active_alerts()), 1)
        self.assertEqual(len(self.api.query_alerts(status="cleared")), 0)
        self.store.clear_alert(ALARM_ID, 1002.0)
        self.assertEqual(len(self.api.get_active_alerts()), 0)
        cleared = self.api.query_alerts(status="cleared")
        self.assertEqual(len(cleared), 1)
        self.assertEqual(cleared[0]["clear_time"], 1002.0)


class TestOrchestratorIntegration(unittest.TestCase):
    """端到端：越限帧 → 规则引擎 → 生命周期状态机 → MQTT → store 落库"""

    def setUp(self):
        self.broker = InProcessBroker()
        self.store = TimeSeriesStore(":memory:")
        self.pipeline = PipelineOrchestrator(
            broker=self.broker, store=self.store, vehicle_id="veh_it"
        )
        self.pipeline.enable_anomaly_detection()
        self.pipeline.enable_alarm_lifecycle(
            confirm_frames=2, clear_frames=2, cooldown_sec=0.0
        )
        self.pipeline.start()
        self.addCleanup(self.pipeline.stop)

    def feed(self, value: float, ts: float):
        self.pipeline.on_decoded_frame(
            "BMS_VOLTAGE_01",
            {KEY: {"value": value, "unit": "V", "raw": 0}},
            timestamp=ts,
        )

    def test_lifecycle_end_to_end(self):
        # RC10 再校准：默认 MaxCellVoltage ThresholdRule 现带 severity_weight=30
        # （warning 下限 4.242V，critical 下限 4.284V）。旧用例的 6.0/9.0V 是
        # 迁就 weight=1 死规则计分的非物理假值，现改用真实过充电压：
        # 4.25V→0.357(warning)，4.35V→1.0(critical)。
        # 帧1 越限但去抖未满 → 无告警
        self.feed(4.25, 1000.0)
        self.assertTrue(wait_until(lambda: self.store.total_signals >= 1))
        self.assertEqual(self.store.total_alerts, 0)
        # 帧2 确认 → 恰好 1 条 active
        self.feed(4.25, 1000.1)
        self.assertTrue(wait_until(lambda: self.store.total_alerts == 1))
        active = self.store.get_active_alerts()
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0]["alert_type"], f"anomaly_{KEY}")
        self.assertEqual(active[0]["severity"], "warning")
        self.assertEqual(active[0]["alarm_id"], f"{KEY}@1000.100000")
        # 帧3/4 持续越限 → 防轰炸：仍然只有 1 条
        self.feed(4.25, 1000.2)
        self.feed(4.25, 1000.3)
        self.assertTrue(wait_until(lambda: self.store.total_signals >= 4))
        time.sleep(0.15)
        self.assertEqual(self.store.total_alerts, 1)
        # 帧5 恶化到 4.35V → 原地升级为 critical，不新增记录
        self.feed(4.35, 1000.4)
        self.assertTrue(
            wait_until(
                lambda: (a := self.store.get_active_alerts())
                and a[0]["severity"] == "critical"
            )
        )
        self.assertEqual(self.store.total_alerts, 1)
        # 帧6/7 恢复正常 → 闭环
        self.feed(4.0, 1000.5)
        self.feed(4.0, 1000.6)
        self.assertTrue(wait_until(lambda: not self.store.get_active_alerts()))
        hist = self.store.get_alert_history()
        self.assertEqual(len(hist), 1)
        self.assertEqual(hist[0]["status"], "cleared")
        self.assertEqual(hist[0]["clear_time"], 1000.6)
        self.assertAlmostEqual(hist[0]["clear_time"] - hist[0]["timestamp"], 0.5, places=3)
        # 统计：生命周期事件各 1 次；帧级计数器保持旧语义（4 warning + 1 critical + 2 normal）
        stats = self.pipeline.stats
        ad = stats["anomaly_detection"]
        self.assertEqual(ad["alarm_lifecycle"]["triggered"], 1)
        self.assertEqual(ad["alarm_lifecycle"]["escalated"], 1)
        self.assertEqual(ad["alarm_lifecycle"]["cleared"], 1)
        self.assertEqual(ad["alarm_lifecycle"]["suppressed"], 0)
        self.assertEqual(ad["warnings"], 4)
        self.assertEqual(ad["criticals"], 1)
        # 旧语义：正常帧不进计数器，normals 键不应出现
        self.assertNotIn("normals", ad)
        self.assertEqual(ad["active_alarms"], 0)


class TestLegacyBehaviorUnchanged(unittest.TestCase):
    """对照组：不启用生命周期时，逐帧告警的旧行为必须原样保留"""

    def setUp(self):
        self.broker = InProcessBroker()
        self.store = TimeSeriesStore(":memory:")
        self.pipeline = PipelineOrchestrator(
            broker=self.broker, store=self.store, vehicle_id="veh_legacy"
        )
        self.pipeline.enable_anomaly_detection()
        self.pipeline.start()
        self.addCleanup(self.pipeline.stop)

    def test_per_frame_alerts_still_instant(self):
        # 4.25V → RC10 校准后的 warning 档（见 test_lifecycle_end_to_end 注释）
        for i, ts in enumerate((2000.0, 2000.1)):
            self.pipeline.on_decoded_frame(
                "BMS_VOLTAGE_01",
                {KEY: {"value": 4.25, "unit": "V", "raw": 0}},
                timestamp=ts,
            )
            _ = i
        self.assertTrue(wait_until(lambda: self.store.total_alerts == 2))
        rows = self.store.get_alert_history()
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertEqual(row["status"], "instant")
            self.assertIsNone(row["alarm_id"])
        self.assertEqual(self.store.get_active_alerts(), [])
        stats = self.pipeline.stats["anomaly_detection"]
        self.assertNotIn("alarm_lifecycle", stats)
        self.assertEqual(stats["warnings"], 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
