"""
선생님 로그인 세션

UI 에서 입력한 이메일/비밀번호로 edu-manager(Supabase Auth) 에 로그인하고,
`GET /api/v1/auth/me` 로 직원 역할(admin/staff/teacher)을 확인한 뒤
**로컬 세션 토큰**을 발급합니다.

브라우저는 Supabase 토큰을 절대 받지 않습니다. 로컬 세션 토큰 → Supabase
토큰 매핑은 이 프로세스 메모리에만 있고, 서버를 재시작하면 모두 사라집니다.
이후 그 선생님이 요청하는 학생/명단 조회는 본인 토큰으로 수행됩니다.
"""

from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from config import Settings, get_settings
from services.edu_api import EduApiClient, EduApiError, SupabaseTokenManager

# 마지막 사용 후 이 시간이 지나면 세션 폐기
SESSION_IDLE_TIMEOUT_SEC = 12 * 60 * 60
# 한 프로세스에서 동시에 유지하는 세션 상한 (메모리 보호)
MAX_SESSIONS = 32
# 로그인 실패 제한 (이메일 무관, 프로세스 전체)
LOGIN_FAILURE_LIMIT = 5
LOGIN_LOCKOUT_SEC = 30

ALLOWED_STAFF_ROLES = frozenset({"admin", "staff", "teacher"})


class TeacherLoginError(Exception):
    """로그인 실패. status_code 는 로컬 API 가 그대로 돌려줄 HTTP 상태."""

    def __init__(self, message: str, status_code: int = 401):
        super().__init__(message)
        self.status_code = status_code


@dataclass
class TeacherUser:
    """브라우저에 보여줄 수 있는 최소 사용자 정보"""

    id: str
    name: str
    email: str
    role: str
    organization: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "email": self.email,
            "role": self.role,
            "organization": self.organization,
        }


@dataclass
class TeacherSession:
    token: str
    user: TeacherUser
    client: EduApiClient
    created_at: float = field(default_factory=time.time)
    last_used_at: float = field(default_factory=time.time)

    def touch(self) -> None:
        self.last_used_at = time.time()

    @property
    def expired(self) -> bool:
        return time.time() - self.last_used_at > SESSION_IDLE_TIMEOUT_SEC


def _pick_organization(me: Dict[str, Any], org_id: str) -> Optional[str]:
    for membership in me.get("organizations") or []:
        if isinstance(membership, dict) and membership.get("id") == org_id:
            return membership.get("name") or membership.get("slug")
    return None


class TeacherSessionStore:
    """로컬 세션 토큰 ↔ 선생님 edu-manager 세션 (스레드 안전)"""

    def __init__(self, settings: Optional[Settings] = None):
        self.settings = settings or get_settings()
        self._sessions: Dict[str, TeacherSession] = {}
        self._lock = threading.Lock()
        self._failures = 0
        self._blocked_until = 0.0

    # ---------- 로그인 ----------

    def _check_lockout(self) -> None:
        if time.time() < self._blocked_until:
            raise TeacherLoginError("Too many failed sign-in attempts", status_code=429)

    def _record_failure(self) -> None:
        with self._lock:
            self._failures += 1
            if self._failures >= LOGIN_FAILURE_LIMIT:
                self._failures = 0
                self._blocked_until = time.time() + LOGIN_LOCKOUT_SEC

    def _record_success(self) -> None:
        with self._lock:
            self._failures = 0

    def login(self, email: str, password: str) -> TeacherSession:
        """이메일/비밀번호로 로그인해 로컬 세션을 만든다."""
        if not self.settings.teacher_login_ready:
            raise TeacherLoginError("Edu Manager sign-in is not configured", status_code=503)
        email = email.strip().lower()
        if not email or not password or len(email) > 254 or len(password) > 256:
            raise TeacherLoginError("Invalid credentials", status_code=401)
        self._check_lockout()

        tokens = SupabaseTokenManager(self.settings, email, password, keep_password=False)
        client = EduApiClient(self.settings, token_manager=tokens)
        try:
            tokens.login()
            me = client.get_me()
        except EduApiError as exc:
            if exc.status_code in (400, 401, 403):
                self._record_failure()
                raise TeacherLoginError("Invalid credentials", status_code=401) from exc
            raise TeacherLoginError("Edu Manager is unavailable", status_code=503) from exc

        role = str(me.get("role") or "")
        if role not in ALLOWED_STAFF_ROLES:
            self._record_failure()
            raise TeacherLoginError("This account is not a staff account", status_code=403)

        self._record_success()
        user = TeacherUser(
            id=str(me.get("id") or ""),
            name=str(me.get("name") or email),
            email=str(me.get("email") or email),
            role=role,
            organization=_pick_organization(me, self.settings.org_id),
        )
        session = TeacherSession(token=secrets.token_urlsafe(48), user=user, client=client)
        with self._lock:
            self._evict_locked()
            self._sessions[session.token] = session
        return session

    # ---------- 조회/폐기 ----------

    def _evict_locked(self) -> None:
        expired = [token for token, s in self._sessions.items() if s.expired]
        for token in expired:
            self._sessions.pop(token, None)
        while len(self._sessions) >= MAX_SESSIONS:
            oldest = min(self._sessions.values(), key=lambda s: s.last_used_at)
            self._sessions.pop(oldest.token, None)

    def get(self, token: str) -> Optional[TeacherSession]:
        """유효한 세션을 돌려주고 사용 시각을 갱신. 없거나 만료면 None."""
        if not token:
            return None
        with self._lock:
            session = self._sessions.get(token)
            if session is None:
                return None
            if session.expired:
                self._sessions.pop(token, None)
                return None
            session.touch()
            return session

    def logout(self, token: str) -> bool:
        with self._lock:
            return self._sessions.pop(token, None) is not None

    def clear(self) -> None:
        with self._lock:
            self._sessions.clear()
            self._failures = 0
            self._blocked_until = 0.0

    def __len__(self) -> int:
        with self._lock:
            return len(self._sessions)


_store: Optional[TeacherSessionStore] = None
_store_lock = threading.Lock()


def get_teacher_session_store() -> TeacherSessionStore:
    """TeacherSessionStore 싱글톤"""
    global _store
    if _store is None:
        with _store_lock:
            if _store is None:
                _store = TeacherSessionStore()
    return _store
