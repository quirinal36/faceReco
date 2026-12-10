"""
edu-manager 읽기 API 클라이언트

Bearer 토큰 인증이 필요한 `/api/v1/*` 엔드포인트를 호출합니다.
- 토큰은 Supabase password grant 로 발급 (유효기간 1시간)
- 만료 60초 전 선제 갱신, 401 응답 시 1회 refresh 후 재시도
- 네트워크 실패는 EduApiError 로 정규화 (호출측에서 degraded 처리)

토큰 출처는 두 가지입니다.
- 단말(.env) 계정: `EDU_LOGIN_EMAIL` / `EDU_LOGIN_PASSWORD` 로 발급. 카메라
  백그라운드 명단 조회처럼 로그인한 사람이 없을 때 사용합니다.
- 선생님 세션: UI 에서 이메일/비밀번호로 로그인한 사람의 토큰. 학생 목록 등
  사람이 요청하는 조회는 이 토큰으로 처리합니다 (services/edu_auth.py).
"""

import threading
import time
from typing import Any, Dict, List, Optional

import requests

from config import Settings, get_settings

# 만료 몇 초 전에 미리 갱신할지
TOKEN_REFRESH_MARGIN_SEC = 60


class EduApiError(Exception):
    """edu-manager API 호출 실패"""

    def __init__(self, message: str, status_code: Optional[int] = None,
                 code: Optional[str] = None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code


class SupabaseTokenManager:
    """Supabase Auth 토큰 발급/갱신 (스레드 안전)

    이메일/비밀번호는 최초 발급에만 쓰고, 이후에는 refresh_token 으로 갱신합니다.
    `keep_password=False` 면 로그인 성공 후 비밀번호를 메모리에서 지웁니다
    (선생님 세션용). refresh 가 실패하면 EduApiError 를 올려 재로그인을 요구합니다.
    """

    def __init__(self, settings: Settings, email: str, password: str, *,
                 keep_password: bool = True,
                 session: Optional[requests.Session] = None):
        self.settings = settings
        self._email = email
        self._password: Optional[str] = password
        self._keep_password = keep_password
        self._session = session or requests.Session()
        self._lock = threading.Lock()
        self._access_token: Optional[str] = None
        self._refresh_token: Optional[str] = None
        self._expires_at: float = 0.0
        self.user: Dict[str, Any] = {}

    # ---------- 내부 ----------

    def _token_endpoint(self, grant_type: str) -> str:
        return f"{self.settings.supabase_url}/auth/v1/token?grant_type={grant_type}"

    def _post(self, grant_type: str, body: Dict[str, Any]) -> requests.Response:
        try:
            return self._session.post(
                self._token_endpoint(grant_type),
                json=body,
                headers={
                    'apikey': self.settings.supabase_publishable_key,
                    'Content-Type': 'application/json',
                },
                timeout=self.settings.request_timeout_sec,
            )
        except requests.RequestException as exc:
            raise EduApiError(f"토큰 발급 요청 실패: {exc}") from exc

    def _store_token(self, payload: Dict[str, Any]) -> None:
        self._access_token = payload.get('access_token')
        self._refresh_token = payload.get('refresh_token') or self._refresh_token
        expires_in = payload.get('expires_in', 3600)
        try:
            expires_in = int(expires_in)
        except (TypeError, ValueError):
            expires_in = 3600
        self._expires_at = time.time() + expires_in
        user = payload.get('user')
        if isinstance(user, dict):
            self.user = user

    def _login(self) -> None:
        if not self._password:
            raise EduApiError("세션이 만료되었습니다. 다시 로그인하세요.", status_code=401)
        response = self._post('password', {'email': self._email, 'password': self._password})
        if response.status_code != 200:
            # Supabase 는 자격증명 오류를 400(invalid_grant) 으로 돌려준다.
            status = 401 if response.status_code in (400, 401, 403) else response.status_code
            raise EduApiError(f"로그인 실패 (HTTP {response.status_code})", status_code=status)
        self._store_token(response.json())
        if not self._keep_password:
            self._password = None

    def _refresh(self) -> None:
        if not self._refresh_token:
            self._login()
            return
        try:
            response = self._post('refresh_token', {'refresh_token': self._refresh_token})
        except EduApiError:
            self._login()
            return
        if response.status_code != 200:
            self._refresh_token = None
            self._login()
            return
        self._store_token(response.json())

    # ---------- 공개 ----------

    def login(self) -> Dict[str, Any]:
        """즉시 로그인해 토큰을 확보하고 Supabase user 객체를 반환"""
        with self._lock:
            self._login()
            return dict(self.user)

    def get_access_token(self, force_refresh: bool = False) -> str:
        """유효한 access token 반환 (필요 시 발급/갱신)"""
        with self._lock:
            if force_refresh:
                self._refresh()
            elif not self._access_token:
                self._login()
            elif time.time() >= self._expires_at - TOKEN_REFRESH_MARGIN_SEC:
                self._refresh()
            if not self._access_token:
                raise EduApiError("access token 을 확보하지 못했습니다.", status_code=401)
            return self._access_token

    @property
    def expires_at(self) -> float:
        return self._expires_at


class EduApiClient:
    """edu-manager 읽기 API 클라이언트 (스레드 안전)"""

    def __init__(self, settings: Optional[Settings] = None,
                 token_manager: Optional[SupabaseTokenManager] = None):
        self.settings = settings or get_settings()
        self._session = requests.Session()
        if token_manager is None:
            token_manager = SupabaseTokenManager(
                self.settings, self.settings.login_email, self.settings.login_password,
                keep_password=True, session=self._session,
            )
            self._uses_device_account = True
        else:
            self._uses_device_account = False
        self.tokens = token_manager

    @property
    def ready(self) -> bool:
        """이 클라이언트가 요청을 보낼 수 있는 설정을 갖췄는지"""
        if self._uses_device_account:
            return self.settings.read_api_ready
        return self.settings.teacher_login_ready

    # ==================== 요청 ====================

    def _request(self, method: str, path: str,
                 params: Optional[Dict[str, Any]] = None,
                 json: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """인증 헤더를 붙여 요청하고 JSON 본문을 반환 (401 시 1회 재시도)"""
        if not self.ready:
            raise EduApiError("edu-manager 읽기 API 설정이 비어 있습니다. .env 를 확인하세요.",
                              status_code=503)

        url = f"{self.settings.api_base_url}{path}"

        for attempt in (0, 1):
            token = self.tokens.get_access_token(force_refresh=(attempt == 1))
            try:
                response = self._session.request(
                    method, url,
                    params=params,
                    json=json,
                    headers={
                        'Authorization': f'Bearer {token}',
                        'X-Organization-Id': self.settings.org_id,
                        'Accept': 'application/json',
                    },
                    timeout=self.settings.request_timeout_sec,
                )
            except requests.RequestException as exc:
                raise EduApiError(f"{method} {path} 요청 실패: {exc}") from exc

            if response.status_code == 401 and attempt == 0:
                continue  # 토큰 갱신 후 1회 재시도

            if response.status_code >= 400:
                code, message = None, response.text[:200]
                try:
                    error = response.json().get('error', {})
                    code = error.get('code')
                    message = error.get('message', message)
                except ValueError:
                    pass
                raise EduApiError(
                    f"{method} {path} 실패 (HTTP {response.status_code}): {message}",
                    status_code=response.status_code,
                    code=code,
                )

            try:
                return response.json()
            except ValueError as exc:
                raise EduApiError(f"{method} {path} 응답이 JSON 이 아닙니다.") from exc

        raise EduApiError(f"{method} {path} 실패: 재시도 한도 초과", status_code=401)

    # ==================== 엔드포인트 ====================

    def get_me(self) -> Dict[str, Any]:
        """현재 로그인 사용자 (`AuthUser`: id, name, email, role, organizations)"""
        payload = self._request('GET', '/api/v1/auth/me')
        return payload.get('data', {})

    def get_today_attendance(self, target_date: Optional[str] = None) -> Dict[str, Any]:
        """
        오늘(또는 지정일) 출석 현황 조회

        Returns:
            { date, weekday, expectedCount, checkedInCount, notYetCount, rows: [...], extras: [...] }
        """
        params = {'date': target_date} if target_date else None
        payload = self._request('GET', '/api/v1/attendance/today', params=params)
        return payload.get('data', {})

    def search_students(self, query: str, page_size: int = 20) -> List[Dict[str, Any]]:
        """학생 검색 (이름 / 학교 / 원생고유번호)"""
        payload = self._request('GET', '/api/v1/students',
                                params={'q': query, 'page_size': page_size})
        return payload.get('data', [])

    def list_students(self, query: str = '', status: Optional[str] = 'active',
                      max_pages: int = 10) -> List[Dict[str, Any]]:
        """학생 전체 목록 (페이지를 끝까지 따라가며 합칩니다)"""
        students: List[Dict[str, Any]] = []
        page = 1
        while page <= max_pages:
            params: Dict[str, Any] = {'page': page, 'page_size': 200, 'sort': 'name'}
            if query:
                params['q'] = query
            if status:
                params['status'] = status
            payload = self._request('GET', '/api/v1/students', params=params)
            batch = payload.get('data', [])
            students.extend(batch)
            meta = payload.get('meta') or {}
            total = meta.get('total_count')
            if not batch or total is None or len(students) >= int(total):
                break
            page += 1
        return students

    def get_student(self, student_id: str) -> Dict[str, Any]:
        payload = self._request('GET', f'/api/v1/students/{student_id}')
        return payload.get('data', {})

    def get_monthly_enrollments(self, month: str) -> Dict[str, Any]:
        """월별 수강생 관리표 (`MonthlySheet`: month, daysInMonth, rows)"""
        payload = self._request('GET', '/api/v1/monthly-enrollments', params={'month': month})
        return payload.get('data', {})

    def get_classes(self, is_active: bool = True) -> List[Dict[str, Any]]:
        """활성 수업 목록 조회"""
        payload = self._request('GET', '/api/v1/classes',
                                params={'is_active': str(is_active).lower()})
        return payload.get('data', [])


# 모듈 레벨 싱글톤 (단말 계정)
_client: Optional[EduApiClient] = None
_client_lock = threading.Lock()


def get_edu_api_client() -> EduApiClient:
    """단말(.env) 계정으로 동작하는 EduApiClient 싱글톤 반환"""
    global _client
    if _client is None:
        with _client_lock:
            if _client is None:
                _client = EduApiClient()
    return _client
