"""报警生命周期管理器（v1.1）

在逐帧异常检测结果之上叠加一层「去抖 → 确认 → 升级 → 恢复 → 冷却」状态机，
解决两个工程问题：

1. 误报轰炸：单帧瞬时越限就告警，真实车辆场景（传感器噪声、路面颠簸）会产生
   海量无意义告警，把真正的故障淹没。
2. 缺少恢复语义：告警只发生不闭环，上层无法区分「正在发生的告警」与「已恢复的
   历史告警」，仪表盘也没法展示"当前活跃告警"。

状态机（每个信号 key 独立维护一个通道）::

    NORMAL ──越限帧──▶ PENDING ──连续 confirm_frames 帧──▶ ACTIVE
      ▲                  │  ▲                                 │
      │                  │正常帧(去抖清零)          越限帧(刷新/升级) │
      │                  ▼  │                                 ▼
      │                NORMAL ◀────── RECOVERING ◀──正常帧────┘
      │                                   │
      │                             连续 clear_frames 帧 → 发 cleared
      │                                   ▼
      └──────冷却期满──── COOLDOWN（期内越限: 不触发, suppressed+1）

事件（``update()`` 的非 None 返回值）：

- ``triggered``  连续 N 帧越限确认，报警开始；alarm_id = ``"{key}@{ts:.6f}"``
- ``escalated``  ACTIVE 期间观测到更高严重级（只升不降，一次升级只发一次事件）
- ``cleared``    连续 M 帧正常确认恢复，随后进入冷却期

设计取舍：

- **只升不降**：严重级降级只发生在报警整体闭环之后，避免 ACTIVE 期间级别抖动
  （电压在阈值边缘振荡时告警级别忽高忽低没有意义）。
- **冷却抑制按「回合」计数**：冷却期内的一个越限回合无论多少帧，``suppressed``
  只加一次，否则退化成逐帧计数，数字失去"被压掉了几个回合"的含义。
- **策略按 key 覆盖**：如 PackVoltage 关键可 confirm_frames=1（立即报），
  BatteryTemp 噪声大可 confirm_frames=5（多重去抖）。

与既有模块的关系：本模块**不感知规则**——上游把 ``FusedAnomalyResult.is_anomalous``
和 ``alert_level.value`` 喂进来即可，因此对 RuleEngine / AnomalyScorer 零侵入。
"""

from __future__ import annotations

from dataclasses import dataclass, field


class AlarmState:
    """报警生命周期通道状态（用类常量而非 Enum：details 里直接是字符串，省一层 .value）"""

    NORMAL = "normal"  # 无违规
    PENDING = "pending"  # 越限帧累积中，未达确认帧数（去抖期）
    ACTIVE = "active"  # 报警已确认，持续中
    RECOVERING = "recovering"  # 正常帧累积中，待确认恢复
    COOLDOWN = "cooldown"  # 已恢复的冷却期，抑制立即重触发


#: 严重级排序，用于「只升不降」比较；未知级别按 0（最低）处理
SEVERITY_ORDER = {"info": 0, "warning": 1, "critical": 2}


def _sev_rank(severity: str) -> int:
    return SEVERITY_ORDER.get(severity, 0)


@dataclass
class AlarmPolicy:
    """单个（或默认）通道的生命周期策略"""

    confirm_frames: int = 3
    """连续越限帧数达到该值才触发报警（去抖窗口）"""

    clear_frames: int = 3
    """连续正常帧数达到该值才确认恢复（防抖动恢复）"""

    cooldown_sec: float = 30.0
    """恢复后的冷却期（秒）。期内再次越限不触发新报警，只计 suppressed；
    0 表示无冷却（恢复后立即可再触发）。冷却期内的持续越限回合若拖过冷却期
    结束仍在越限，则照常触发——抑制的是「恢复后马上又坏」，不是「一直坏」。"""

    severity: str | None = None
    """强制严重级；None 表示采用上游观测值（如 FusedAnomalyResult.alert_level.value）"""

    def __post_init__(self) -> None:
        if self.confirm_frames < 1:
            raise ValueError("confirm_frames 必须 >= 1")
        if self.clear_frames < 1:
            raise ValueError("clear_frames 必须 >= 1")
        if self.cooldown_sec < 0:
            raise ValueError("cooldown_sec 不能为负")


