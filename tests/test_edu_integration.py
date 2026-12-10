"""Teacher sign-in, student roster, and webhook check-in against Edu Manager.

Every outbound call is faked. No request leaves the test process.
"""

from __future__ import annotations

import importlib
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPOSITORY_ROOT / "backend"))

from config import Settings  # noqa: E402
from services import edu_auth  # noqa: E402
from services.checkin_client import CheckInError, CheckInResult  # noqa: E402
from services.edu_api import EduApiClient, EduApiError, SupabaseTokenManager  # noqa: E402
from services.roster import RosterCache  # noqa: E402

OPERATOR_TOKEN = "operator-token-" + "a" * 40
DEVICE_TOKEN = "device-token-" + "b" * 40
ORG_ID = "00000000-0000-4000-a000-000000000001"


def make_settings(**overrides) -> Settings:
    values = dict(
        api_base_url="https://edu.example",
        org_id=ORG_ID,
        supabase_url="https://supabase.example",
        supabase_publishable_key="sb_publishable_test",
        login_email="",
        login_password="",
        webhook_secret="secret",
        device_id="jetson-test",
        checkin_enabled=True,
        roster_refresh_sec=60,
        prompt_timeout_sec=20,
        prompt_cooldown_sec=300,
        request_timeout_sec=5,
    )
    values.update(overrides)
    return Settings(**values)


ME = {
    "id": "staff-1",
    "name": "선생님",
    "email": "teacher@example.com",
    "role": "teacher",
    "organizations": [{"id": ORG_ID, "slug": "academy", "name": "학원", "role": "member"}],
}


@pytest.fixture
def fake_edu(monkeypatch):
    """Fake Supabase login and /auth/me. Returns a dict the test can tweak."""
    state = {"password": "correct-horse", "me": dict(ME), "logins": 0, "me_error": None}

    def login(self):
        state["logins"] += 1
        if self._password != state["password"]:
            raise EduApiError("login failed", status_code=401)
        self._access_token = "supabase-access"
        self._expires_at = time.time() + 3600
        if not self._keep_password:
            self._password = None
        return {"id": state["me"]["id"], "email": state["me"]["email"]}

    def get_me(self):
        if state["me_error"]:
            raise state["me_error"]
        return dict(state["me"])

    monkeypatch.setattr(SupabaseTokenManager, "login", login)
    monkeypatch.setattr(EduApiClient, "get_me", get_me)
    return state


@pytest.fixture
def store(monkeypatch, fake_edu):
    session_store = edu_auth.TeacherSessionStore(make_settings())
    monkeypatch.setattr(edu_auth, "_store", session_store)
    yield session_store
    session_store.clear()


@pytest.fixture
def client(monkeypatch, store):
    monkeypatch.setenv("FACERECO_OPERATOR_TOKEN", OPERATOR_TOKEN)
    monkeypatch.setenv("FACERECO_DEVICE_TOKEN", DEVICE_TOKEN)
    monkeypatch.setenv("FACERECO_ENV", "development")
    for name in (
        "FACERECO_OPERATOR_TOKEN_FILE", "FACERECO_DEVICE_TOKEN_FILE",
        "FACERECO_CORS_ORIGINS", "FACERECO_BIND_HOST", "FACERECO_ALLOW_NON_LOOPBACK",
    ):
        monkeypatch.delenv(name, raising=False)
    security = importlib.import_module("security")
    security.get_security_config.cache_clear()
    server = importlib.import_module("server")
    yield TestClient(server.app, base_url="http://127.0.0.1")
    server.app.dependency_overrides.clear()
    security.get_security_config.cache_clear()


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------- sign-in


