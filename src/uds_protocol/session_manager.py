"""UDS会话管理器 (ISO 14229 §9.2)

管理诊断会话状态:
- Default Session (0x01): 上电默认，仅基础服务
- Programming Session (0x02): 刷写专用，需安全访问
- Extended Session (0x03): 扩展诊断，更多服务可用

会话超时:
- 如果Tester在timeout内未发送任何请求，ECU自动回到Default Session
- TesterPresent(0x3E)用于保持非默认会话活跃

面试考点: 会话切换条件、超时机制、TesterPresent的作用
"""

from __future__ import annotations

import time

from .constants import DEFAULT_SESSION_TIMEOUT, EXTENDED_SESSION_TIMEOUT, SESSION_TYPE


class SessionManager:
    """诊断会话管理器"""

    # Session timeout mapping
    # key 声明成 int 而非 SESSION_TYPE：后者是 IntEnum，而 self._current_session 存的是
    # 从线上报文解析出的原始 int，写成 dict[SESSION_TYPE, float] 会让 .get(int, ...) 不匹配
    TIMEOUTS: dict[int, float] = {
        SESSION_TYPE.DEFAULT: float("inf"),  # Default never times out
        SESSION_TYPE.PROGRAMMING: EXTENDED_SESSION_TIMEOUT,
        SESSION_TYPE.EXTENDED: EXTENDED_SESSION_TIMEOUT,
        SESSION_TYPE.SAFETY_SYSTEM: EXTENDED_SESSION_TIMEOUT,
    }

    def __init__(self):
        self._current_session: int = SESSION_TYPE.DEFAULT
        self._last_activity: float = time.time()
        self._session_start_time: float = time.time()

    @property
    def current_session(self) -> int:
        """当前会话类型（检查超时后返回）"""
        self._check_timeout()
        return self._current_session

    @property
    def session_name(self) -> str:
        try:
            return SESSION_TYPE(self.current_session).name
        except ValueError:
            return f"UNKNOWN_0x{self.current_session:02X}"

    @property
    def session_duration(self) -> float:
        """当前会话持续时间(秒)"""
        return time.time() - self._session_start_time

    def switch_session(self, target_session: int) -> bool:
        """切换到目标会话

        Returns:
            True if switch successful
        """
        if target_session not in (s.value for s in SESSION_TYPE):
            return False

        self._current_session = target_session
        self._last_activity = time.time()
        self._session_start_time = time.time()
        return True

    def update_activity(self) -> None:
        """更新最后活动时间（每次收到请求时调用）"""
        self._last_activity = time.time()

    def _check_timeout(self) -> None:
        """检查会话是否超时，超时则回退到Default"""
        if self._current_session == SESSION_TYPE.DEFAULT:
            return

        timeout = self.TIMEOUTS.get(self._current_session, DEFAULT_SESSION_TIMEOUT)
        elapsed = time.time() - self._last_activity

        if elapsed > timeout:
            self._current_session = SESSION_TYPE.DEFAULT
            self._session_start_time = time.time()

    def is_in_extended_session(self) -> bool:
        """是否在扩展或编程会话中"""
        self._check_timeout()
        return self._current_session in (SESSION_TYPE.EXTENDED, SESSION_TYPE.PROGRAMMING)

    def reset(self) -> None:
        """复位到默认会话"""
        self._current_session = SESSION_TYPE.DEFAULT
        self._last_activity = time.time()
        self._session_start_time = time.time()