@dataclass
class AlarmEvent:
    """一次生命周期事件（triggered / escalated / cleared）"""

    event: str
    key: str
    alarm_id: str
    severity: str
    timestamp: float
    details: dict = field(default_factory=dict)


@dataclass
class ActiveAlarm:
    """一条进行中的报警实例"""

    key: str
    alarm_id: str
    severity: str
    trigger_ts: float
    last_ts: float
    violation_frames: int
    peak_score: float
    last_reason: str
    last_value: float | None = None

    @property
    def duration_sec(self) -> float:
        return self.last_ts - self.trigger_ts


@dataclass
class _ChannelState:
    """内部：单通道状态机的可变状态"""

    state: str = AlarmState.NORMAL
    viol_streak: int = 0
    norm_streak: int = 0
    cooldown_until: float = 0.0
    active: ActiveAlarm | None = None
    deferred: bool = False  # 冷却期内是否已把当前越限回合计入 suppressed


class AlarmManager:
    """报警生命周期管理器

    用法::

        mgr = AlarmManager(default_policy=AlarmPolicy(confirm_frames=3))
        ev = mgr.update("MaxCellVoltage", violated=True, timestamp=ts,
                        severity="warning", score=0.43, reason="超上限4.2V",
                        value=6.0)
        if ev is not None:
            ...  # ev.event in {"triggered", "escalated", "cleared"}

    每个 key 一条独立状态机通道；``update()`` 必须按时间递增喂入（与 CAN 帧
    到达顺序一致），跨 key 的时间戳可以交错。
    """

    def __init__(
        self,
        default_policy: AlarmPolicy | None = None,
        policies: dict[str, AlarmPolicy] | None = None,
    ) -> None:
        self._default_policy = default_policy or AlarmPolicy()
        self._policies = dict(policies or {})
        self._channels: dict[str, _ChannelState] = {}
        self._stats = {
            "observations": 0,
            "triggered": 0,
            "escalated": 0,
            "cleared": 0,
            "suppressed": 0,
        }

    def policy_for(self, key: str) -> AlarmPolicy:
        """取 key 的策略；未单独配置时用默认策略"""
        return self._policies.get(key, self._default_policy)

    def update(
        self,
        key: str,
        violated: bool,
        timestamp: float,
        *,
        severity: str = "warning",
        score: float = 0.0,
        reason: str = "",
        value: float | None = None,
    ) -> AlarmEvent | None:
        """喂入一次观测，推进状态机；产生生命周期事件时返回 AlarmEvent，否则 None

        Args:
            key: 通道键（通常是信号名，如 "MaxCellVoltage"）
            violated: 本帧是否越限（上游 fused.is_anomalous）
            timestamp: 事件时间戳（秒）
            severity: 观测严重级（上游 alert_level.value），policy.severity 可覆盖
            score: 融合分数，用于 peak_score 统计与事件 details
            reason: 触发原因文本（越限帧才有意义）
            value: 观测物理值
        """
        ch = self._channels.setdefault(key, _ChannelState())
        policy = self.policy_for(key)
        sev = policy.severity or severity
        self._stats["observations"] += 1

        # ── 更新连续计数；正常帧到来即重置去抖进度与冷却抑制标记 ──
        if violated:
            ch.viol_streak += 1
            ch.norm_streak = 0
        else:
            ch.norm_streak += 1
            ch.viol_streak = 0
            ch.deferred = False

        # ── 报警进行中（ACTIVE/RECOVERING）：刷新、升级或恢复 ──
        if ch.state in (AlarmState.ACTIVE, AlarmState.RECOVERING) and ch.active is not None:
            alarm = ch.active
            if violated:
                ch.state = AlarmState.ACTIVE
                alarm.last_ts = timestamp
                alarm.violation_frames += 1
                alarm.peak_score = max(alarm.peak_score, score)
                if reason:
                    alarm.last_reason = reason
                alarm.last_value = value
                if _sev_rank(sev) > _sev_rank(alarm.severity):
                    prev = alarm.severity
                    alarm.severity = sev
                    self._stats["escalated"] += 1
                    return AlarmEvent(
                        event="escalated",
                        key=key,
                        alarm_id=alarm.alarm_id,
                        severity=sev,
                        timestamp=timestamp,
                        details={
                            "from": prev,
                            "to": sev,
                            "score": score,
                            "reason": alarm.last_reason,
                            "value": value,
                            "duration_sec": round(alarm.duration_sec, 3),
                        },
                    )
                return None
            # 正常帧：达到确认帧数则闭环，否则进入/停留在恢复观察期
            if ch.norm_streak >= policy.clear_frames:
                duration = timestamp - alarm.trigger_ts
                ch.state = AlarmState.COOLDOWN
                ch.cooldown_until = timestamp + policy.cooldown_sec
                ch.active = None
                self._stats["cleared"] += 1
                return AlarmEvent(
                    event="cleared",
                    key=key,
                    alarm_id=alarm.alarm_id,
                    severity=alarm.severity,
                    timestamp=timestamp,
                    details={
                        "duration_sec": round(duration, 3),
                        "violation_frames": alarm.violation_frames,
                        "peak_score": alarm.peak_score,
                        "clear_frames": policy.clear_frames,
                    },
                )
            ch.state = AlarmState.RECOVERING
            return None

        # ── 冷却期（无进行中报警）──
        if ch.state == AlarmState.COOLDOWN:
            if not violated:
                if timestamp >= ch.cooldown_until:
                    ch.state = AlarmState.NORMAL
                return None
            # 冷却期内的越限帧：进入 PENDING 累积，是否触发由下方冷却闸门决定
            ch.state = AlarmState.PENDING

        # ── NORMAL / PENDING：去抖触发路径 ──
        if not violated:
            ch.state = AlarmState.NORMAL
            return None

        if ch.viol_streak >= policy.confirm_frames:
            if timestamp < ch.cooldown_until:
                # 冷却闸门：压掉本回合，一个回合只计一次 suppressed
                ch.state = AlarmState.PENDING
                if not ch.deferred:
                    ch.deferred = True
                    self._stats["suppressed"] += 1
                return None
            # 触发
            ch.state = AlarmState.ACTIVE
            ch.deferred = False
            alarm = ActiveAlarm(
                key=key,
                alarm_id=f"{key}@{timestamp:.6f}",
                severity=sev,
                trigger_ts=timestamp,
                last_ts=timestamp,
                violation_frames=ch.viol_streak,
                peak_score=score,
                last_reason=reason,
                last_value=value,
            )
            ch.active = alarm
            self._stats["triggered"] += 1
            return AlarmEvent(
                event="triggered",
                key=key,
                alarm_id=alarm.alarm_id,
                severity=sev,
                timestamp=timestamp,
                details={
                    "confirm_frames": policy.confirm_frames,
                    "violation_frames": ch.viol_streak,
                    "score": score,
                    "reason": reason,
                    "value": value,
                },
            )

        ch.state = AlarmState.PENDING
        return None

    def channel_state(self, key: str) -> str:
        """查询通道当前状态（AlarmState 常量字符串）；未知 key 返回 NORMAL"""
        ch = self._channels.get(key)
        return ch.state if ch is not None else AlarmState.NORMAL

    @property
    def active_alarms(self) -> dict[str, ActiveAlarm]:
        """当前进行中的报警快照 {key: ActiveAlarm}"""
        return {k: ch.active for k, ch in self._channels.items() if ch.active is not None}

    @property
    def stats(self) -> dict[str, int]:
        """运行统计（observations/triggered/escalated/cleared/suppressed）"""
        return dict(self._stats)

    def reset(self) -> None:
        """清空所有通道状态（测试/场景切换用）

        注意：进行中的报警不会补发 cleared 事件——上层若需要闭环语义，
        应先喂正常帧走完恢复流程，或自行持久化 active_alarms 快照。
        """
        self._channels.clear()


__all__ = [
    "AlarmState",
    "AlarmPolicy",
    "AlarmEvent",
    "ActiveAlarm",
    "AlarmManager",
    "SEVERITY_ORDER",
]
