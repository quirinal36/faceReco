"""
오늘 출석 명단 캐시

`GET /api/v1/attendance/today` 를 ROSTER_REFRESH_SEC 간격으로 다시 읽어
카메라 인식 루프가 매 프레임마다 서버를 호출하지 않게 합니다.

명단은 단말(.env) 계정으로 읽습니다. 그래야 선생님이 로그인하지 않은
상태에서도 입구 카메라가 출석을 처리할 수 있습니다. 단말 계정이 비어 있으면
명단 없이 동작하고, 체크인은 웹훅 서버의 판정에만 맡깁니다.
"""

from __future__ import annotations

import threading
import time
from datetime import date
from typing import Any, Callable, Dict, List, Optional

from config import Settings, get_settings
from services.edu_api import EduApiClient, EduApiError, get_edu_api_client


class RosterCache:
    def __init__(self, settings: Optional[Settings] = None,
                 client_factory: Callable[[], EduApiClient] = get_edu_api_client):
        self.settings = settings or get_settings()
        self._client_factory = client_factory
        self._lock = threading.Lock()
        self._sheet: Dict[str, Any] = {}
        self._by_student: Dict[str, Dict[str, Any]] = {}
        self._fetched_at: float = 0.0
        self._fetched_for: str = ""
        self._refreshing = False
        self.last_error: Optional[str] = None

    # ---------- 적재 ----------

    def _stale(self, today: str) -> bool:
        if self._fetched_for != today:
            return True
        return time.time() - self._fetched_at >= self.settings.roster_refresh_sec

    def refresh(self, force: bool = False) -> bool:
        """필요하면 명단을 다시 읽는다. 성공 여부를 돌려준다 (실패해도 이전 명단 유지)."""
        today = date.today().isoformat()
        with self._lock:
            if not force and not self._stale(today):
                return True
            # 실패 직후 폭주 방지: 실패해도 fetched_at 을 갱신한다.
            self._fetched_at = time.time()
            self._fetched_for = today
        try:
            client = self._client_factory()
            if not client.ready:
                self.last_error = "roster_not_configured"
                return False
            sheet = client.get_today_attendance()
        except EduApiError:
            self.last_error = "roster_fetch_failed"
            return False
        rows = sheet.get("rows") or []
        by_student: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            sid = row.get("studentId")
            if not sid:
                continue
            # 한 학생이 여러 수업이면 가장 이른 등원 시각 하나만 남긴다.
            existing = by_student.get(sid)
            if existing is None or (row.get("checkedInAt") and not existing.get("checkedInAt")):
                by_student[sid] = row
        for extra in sheet.get("extras") or []:
            sid = extra.get("studentId")
            if sid and sid not in by_student:
                by_student[sid] = {**extra, "extra": True}
        with self._lock:
            self._sheet = sheet
            self._by_student = by_student
            self.last_error = None
        return True

    def refresh_in_background(self) -> bool:
        """명단이 오래됐으면 별도 스레드에서 다시 읽고 바로 돌아온다.

        카메라 추론 스레드처럼 네트워크를 기다리면 안 되는 곳에서 쓴다.
        이미 읽는 중이거나 아직 새것이면 아무것도 하지 않는다.
        새로 읽기를 시작했으면 True.
        """
        today = date.today().isoformat()
        with self._lock:
            if self._refreshing or not self._stale(today):
                return False
            self._refreshing = True

        def run() -> None:
            try:
                self.refresh()
            except Exception:
                self.last_error = "roster_fetch_failed"
            finally:
                with self._lock:
                    self._refreshing = False

        threading.Thread(target=run, name="roster-refresh", daemon=True).start()
        return True

    def mark_checked_in(self, student_id: str, checked_in_at: str, source: str = "face") -> None:
        """웹훅 성공 직후 다음 재조회 전까지 로컬 명단에 반영"""
        with self._lock:
            row = self._by_student.get(student_id)
            if row is not None and not row.get("checkedInAt"):
                row["checkedInAt"] = checked_in_at
                row["source"] = source
                self._sheet["checkedInCount"] = int(self._sheet.get("checkedInCount", 0)) + 1
                self._sheet["notYetCount"] = max(0, int(self._sheet.get("notYetCount", 0)) - 1)

    # ---------- 조회 ----------

    @property
    def loaded(self) -> bool:
        return bool(self._fetched_for) and self.last_error is None

    def row_for(self, student_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._by_student.get(student_id)
            return dict(row) if row else None

    def is_checked_in(self, student_id: str) -> bool:
        row = self.row_for(student_id)
        return bool(row and row.get("checkedInAt"))

    def is_expected(self, student_id: str) -> bool:
        row = self.row_for(student_id)
        return bool(row and not row.get("extra"))

    def summary(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "date": self._sheet.get("date"),
                "expectedCount": self._sheet.get("expectedCount", 0),
                "checkedInCount": self._sheet.get("checkedInCount", 0),
                "notYetCount": self._sheet.get("notYetCount", 0),
                "loaded": self.loaded,
                "error": self.last_error,
            }

    def rows(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(row) for row in self._sheet.get("rows") or []]


_cache: Optional[RosterCache] = None
_cache_lock = threading.Lock()


def get_roster_cache() -> RosterCache:
    global _cache
    if _cache is None:
        with _cache_lock:
            if _cache is None:
                _cache = RosterCache()
    return _cache