def test_teacher_login_issues_local_session_with_operator_role(client, fake_edu, store):
    response = client.post(
        "/api/auth/login",
        json={"email": "Teacher@Example.com", "password": "correct-horse"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["role"] == "operator"
    assert body["user"] == {
        "id": "staff-1", "name": "선생님", "email": "teacher@example.com",
        "role": "teacher", "organization": "학원",
    }
    token = body["token"]
    assert token != "supabase-access" and len(token) >= 48
    assert "supabase-access" not in response.text

    whoami = client.get("/api/auth/whoami", headers=bearer(token))
    assert whoami.status_code == 200
    assert whoami.json()["role"] == "operator"
    assert whoami.json()["user"]["name"] == "선생님"

    # A teacher session is an operator, never a kiosk device.
    assert client.post("/api/liveness/start", headers=bearer(token)).status_code == 403

    assert client.post("/api/auth/logout", headers=bearer(token)).status_code == 200
    assert client.get("/api/auth/whoami", headers=bearer(token)).status_code == 401
    assert len(store) == 0


def test_wrong_password_is_rejected_and_rate_limited(client, fake_edu):
    for _ in range(edu_auth.LOGIN_FAILURE_LIMIT):
        response = client.post(
            "/api/auth/login", json={"email": "teacher@example.com", "password": "nope"}
        )
        assert response.status_code == 401
        assert "nope" not in response.text
    locked = client.post(
        "/api/auth/login", json={"email": "teacher@example.com", "password": "correct-horse"}
    )
    assert locked.status_code == 429


def test_non_staff_accounts_cannot_sign_in(client, fake_edu):
    fake_edu["me"]["role"] = "guardian"
    response = client.post(
        "/api/auth/login", json={"email": "teacher@example.com", "password": "correct-horse"}
    )
    assert response.status_code == 403


def test_login_reports_missing_configuration_without_contacting_anyone(monkeypatch, fake_edu):
    session_store = edu_auth.TeacherSessionStore(make_settings(supabase_url=""))
    with pytest.raises(edu_auth.TeacherLoginError) as error:
        session_store.login("teacher@example.com", "correct-horse")
    assert error.value.status_code == 503
    assert fake_edu["logins"] == 0


def test_edu_manager_outage_during_login_is_a_503(client, fake_edu):
    fake_edu["me_error"] = EduApiError("boom", status_code=500)
    response = client.post(
        "/api/auth/login", json={"email": "teacher@example.com", "password": "correct-horse"}
    )
    assert response.status_code == 503


def test_idle_sessions_expire(monkeypatch, store, fake_edu):
    session = store.login("teacher@example.com", "correct-horse")
    assert store.get(session.token) is session
    session.last_used_at = time.time() - edu_auth.SESSION_IDLE_TIMEOUT_SEC - 1
    assert store.get(session.token) is None


# ---------------------------------------------------------------- students / roster


class FakeFaceDatabase:
    faces = {
        "person_a": {"metadata": {"name": "김준희", "student_id": "stu-1"}, "sample_count": 3},
        "person_b": {"metadata": {"name": "이름없음"}, "sample_count": 1},
    }


def test_students_are_read_with_the_teachers_own_token_and_joined_to_faces(client, fake_edu, monkeypatch):
    token = client.post(
        "/api/auth/login", json={"email": "teacher@example.com", "password": "correct-horse"}
    ).json()["token"]

    seen = {}

    def list_students(self, query="", status="active", max_pages=10):
        seen["token"] = self.tokens.get_access_token()
        seen["query"] = query
        return [
            {"id": "stu-2", "name": "황도현", "status": "active", "school": None},
            {"id": "stu-1", "name": "김준희", "status": "active", "school": "온빛중"},
        ]

    monkeypatch.setattr(EduApiClient, "list_students", list_students)
    server = importlib.import_module("server")
    routes = importlib.import_module("api.routes")
    server.app.dependency_overrides[routes.get_face_database] = FakeFaceDatabase

    response = client.get("/api/edu/students?q=김", headers=bearer(token))
    assert response.status_code == 200
    body = response.json()
    assert seen == {"token": "supabase-access", "query": "김"}
    assert [s["name"] for s in body["students"]] == ["김준희", "황도현"]
    assert body["students"][0]["face_registered"] is True
    assert body["students"][0]["face_id"] == "person_a"
    assert body["students"][1]["face_registered"] is False
    assert body["face_registered_count"] == 1


def test_static_operator_without_device_account_gets_actionable_503(client, monkeypatch):
    edu_api = importlib.import_module("services.edu_api")
    monkeypatch.setattr(edu_api, "_client", EduApiClient(make_settings()))
    response = client.get("/api/edu/students", headers=bearer(OPERATOR_TOKEN))
    assert response.status_code == 503
    assert "Sign in as a teacher" in response.json()["detail"]


def test_roster_marks_faces_and_check_in_state(client, fake_edu, monkeypatch):
    token = client.post(
        "/api/auth/login", json={"email": "teacher@example.com", "password": "correct-horse"}
    ).json()["token"]
    sheet = {
        "date": "2026-11-20", "weekday": 5, "expectedCount": 2, "checkedInCount": 1, "notYetCount": 1,
        "rows": [
            {"enrollmentId": "e1", "studentId": "stu-1", "name": "김준희", "subject": "AI", "teacher": "유단아",
             "startTime": "14:00", "durationMinutes": 100, "checkedInAt": "13:58:02", "source": "face"},
            {"enrollmentId": "e2", "studentId": "stu-2", "name": "황도현", "subject": "AI", "teacher": "유단아",
             "startTime": "16:00", "durationMinutes": 100, "checkedInAt": None, "source": None},
        ],
        "extras": [{"studentId": None, "name": "보강학생", "checkedInAt": "15:00:00", "source": "manual"}],
    }
    monkeypatch.setattr(EduApiClient, "get_today_attendance", lambda self, d=None: sheet)
    server = importlib.import_module("server")
    routes = importlib.import_module("api.routes")
    server.app.dependency_overrides[routes.get_face_database] = FakeFaceDatabase

    response = client.get("/api/edu/roster", headers=bearer(token))
    assert response.status_code == 200
    body = response.json()
    assert body["expected_count"] == 2 and body["checked_in_count"] == 1
    assert body["rows"][0]["face_registered"] is True and body["rows"][0]["checked_in_at"] == "13:58:02"
    assert body["rows"][1]["face_registered"] is False and body["rows"][1]["checked_in_at"] is None
    assert body["extras"][0]["name"] == "보강학생"

    today = client.get("/api/attendance/today", headers=bearer(token))
    assert today.status_code == 200
    assert [r["name"] for r in today.json()["records"]] == ["김준희", "보강학생"]
    assert today.json()["records"][0]["time"] == "13:58:02"


# ---------------------------------------------------------------- check-in


class FakeRosterClient:
    ready = True

    def __init__(self, sheet):
        self.sheet = sheet
        self.calls = 0

    def get_today_attendance(self, target_date=None):
        self.calls += 1
        return self.sheet


def test_roster_cache_dedupes_students_and_marks_local_checkins():
    sheet = {"expectedCount": 1, "checkedInCount": 0, "notYetCount": 1, "rows": [
        {"studentId": "stu-1", "name": "A", "checkedInAt": None},
        {"studentId": "stu-1", "name": "A", "checkedInAt": "10:00:00"},
    ], "extras": []}
    fake = FakeRosterClient(sheet)
    cache = RosterCache(make_settings(), client_factory=lambda: fake)
    assert cache.refresh() is True
    assert cache.is_checked_in("stu-1") is True
    assert cache.refresh() is True and fake.calls == 1  # within refresh interval

    fake.sheet = {"expectedCount": 1, "checkedInCount": 0, "notYetCount": 1,
                  "rows": [{"studentId": "stu-2", "name": "B", "checkedInAt": None}], "extras": []}
    assert cache.refresh(force=True) is True
    assert cache.is_expected("stu-2") and not cache.is_checked_in("stu-2")
    cache.mark_checked_in("stu-2", "11:00:00")
    assert cache.is_checked_in("stu-2")
    assert cache.summary()["checkedInCount"] == 1 and cache.summary()["notYetCount"] == 0


class SlowRosterClient(FakeRosterClient):
    """A roster fetch that blocks until the test releases it."""

    def __init__(self, sheet):
        super().__init__(sheet)
        self.release = threading.Event()

    def get_today_attendance(self, target_date=None):
        self.calls += 1
        assert self.release.wait(5)
        return self.sheet


ROSTER_SHEET = {"expectedCount": 1, "checkedInCount": 1, "notYetCount": 0, "rows": [
    {"studentId": "stu-1", "name": "A", "checkedInAt": "09:00:00"},
], "extras": []}


def wait_until(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_background_roster_refresh_returns_at_once_and_runs_one_fetch():
    slow = SlowRosterClient(ROSTER_SHEET)
    cache = RosterCache(make_settings(), client_factory=lambda: slow)

    started = time.monotonic()
    assert cache.refresh_in_background() is True
    assert cache.refresh_in_background() is False  # already in flight
    assert time.monotonic() - started < 0.5
    assert not cache.is_checked_in("stu-1")

    slow.release.set()
    assert wait_until(lambda: cache.is_checked_in("stu-1"))
    assert wait_until(lambda: not cache._refreshing)
    assert slow.calls == 1
    assert cache.refresh_in_background() is False  # fresh within the interval


def test_background_roster_refresh_failure_keeps_previous_roster():
    class FailingClient(FakeRosterClient):
        def get_today_attendance(self, target_date=None):
            self.calls += 1
            raise EduApiError("down")

    client = FakeRosterClient(ROSTER_SHEET)
    cache = RosterCache(make_settings(), client_factory=lambda: client)
    assert cache.refresh() is True

    failing = FailingClient(ROSTER_SHEET)
    cache._client_factory = lambda: failing
    cache._fetched_at = 0.0  # stale
    assert cache.refresh_in_background() is True
    assert wait_until(lambda: not cache._refreshing)
    assert failing.calls == 1 and cache.last_error == "roster_fetch_failed"
    assert cache.is_checked_in("stu-1")


@pytest.fixture
def checkin_env(monkeypatch):
    routes = importlib.import_module("api.routes")
    roster_module = importlib.import_module("services.roster")
    sheet = {"expectedCount": 2, "checkedInCount": 0, "notYetCount": 2, "rows": [
        {"studentId": "stu-1", "name": "김준희", "checkedInAt": None},
        {"studentId": "stu-3", "name": "이미등원", "checkedInAt": "09:00:00"},
    ], "extras": []}
    cache = RosterCache(make_settings(), client_factory=lambda: FakeRosterClient(sheet))
    monkeypatch.setattr(roster_module, "_cache", cache)

    submitted = []

    class FakeCheckIn:
        error = None

        def submit(self, **kwargs):
            submitted.append(kwargs)
            if self.error:
                raise self.error
            return CheckInResult(outcome="recorded", status_code=201, student_name="김준희")

    fake_checkin = FakeCheckIn()
    monkeypatch.setattr(routes, "get_checkin_client", lambda: fake_checkin)
    monkeypatch.setattr(routes, "get_settings", lambda: make_settings())

    class Database:
        faces = {
            "face-mapped": {"metadata": {"name": "김준희", "student_id": "stu-1"}},
            "face-unmapped": {"metadata": {"name": "미연결"}},
            "face-already": {"metadata": {"name": "이미등원", "student_id": "stu-3"}},
        }

    monkeypatch.setattr(routes, "get_face_database", lambda: Database())
    monkeypatch.setattr(routes, "_today_attendance_cache", set())
    monkeypatch.setattr(routes, "_checkin_retry_after", {})
    monkeypatch.setattr(routes, "_unmapped_faces_warned", set())
    routes._camera_stats["recent_checkins"] = []
    routes._camera_stats["today_attendance_count"] = 0
    return routes, fake_checkin, submitted, cache


def test_recognized_face_checks_in_once_by_student_id(checkin_env):
    routes, _fake, submitted, cache = checkin_env
    routes._record_attendance_if_needed("face-mapped", "김준희", 0.9)
    routes._record_attendance_if_needed("face-mapped", "김준희", 0.95)
    assert len(submitted) == 1
    assert submitted[0]["student_id"] == "stu-1"
    assert "attendance_no" not in submitted[0]
    assert cache.is_checked_in("stu-1")
    assert routes._camera_stats["today_attendance_count"] == 1
    assert routes._camera_stats["recent_checkins"][0]["outcome"] == "recorded"


def test_unmapped_face_and_already_checked_in_student_send_nothing(checkin_env):
    routes, _fake, submitted, _cache = checkin_env
    routes._record_attendance_if_needed("face-unmapped", "미연결", 0.9)
    routes._record_attendance_if_needed("face-already", "이미등원", 0.9)
    assert submitted == []
    outcomes = [e["outcome"] for e in routes._camera_stats["recent_checkins"]]
    assert outcomes == ["unmapped"]
    assert routes._camera_stats["today_attendance_count"] == 1  # roster already had stu-3


def test_failed_checkin_retries_after_cooldown_only(checkin_env, monkeypatch):
    routes, fake, submitted, _cache = checkin_env
    fake.error = CheckInError("down", status_code=503, retryable=True)
    routes._record_attendance_if_needed("face-mapped", "김준희", 0.9)
    routes._record_attendance_if_needed("face-mapped", "김준희", 0.9)
    assert len(submitted) == 1
    assert routes._camera_stats["recent_checkins"][0]["outcome"] == "failed"

    fake.error = None
    routes._checkin_retry_after["stu-1"] = 0.0  # cooldown elapsed
    routes._record_attendance_if_needed("face-mapped", "김준희", 0.9)
    assert len(submitted) == 2
    assert routes._camera_stats["recent_checkins"][0]["outcome"] == "recorded"


# ---------- 화면 "확인" 버튼으로 등록하는 출석/출근 ----------


@pytest.fixture
def confirm_env(checkin_env, monkeypatch):
    routes, fake, submitted, cache = checkin_env

    class Database:
        faces = {
            "face-mapped": {"metadata": {"name": "김준희", "student_id": "stu-1"}},
            "face-unmapped": {"metadata": {"name": "미연결"}},
            "face-teacher": {"metadata": {"name": "leehg", "role": "teacher"}},
        }

    class FakeAttendanceDB:
        def __init__(self):
            self.records = []

        def is_checked_in_today(self, face_id):
            return face_id in self.records

        def record_attendance(self, face_id, name, confidence=0.0):
            if face_id in self.records:
                return False
            self.records.append(face_id)
            return True

    local_db = FakeAttendanceDB()
    monkeypatch.setattr(routes, "get_face_database", lambda: Database())
    monkeypatch.setattr(routes, "get_attendance_db", lambda: local_db)
    monkeypatch.setattr(routes, "_today_teacher_cache", set())
    monkeypatch.setattr(routes, "_teacher_db_checked", set())
    monkeypatch.setattr(routes, "_checkin_candidate", None)
    return routes, fake, submitted, local_db


def test_recognition_only_prompts_and_confirm_records_student(confirm_env):
    routes, _fake, submitted, _db = confirm_env
    routes._note_checkin_candidate("face-mapped", "김준희", 0.9)
    prompt = routes._visible_checkin_prompt()
    assert (prompt.name, prompt.kind, prompt.status) == ("김준희", "student", "ready")
    assert submitted == []  # 인식만으로는 출석을 보내지 않는다

    result = routes.confirm_checkin(routes.CheckInConfirmRequest(face_id="face-mapped"))
    assert (result.success, result.outcome, result.kind) == (True, "recorded", "student")
    assert len(submitted) == 1 and submitted[0]["student_id"] == "stu-1"
    assert routes._visible_checkin_prompt().status == "already"


def test_teacher_confirm_clocks_in_locally_without_webhook(confirm_env):
    routes, _fake, submitted, local_db = confirm_env
    routes._note_checkin_candidate("face-teacher", "leehg", 0.9)
    prompt = routes._visible_checkin_prompt()
    assert (prompt.kind, prompt.status) == ("teacher", "ready")

    result = routes.confirm_checkin(routes.CheckInConfirmRequest(face_id="face-teacher"))
    assert (result.success, result.outcome, result.kind) == (True, "recorded", "teacher")
    assert local_db.records == ["face-teacher"] and submitted == []
    event = routes._camera_stats["recent_checkins"][0]
    assert (event["kind"], event["outcome"]) == ("teacher", "recorded")
    assert routes._visible_checkin_prompt().status == "already"

    again = routes.confirm_checkin(routes.CheckInConfirmRequest(face_id="face-teacher"))
    assert (again.success, again.outcome) == (True, "already")


def test_confirm_rejects_people_the_camera_is_not_seeing(confirm_env):
    from fastapi import HTTPException

    routes, _fake, submitted, _db = confirm_env
    with pytest.raises(HTTPException) as nobody:
        routes.confirm_checkin(routes.CheckInConfirmRequest(face_id="face-mapped"))
    assert nobody.value.status_code == 409

    routes._note_checkin_candidate("face-teacher", "leehg", 0.9)
    with pytest.raises(HTTPException) as someone_else:
        routes.confirm_checkin(routes.CheckInConfirmRequest(face_id="face-mapped"))
    assert someone_else.value.status_code == 409

    routes._note_checkin_candidate("face-mapped", "김준희", 0.9)
    routes._checkin_candidate["seen_at"] -= routes.CHECKIN_CONFIRM_WINDOW_SEC + 1
    assert routes._visible_checkin_prompt() is None
    with pytest.raises(HTTPException) as stale:
        routes.confirm_checkin(routes.CheckInConfirmRequest(face_id="face-mapped"))
    assert stale.value.status_code == 409
    assert submitted == []


def test_confirm_reports_failure_and_allows_immediate_retry(confirm_env):
    routes, fake, submitted, _db = confirm_env
    fake.error = CheckInError("down", status_code=503, retryable=True)
    routes._note_checkin_candidate("face-mapped", "김준희", 0.9)
    failed = routes.confirm_checkin(routes.CheckInConfirmRequest(face_id="face-mapped"))
    assert (failed.success, failed.outcome) == (False, "failed")

    fake.error = None
    retried = routes.confirm_checkin(routes.CheckInConfirmRequest(face_id="face-mapped"))
    assert (retried.success, retried.outcome) == (True, "recorded")
    assert len(submitted) == 2


def test_unmapped_face_gets_a_prompt_that_cannot_be_recorded(confirm_env):
    routes, _fake, submitted, local_db = confirm_env
    routes._note_checkin_candidate("face-unmapped", "미연결", 0.9)
    assert routes._visible_checkin_prompt().status == "unmapped"
    result = routes.confirm_checkin(routes.CheckInConfirmRequest(face_id="face-unmapped"))
    assert (result.success, result.outcome) == (False, "unmapped")
    assert submitted == [] and local_db.records == []


@pytest.mark.parametrize("publishable, legacy, expected", [
    ("sb_publishable_new", "legacy-anon", "sb_publishable_new"),
    ("sb_publishable_new", "", "sb_publishable_new"),
    ("", "legacy-anon", "legacy-anon"),
])
def test_publishable_key_preferred_over_legacy_anon_key(monkeypatch, publishable, legacy, expected):
    import config

    monkeypatch.setattr(config, "load_dotenv", lambda: 0)
    monkeypatch.setenv("NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY", publishable)
    monkeypatch.setenv("EDU_SUPABASE_ANON_KEY", legacy)
    # __wrapped__ bypasses the process-wide settings cache.
    assert config.get_settings.__wrapped__().supabase_publishable_key == expected


def test_nominating_a_student_does_not_wait_for_a_stale_roster(confirm_env, monkeypatch):
    routes, _fake, _submitted, _cache = confirm_env
    roster_module = importlib.import_module("services.roster")
    slow = SlowRosterClient({"expectedCount": 1, "checkedInCount": 0, "notYetCount": 1, "rows": [
        {"studentId": "stu-1", "name": "김준희", "checkedInAt": None},
    ], "extras": []})
    monkeypatch.setattr(roster_module, "_cache",
                        RosterCache(make_settings(), client_factory=lambda: slow))
    try:
        started = time.monotonic()
        routes._note_checkin_candidate("face-mapped", "김준희", 0.9)
        assert time.monotonic() - started < 0.5
        assert routes._visible_checkin_prompt().status == "ready"
        assert wait_until(lambda: slow.calls == 1)  # fetch runs in the background
    finally:
        slow.release.set()
