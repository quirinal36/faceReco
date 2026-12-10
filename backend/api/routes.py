"""
FastAPI 라우트 정의

얼굴 인식 시스템 API 엔드포인트
"""

from fastapi import APIRouter, UploadFile, File, Form, HTTPException, Depends, Query
from fastapi.responses import Response, StreamingResponse
from typing import List, Optional
from pydantic import BaseModel, Field
import cv2
import numpy as np
import io
import logging
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, date, timedelta
from utils.text_utils import put_korean_text, get_text_size

# 로컬 모듈 import
import sys
import os
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from models.face_recognition import FaceRecognizer
from models.face_database import FaceDatabase
from models.attendance_db import AttendanceDB
from models.liveness import LivenessDetector, SessionStatus
from camera.camera_handler import SharedCamera
from config import get_settings
from services.checkin_client import CheckInError, get_checkin_client
from services.edu_api import EduApiClient, EduApiError, get_edu_api_client
from services.edu_auth import TeacherLoginError, get_teacher_session_store
from services.roster import get_roster_cache
from security import Principal, Role, authenticate, require_device, require_operator
from utils.upload_limits import MAX_IMAGE_BYTES


logger = logging.getLogger(__name__)
THUMBNAIL_MAX_SIZE = 256


# ==================== Pydantic 모델 ====================

class FaceRegisterRequest(BaseModel):
    """얼굴 등록 요청 모델"""
    name: str
    metadata: Optional[dict] = None


class FaceRegisterResponse(BaseModel):
    """얼굴 등록 응답 모델"""
    success: bool
    face_id: Optional[str] = None
    name: Optional[str] = None
    message: str


class EduStudent(BaseModel):
    """Edu Manager 학생 + 이 단말의 얼굴 등록 상태"""
    id: str
    name: str
    gender: Optional[str] = None
    school: Optional[str] = None
    grade: Optional[str] = None
    status: Optional[str] = None
    attendance_no: Optional[str] = None
    face_registered: bool = False
    face_id: Optional[str] = None
    sample_count: int = 0


class EduStudentListResponse(BaseModel):
    students: List[EduStudent]
    total: int
    face_registered_count: int = 0


class RosterRow(BaseModel):
    """오늘 등원 예정 한 줄 (`TodayAttendanceRow`)"""
    enrollment_id: str
    student_id: str
    name: str
    subject: str
    teacher: str
    start_time: str
    duration_minutes: int
    checked_in_at: Optional[str] = None
    source: Optional[str] = None
    face_registered: bool = False


class RosterExtra(BaseModel):
    student_id: Optional[str] = None
    name: str
    checked_in_at: str
    source: str


class RosterResponse(BaseModel):
    date: str
    weekday: int
    expected_count: int
    checked_in_count: int
    not_yet_count: int
    rows: List[RosterRow]
    extras: List[RosterExtra] = []


class TeacherLoginRequest(BaseModel):
    """선생님 로그인. 자격증명은 본문으로만 받고 로그에 남기지 않습니다."""
    email: str
    password: str


class TeacherUserInfo(BaseModel):
    id: str
    name: str
    email: str
    role: str
    organization: Optional[str] = None


class TeacherLoginResponse(BaseModel):
    token: str
    role: str
    user: TeacherUserInfo


class LogoutResponse(BaseModel):
    success: bool


class CheckInEvent(BaseModel):
    """카메라가 방금 처리한 출석 이벤트 (대시보드 표시용)"""
    student_id: str
    name: str
    outcome: str  # recorded | duplicate | already_checked_in | failed | unmapped
    at: str
    message: Optional[str] = None
    kind: str = "student"  # student | teacher


class CheckInPrompt(BaseModel):
    """카메라 앞에 선 사람에게 띄울 출석(출근) 확인 안내"""
    face_id: str
    name: str
    kind: str    # student | teacher
    status: str  # ready | already | unmapped


class CheckInConfirmRequest(BaseModel):
    face_id: str = Field(..., min_length=1, max_length=128)


class CheckInConfirmResponse(BaseModel):
    success: bool
    outcome: str  # recorded | duplicate | already | failed | unmapped
    kind: str
    name: str


class RosterSummary(BaseModel):
    date: Optional[str] = None
    expected_count: int = 0
    checked_in_count: int = 0
    not_yet_count: int = 0
    loaded: bool = False
    error: Optional[str] = None

class FaceInfo(BaseModel):
    """얼굴 정보 모델"""
    face_id: str
    name: str
    registered_at: str
    last_seen: Optional[str] = None
    recognition_count: int
    thumbnail_url: Optional[str] = None
    sample_count: int = 1  # 등록된 샘플 개수
    student_id: Optional[str] = None


class FaceListResponse(BaseModel):
    """얼굴 목록 응답 모델"""
    total: int
    faces: List[FaceInfo]


class FaceDeleteResponse(BaseModel):
    """얼굴 삭제 응답 모델"""
    success: bool
    face_id: str
    message: str


class FaceAddSampleResponse(BaseModel):
    """추가 샘플 등록 응답 모델"""
    success: bool
    face_id: str
    sample_count: int
    message: str


class FaceMergeResponse(BaseModel):
    """얼굴 통합 응답 모델"""
    success: bool
    merged_face_id: Optional[str] = None
    name: str
    merged_count: int
    message: str


class HealthResponse(BaseModel):
    """헬스체크 응답 모델"""
    status: str


class AuthInfoResponse(BaseModel):
    """현재 로컬 API 역할. 선생님 세션이면 사용자 정보도 함께."""
    role: str
    user: Optional[TeacherUserInfo] = None


class FaceMergeRequest(BaseModel):
    """얼굴 통합 요청. 이름을 URL/접근 로그에 넣지 않습니다."""
    name: str


class AttendancePersonRequest(BaseModel):
    """개인 출석 조회 요청. 개인정보를 URL에 넣지 않습니다."""
    name: str
    start_date: Optional[str] = None
    end_date: Optional[str] = None


class LivenessStatusRequest(BaseModel):
    """Liveness 상태 조회 요청. 세션 ID를 URL에 넣지 않습니다."""
    session_id: str


class RecognizedFaceInfo(BaseModel):
    """인식된 얼굴 정보 (프론트엔드 표시용)"""
    name: str
    confidence: Optional[float] = None
    age: Optional[int] = None
    gender: Optional[str] = None


class CameraStatsResponse(BaseModel):
    """카메라 통계 응답 모델"""
    faces_detected: int
    faces_recognized: int
    fps: float
    last_updated: str
    recognized_faces: List[RecognizedFaceInfo] = []
    today_attendance_count: int = 0
    recent_checkins: List[CheckInEvent] = []
    roster: RosterSummary = RosterSummary()
    checkin_prompt: Optional[CheckInPrompt] = None
    camera_connected: bool = True


# ==================== 출석 관련 모델 ====================

class AttendanceRecord(BaseModel):
    """출석 기록 모델"""
    id: str
    face_id: Optional[str] = None
    name: str
    date: str
    time: str
    confidence: Optional[float] = None
    created_at: Optional[str] = None


class AttendanceListResponse(BaseModel):
    """출석 목록 응답 모델"""
    date: Optional[str] = None
    total: int
    records: List[AttendanceRecord]


class AttendanceStatsResponse(BaseModel):
    """출석 통계 응답 모델"""
    start_date: str
    end_date: str
    total_days: int
    total_records: int
    by_person: List[dict]


class AttendanceDeleteResponse(BaseModel):
    """출석 삭제 응답 모델"""
    success: bool
    message: str


# ==================== Liveness 관련 모델 ====================

class ChallengeInfo(BaseModel):
    """챌린지 정보"""
    index: int
    target_angle: float
    status: str
    expected_yaw: float
    expected_pitch: float
    last_measured_yaw: Optional[float] = None
    last_measured_pitch: Optional[float] = None


class LivenessSessionResponse(BaseModel):
    """Liveness 세션 응답"""
    session_id: str
    status: str
    current_challenge_index: int
    total_challenges: int
    passed_count: int
    challenges: List[ChallengeInfo]
    timeout: float
    elapsed: float
    face_id: Optional[str] = None
    face_name: Optional[str] = None
    motion_score: float = 0.0
    face_id_consistent: bool = True


class LivenessCheckResponse(BaseModel):
    """Liveness 검증 결과"""
    challenge_passed: bool
    session_completed: bool
    message: str
    current_challenge_index: Optional[int] = None
    total_challenges: Optional[int] = None
    yaw_diff: Optional[float] = None
    pitch_diff: Optional[float] = None
    measured_yaw: Optional[float] = None
    measured_pitch: Optional[float] = None
    expected_yaw: Optional[float] = None
    expected_pitch: Optional[float] = None
    next_target_angle: Optional[float] = None
    error: Optional[str] = None
    face_id: Optional[str] = None
    face_name: Optional[str] = None
    face_confidence: Optional[float] = None
    motion_score: Optional[float] = None


# ==================== 의존성 ====================

# 전역 인스턴스 (싱글톤)
_face_recognizer: Optional[FaceRecognizer] = None
_face_database: Optional[FaceDatabase] = None
_camera_source: Optional[SharedCamera] = None
_camera_lock = threading.Lock()
_liveness_detector: Optional[LivenessDetector] = None

# 출석 캐시 (당일 체크인 완료된 student_id 집합. 웹훅 재전송 최소화)
_today_attendance_cache: set = set()
_cache_date: str = date.today().strftime('%Y-%m-%d')
# 실패/미매핑 학생에게 다시 시도하기까지의 대기 (student_id → 재시도 가능 시각)
_checkin_retry_after: dict = {}
# student_id 가 없는 얼굴: 하루에 한 번만 경고/이벤트를 남긴다
_unmapped_faces_warned: set = set()
CHECKIN_RETRY_COOLDOWN_SEC = 30
# 선생님 출근은 Edu Manager 에 받을 곳이 없어 단말의 로컬 출석 DB 에 남긴다.
_attendance_db: Optional[AttendanceDB] = None
_today_teacher_cache: set = set()      # 오늘 출근 등록된 선생님 face_id
_teacher_db_checked: set = set()       # 오늘 로컬 DB 를 이미 확인한 face_id
# 카메라가 가장 최근에 인식한 사람. 화면의 "확인" 버튼은 이 사람만 등록할 수 있다.
_checkin_candidate: Optional[dict] = None
CHECKIN_PROMPT_VISIBLE_SEC = 2.0       # 이 시간 안에 인식됐을 때만 안내를 띄운다
CHECKIN_CONFIRM_WINDOW_SEC = 15.0      # 마지막 인식 후 이 시간 안에만 확인을 받는다
TEACHER_ROLE = "teacher"
RECENT_CHECKIN_LIMIT = 20

# 실시간 통계 (카메라 스트림용)
_camera_stats = {
    'faces_detected': 0,
    'faces_recognized': 0,
    'fps': 0.0,
    'last_updated': datetime.now().isoformat(),
    'frame_count': 0,
    'start_time': datetime.now(),
    'recognized_faces': [],
    'today_attendance_count': 0,
    'recent_checkins': [],
}


def get_face_recognizer() -> FaceRecognizer:
    """얼굴 인식기 의존성"""
    global _face_recognizer
    if _face_recognizer is None:
        try:
            _face_recognizer = FaceRecognizer()
        except Exception as exc:
            _face_recognizer = None
            logger.exception("Face recognizer initialization failed")
            raise HTTPException(
                status_code=503,
                detail="Face recognition is unavailable. Check the backend GPU runtime log.",
            ) from exc
    return _face_recognizer


def get_face_database() -> FaceDatabase:
    """얼굴 데이터베이스 의존성"""
    global _face_database
    if _face_database is None:
        try:
            _face_database = FaceDatabase()
        except Exception as exc:
            _face_database = None
            print(f"FaceDatabase 초기화 실패: {exc}")
    return _face_database


def get_attendance_db() -> AttendanceDB:
    """로컬 출석 DB (선생님 출근 기록용) 싱글톤"""
    global _attendance_db
    if _attendance_db is None:
        _attendance_db = AttendanceDB()
    return _attendance_db


def get_camera_source() -> SharedCamera:
    """카메라 의존성: 장치를 혼자 읽는 공유 소스. 장치가 없어도 뒤에서 계속 다시 연결한다."""
    global _camera_source
    with _camera_lock:
        if _camera_source is None:
            _camera_source = SharedCamera()
        _camera_source.start()
        return _camera_source


def _stop_camera_source() -> bool:
    global _camera_source
    with _camera_lock:
        source, _camera_source = _camera_source, None
    if source is None:
        return False
    source.stop()
    return True


def get_liveness_detector() -> LivenessDetector:
    """Liveness 검출기 의존성"""
    global _liveness_detector
    if _liveness_detector is None:
        _liveness_detector = LivenessDetector(
            num_challenges=2,
            session_timeout=60.0,
            yaw_tolerance=15.0,
            pitch_tolerance=15.0,
        )
    return _liveness_detector


# ==================== 라우터 ====================

router = APIRouter(prefix="/api", tags=["face"])


def _server_error(event: str) -> HTTPException:
    """Log a non-sensitive event name and return a generic client error."""
    logger.error(event)
    return HTTPException(status_code=500, detail="Request could not be completed")


async def _read_image(file: UploadFile) -> np.ndarray:
    """Read one bounded image upload without retaining or logging its bytes."""
    contents = await file.read(MAX_IMAGE_BYTES + 1)
    if len(contents) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="Image is too large")

    image = cv2.imdecode(np.frombuffer(contents, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise HTTPException(status_code=400, detail="Invalid image")
    return image


def _extract_enrollment_sample(image: np.ndarray, recognizer: FaceRecognizer):
    """Return one embedding and a fixed-size, metadata-free face thumbnail."""
    results = recognizer.detect_and_extract(image)
    if len(results) != 1:
        return None

    result = results[0]
    x1, y1, x2, y2 = (int(value) for value in result["bbox"])
    height, width = image.shape[:2]
    x1, y1 = max(0, x1), max(0, y1)
    x2, y2 = min(width, x2), min(height, y2)
    if x2 <= x1 or y2 <= y1:
        return None

    face_crop = image[y1:y2, x1:x2].copy()
    scale = min(
        THUMBNAIL_MAX_SIZE / face_crop.shape[1],
        THUMBNAIL_MAX_SIZE / face_crop.shape[0],
        1.0,
    )
    if scale < 1.0:
        face_crop = cv2.resize(
            face_crop,
            (
                max(1, round(face_crop.shape[1] * scale)),
                max(1, round(face_crop.shape[0] * scale)),
            ),
            interpolation=cv2.INTER_AREA,
        )
    return result["embedding"], face_crop


def _edu_error(error: Exception) -> HTTPException:
    """Edu Manager 오류를 민감정보 없는 로컬 오류로 바꾼다."""
    status_code = getattr(error, "status_code", None)
    if status_code == 401:
        logger.warning("edu_manager_session_rejected")
        return HTTPException(status_code=401, detail="Edu Manager session expired. Sign in again.")
    if status_code == 403:
        logger.warning("edu_manager_forbidden")
        return HTTPException(status_code=403, detail="Edu Manager denied this request")
    if status_code == 404:
        return HTTPException(status_code=404, detail="Not found in Edu Manager")
    logger.error("edu_manager_request_failed")
    return HTTPException(status_code=503, detail="Student attendance service is unavailable")


def _edu_client_for(principal: Principal) -> EduApiClient:
    """요청한 사람의 Edu Manager 클라이언트.

    선생님 세션이면 본인 토큰으로, 고정 운영자 토큰이면 단말(.env) 계정으로 조회한다.
    """
    if principal.session_token:
        session = get_teacher_session_store().get(principal.session_token)
        if session is not None:
            return session.client
    client = get_edu_api_client()
    if not client.ready:
        raise HTTPException(
            status_code=503,
            detail="Edu Manager device account is not configured. Sign in as a teacher.",
        )
    return client


def _face_index_by_student(database: Optional[FaceDatabase]) -> dict:
    """student_id → 얼굴 레코드 (등록 여부 표시용)"""
    index: dict = {}
    if database is None or not getattr(database, "faces", None):
        return index
    for face_id, face in database.faces.items():
        sid = (face.get("metadata") or {}).get("student_id")
        if sid and sid not in index:
            index[sid] = {"face_id": face_id, "sample_count": face.get("sample_count", 1)}
    return index


def _monthly_enrollments(client: EduApiClient, month: str) -> list[dict]:
    try:
        data = client.get_monthly_enrollments(month)
    except EduApiError as error:
        raise _edu_error(error)
    rows = data.get("rows", [])
    if not isinstance(rows, list):
        raise _edu_error(EduApiError("invalid rows"))
    return rows


def _validate_date(value: str) -> str:
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid date")
    return value


def _roster_response(sheet: dict, database: Optional[FaceDatabase]) -> RosterResponse:
    faces = _face_index_by_student(database)
    rows = []
    for row in sheet.get("rows") or []:
        sid = str(row.get("studentId") or "")
        rows.append(RosterRow(
            enrollment_id=str(row.get("enrollmentId") or ""),
            student_id=sid,
            name=str(row.get("name") or ""),
            subject=str(row.get("subject") or ""),
            teacher=str(row.get("teacher") or ""),
            start_time=str(row.get("startTime") or ""),
            duration_minutes=int(row.get("durationMinutes") or 0),
            checked_in_at=row.get("checkedInAt"),
            source=row.get("source"),
            face_registered=sid in faces,
        ))
    extras = [
        RosterExtra(
            student_id=extra.get("studentId"),
            name=str(extra.get("name") or ""),
            checked_in_at=str(extra.get("checkedInAt") or ""),
            source=str(extra.get("source") or ""),
        )
        for extra in sheet.get("extras") or []
    ]
    return RosterResponse(
        date=str(sheet.get("date") or ""),
        weekday=int(sheet.get("weekday") or 0),
        expected_count=int(sheet.get("expectedCount") or 0),
        checked_in_count=int(sheet.get("checkedInCount") or 0),
        not_yet_count=int(sheet.get("notYetCount") or 0),
        rows=rows,
        extras=extras,
    )


def _external_attendance_for_date(client: EduApiClient, target_date: str) -> list[AttendanceRecord]:
    """하루 출석: 등원 시각이 있는 `attendance/today` 행만 기록으로 바꾼다."""
    _validate_date(target_date)
    try:
        sheet = client.get_today_attendance(target_date)
    except EduApiError as error:
        raise _edu_error(error)
    records: list[AttendanceRecord] = []
    seen: set = set()
    for row in sheet.get("rows") or []:
        checked_in_at = row.get("checkedInAt")
        sid = row.get("studentId")
        if not checked_in_at or sid in seen:
            continue
        seen.add(sid)
        records.append(AttendanceRecord(
            id=f"{row.get('enrollmentId')}:{target_date}",
            name=str(row.get("name", "")),
            date=target_date,
            time=str(checked_in_at),
            created_at=row.get("source"),
        ))
    for extra in sheet.get("extras") or []:
        records.append(AttendanceRecord(
            id=f"extra:{extra.get('studentId') or extra.get('name')}:{target_date}",
            name=str(extra.get("name", "")),
            date=target_date,
            time=str(extra.get("checkedInAt") or ""),
            created_at=extra.get("source"),
        ))
    records.sort(key=lambda record: record.time)
    return records


def _external_attendance_for_range(client: EduApiClient, start_date: str, end_date: str) -> list[AttendanceRecord]:
    """Read the requested calendar interval from each relevant Edu Manager month."""
    try:
        start = datetime.strptime(start_date, "%Y-%m-%d").date()
        end = datetime.strptime(end_date, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid date")
    if end < start or (end - start).days > 366:
        raise HTTPException(status_code=400, detail="Invalid attendance date range")

    records: list[AttendanceRecord] = []
    rows_by_month: dict[str, list[dict]] = {}
    current = start
    while current <= end:
        month = current.strftime("%Y-%m")
        rows = rows_by_month.get(month)
        if rows is None:
            rows = _monthly_enrollments(client, month)
            rows_by_month[month] = rows
        day = str(current.day)
        for row in rows:
            if (row.get("attendance") or {}).get(day):
                records.append(AttendanceRecord(
                    id=f"{row.get('id')}:{current.isoformat()}",
                    name=str(row.get("name", "")),
                    date=current.isoformat(),
                    time="-",
                ))
        current += timedelta(days=1)
    return records


# ==================== 헬스체크 ====================

@router.get("/health", response_model=HealthResponse)
async def health_check():
    """
    API 헬스체크 엔드포인트

    민감한 모델/데이터베이스 정보 없이 프로세스 상태만 반환합니다.
    """
    return HealthResponse(status="healthy")


@router.post("/auth/login", response_model=TeacherLoginResponse)
async def teacher_login(request: TeacherLoginRequest):
    """선생님 로그인: Edu Manager 자격증명 → 로컬 세션 토큰 (운영자 권한)."""
    try:
        session = get_teacher_session_store().login(request.email, request.password)
    except TeacherLoginError as error:
        raise HTTPException(status_code=error.status_code, detail=str(error))
    return TeacherLoginResponse(
        token=session.token,
        role=Role.OPERATOR.value,
        user=TeacherUserInfo(**session.user.to_dict()),
    )


@router.post("/auth/logout", response_model=LogoutResponse)
async def teacher_logout(principal: Principal = Depends(authenticate)):
    """로컬 세션 폐기. 고정 토큰은 폐기할 것이 없으므로 그대로 성공."""
    if principal.session_token:
        get_teacher_session_store().logout(principal.session_token)
    return LogoutResponse(success=True)


@router.get("/auth/whoami", response_model=AuthInfoResponse, response_model_exclude_none=True)
async def auth_whoami(principal: Principal = Depends(authenticate)):
    """Validate a runtime credential and return its local role (and teacher, if any)."""
    user = None
    if principal.session_token:
        session = get_teacher_session_store().get(principal.session_token)
        if session is not None:
            user = TeacherUserInfo(**session.user.to_dict())
    return AuthInfoResponse(role=principal.role.value, user=user)


@router.get("/edu/students", response_model=EduStudentListResponse)
async def list_edu_students(
    q: str = Query("", max_length=100),
    status: str = Query("active", pattern=r"^(active|paused|withdrawn|all)$"),
    principal: Principal = Depends(require_operator),
    database: FaceDatabase = Depends(get_face_database),
):
    """Edu Manager 학생 목록 + 이 단말의 얼굴 등록 여부."""
    client = _edu_client_for(principal)
    try:
        students = client.list_students(query=q.strip(), status=None if status == "all" else status)
    except EduApiError as error:
        raise _edu_error(error)
    faces = _face_index_by_student(database)
    items = []
    for student in students:
        sid = str(student.get("id") or "")
        face = faces.get(sid)
        items.append(EduStudent(
            id=sid,
            name=str(student.get("name") or ""),
            gender=student.get("gender"),
            school=student.get("school"),
            grade=student.get("grade"),
            status=student.get("status"),
            attendance_no=student.get("attendance_no"),
            face_registered=face is not None,
            face_id=face["face_id"] if face else None,
            sample_count=face["sample_count"] if face else 0,
        ))
    items.sort(key=lambda item: item.name)
    return EduStudentListResponse(
        students=items,
        total=len(items),
        face_registered_count=sum(1 for item in items if item.face_registered),
    )


@router.get("/edu/roster", response_model=RosterResponse)
async def get_edu_roster(
    date_: Optional[str] = Query(None, alias="date", pattern=r"^\d{4}-\d{2}-\d{2}$"),
    principal: Principal = Depends(require_operator),
    database: FaceDatabase = Depends(get_face_database),
):
    """오늘(또는 지정일) 등원 예정 명단과 등원 현황."""
    client = _edu_client_for(principal)
    try:
        sheet = client.get_today_attendance(date_)
    except EduApiError as error:
        raise _edu_error(error)
    return _roster_response(sheet, database)


# ==================== 얼굴 등록 ====================

@router.post(
    "/face/register",
    response_model=FaceRegisterResponse,
)
async def register_face(
    student_id: str = Form(..., min_length=1, max_length=64),
    file: UploadFile = File(...),
    principal: Principal = Depends(require_operator),
    recognizer: FaceRecognizer = Depends(get_face_recognizer),
    database: FaceDatabase = Depends(get_face_database)
):
    """
    얼굴 등록 엔드포인트

    학생은 Edu Manager 의 `student_id` 로만 지정합니다. 이름은 서버가 Edu Manager
    에서 조회해 채우므로 단말에 입력한 이름과 학생이 어긋날 수 없습니다.
    이미 같은 학생의 얼굴이 있으면 샘플로 추가합니다.
    """
    try:
        student_id = student_id.strip()
        if not student_id or any(ch in student_id for ch in "/\\ \t\r\n"):
            raise HTTPException(status_code=400, detail="Invalid student assignment")
        client = _edu_client_for(principal)
        try:
            student = client.get_student(student_id)
        except EduApiError as error:
            raise _edu_error(error)
        normalized_name = str(student.get("name") or "").strip()
        if not normalized_name or student.get("id") != student_id:
            raise HTTPException(status_code=400, detail="Student and enrollment do not match")
        if student.get("status") == "withdrawn":
            raise HTTPException(status_code=400, detail="Withdrawn students cannot be enrolled")

        image = await _read_image(file)
        enrollment_sample = _extract_enrollment_sample(image, recognizer)
        if enrollment_sample is None:
            return FaceRegisterResponse(
                success=False,
                message="Exactly one face must be visible in the image."
            )
        embedding, thumbnail = enrollment_sample

        # 같은 학생이 이미 있는지 확인 (student_id 기준)
        existing_face_id = _face_index_by_student(database).get(student_id, {}).get("face_id")

        if existing_face_id:
            success = database.add_face_sample(existing_face_id, embedding)
            if success:
                return FaceRegisterResponse(
                    success=True,
                    face_id=existing_face_id,
                    name=normalized_name,
                    message="A new biometric sample was added."
                )
            return FaceRegisterResponse(
                success=False,
                message="샘플 추가 중 오류가 발생했습니다."
            )

        face_id = f"person_{uuid.uuid4().hex}"
        metadata = {
            'name': normalized_name,
            'registered_at': datetime.now().isoformat(),
            'source': 'api',
            'student_id': student_id,
        }
        success = database.register_face(face_id, embedding, metadata, thumbnail)
        if success:
            return FaceRegisterResponse(
                success=True,
                face_id=face_id,
                name=normalized_name,
                message="Face registration completed."
            )
        return FaceRegisterResponse(
            success=False,
            message="얼굴 등록 중 오류가 발생했습니다."
        )

    except HTTPException:
        raise
    except Exception:
        raise _server_error("face_registration_failed")


# ==================== 추가 샘플 등록 ====================

@router.post(
    "/face/{face_id}/add-sample",
    response_model=FaceAddSampleResponse,
    dependencies=[Depends(require_operator)],
)
async def add_face_sample(
    face_id: str,
    file: UploadFile = File(...),
    recognizer: FaceRecognizer = Depends(get_face_recognizer),
    database: FaceDatabase = Depends(get_face_database)
):
    """
    기존 얼굴에 추가 샘플 등록 (같은 사람의 다른 사진)

    Args:
        face_id: 기존 얼굴 ID
        file: 추가할 얼굴 이미지 파일

    Returns:
        등록 결과
    """
    try:
        # 얼굴 ID 존재 여부 확인
        if face_id not in database.faces:
            raise HTTPException(status_code=404, detail=f"얼굴 ID '{face_id}'를 찾을 수 없습니다.")

        image = await _read_image(file)
        enrollment_sample = _extract_enrollment_sample(image, recognizer)
        if enrollment_sample is None:
            return FaceAddSampleResponse(
                success=False,
                face_id=face_id,
                sample_count=database.faces[face_id].get('sample_count', 1),
                message="Exactly one face must be visible in the image."
            )
        embedding, _ = enrollment_sample

        # 추가 샘플 등록
        success = database.add_face_sample(face_id, embedding)

        if success:
            face_data = database.faces[face_id]
            sample_count = face_data.get('sample_count', 1)
            name = face_data.get('name', face_id)

            return FaceAddSampleResponse(
                success=True,
                face_id=face_id,
                sample_count=sample_count,
                message="A new biometric sample was added."
            )
        else:
            raise HTTPException(status_code=500, detail="샘플 추가 중 오류가 발생했습니다.")

    except HTTPException:
        raise
    except Exception:
        raise _server_error("face_sample_add_failed")


# ==================== 얼굴 목록 조회 ====================

@router.get(
    "/faces/list",
    response_model=FaceListResponse,
    dependencies=[Depends(require_operator)],
)
async def list_faces(
    database: FaceDatabase = Depends(get_face_database)
):
    """
    등록된 모든 얼굴 목록 조회

    Returns:
        등록된 얼굴 정보 리스트
    """
    try:
        all_faces = database.get_all_faces()

        face_list = []
        for face_data in all_faces:
            thumbnail_url = None
            if database.get_thumbnail_path(face_data['face_id']) is not None:
                thumbnail_url = f"/api/faces/{face_data['face_id']}/thumbnail"

            face_info = FaceInfo(
                face_id=face_data['face_id'],
                name=face_data['name'],
                registered_at=face_data['registered_at'],
                last_seen=face_data.get('last_seen'),
                recognition_count=face_data.get('recognition_count', 0),
                thumbnail_url=thumbnail_url,
                sample_count=face_data.get('sample_count', 1),
                student_id=(face_data.get('metadata') or {}).get('student_id'),
            )
            face_list.append(face_info)

        return FaceListResponse(
            total=len(face_list),
            faces=face_list
        )

    except Exception:
        raise _server_error("face_list_failed")


@router.get(
    "/faces/{face_id}/thumbnail",
    dependencies=[Depends(require_operator)],
)
async def get_face_thumbnail(
    face_id: str,
    database: FaceDatabase = Depends(get_face_database),
):
    """Return a re-encoded, bounded thumbnail without exposing storage paths."""
    image_path = database.get_thumbnail_path(face_id)
    if image_path is None:
        raise HTTPException(status_code=404, detail="Thumbnail not found")

    image = cv2.imread(image_path, cv2.IMREAD_COLOR)
    if image is None:
        raise HTTPException(status_code=404, detail="Thumbnail not found")

    height, width = image.shape[:2]
    scale = min(THUMBNAIL_MAX_SIZE / width, THUMBNAIL_MAX_SIZE / height, 1.0)
    if scale < 1.0:
        image = cv2.resize(
            image,
            (max(1, round(width * scale)), max(1, round(height * scale))),
            interpolation=cv2.INTER_AREA,
        )

    encoded, buffer = cv2.imencode(
        ".jpg", image, [int(cv2.IMWRITE_JPEG_QUALITY), 80]
    )
    if not encoded:
        raise _server_error("thumbnail_encoding_failed")

    return Response(
        content=buffer.tobytes(),
        media_type="image/jpeg",
        headers={
            "Cache-Control": "private, no-store",
            "Pragma": "no-cache",
            "X-Content-Type-Options": "nosniff",
            "Cross-Origin-Resource-Policy": "same-origin",
        },
    )


# ==================== 얼굴 삭제 ====================

@router.delete(
    "/face/{face_id}",
    response_model=FaceDeleteResponse,
    dependencies=[Depends(require_operator)],
)
async def delete_face(
    face_id: str,
    database: FaceDatabase = Depends(get_face_database)
):
    """
    등록된 얼굴 삭제

    Args:
        face_id: 삭제할 얼굴 ID

    Returns:
        삭제 결과
    """
    try:
        if face_id not in database.faces:
            raise HTTPException(status_code=404, detail="Face not found")

        success = database.remove_face(face_id)

        if success:
            return FaceDeleteResponse(
                success=True,
                face_id=face_id,
                message="Face data was deleted."
            )
        else:
            raise _server_error("face_deletion_failed")

    except HTTPException:
        raise
    except Exception:
        raise _server_error("face_deletion_failed")


# ==================== 얼굴 통합 ====================

@router.post(
    "/faces/merge",
    response_model=FaceMergeResponse,
    dependencies=[Depends(require_operator)],
)
async def merge_faces(
    request: FaceMergeRequest,
    database: FaceDatabase = Depends(get_face_database)
):
    """
    같은 이름을 가진 모든 얼굴을 하나로 통합

    Args:
        name: 통합할 이름

    Returns:
        통합 결과
    """
    try:
        name = request.name.strip()
        if not name or len(name) > 100:
            raise HTTPException(status_code=400, detail="Invalid name")

        # 같은 이름을 가진 얼굴 개수 확인
        matching_faces = [
            face_id for face_id, face_data in database.faces.items()
            if face_data.get('name') == name
        ]

        if len(matching_faces) <= 1:
            return FaceMergeResponse(
                success=False,
                name=name,
                merged_count=len(matching_faces),
                message=f"'{name}' 이름을 가진 얼굴이 {len(matching_faces)}개입니다. 통합할 필요가 없습니다."
            )

        # 통합 수행
        merged_face_id = database.merge_faces_by_name(name)

        if merged_face_id:
            return FaceMergeResponse(
                success=True,
                merged_face_id=merged_face_id,
                name=name,
                merged_count=len(matching_faces),
                message=f"'{name}' 이름을 가진 {len(matching_faces)}개의 얼굴이 '{merged_face_id}'로 통합되었습니다."
            )
        else:
            raise HTTPException(status_code=500, detail="얼굴 통합 중 오류가 발생했습니다.")

    except HTTPException:
        raise
    except Exception:
        raise _server_error("face_merge_failed")


# ==================== 실시간 비디오 스트리밍 ====================

def _push_checkin_event(student_id: str, name: str, outcome: str, message: Optional[str] = None,
                        kind: str = "student") -> None:
    events = _camera_stats.setdefault('recent_checkins', [])
    events.insert(0, {
        'student_id': student_id,
        'name': name,
        'outcome': outcome,
        'at': datetime.now().strftime('%H:%M:%S'),
        'message': message,
        'kind': kind,
    })
    del events[RECENT_CHECKIN_LIMIT:]


def _reset_daily_cache_if_needed(today: str) -> None:
    global _today_attendance_cache, _cache_date
    if _cache_date != today:
        _today_attendance_cache = set()
        _checkin_retry_after.clear()
        _unmapped_faces_warned.clear()
        _today_teacher_cache.clear()
        _teacher_db_checked.clear()
        _cache_date = today
        _camera_stats['today_attendance_count'] = 0
        _camera_stats['recent_checkins'] = []


def _record_attendance_if_needed(face_id: str, name: str, confidence: float,
                                 force: bool = False) -> str:
    """
    출석 기록 처리: 얼굴 → student_id → Edu Manager 체크인 웹훅

    - 당일 이미 체크인한 학생은 메모리 캐시로 건너뜁니다.
    - 오늘 명단(roster)에 이미 등원 처리돼 있으면 웹훅을 보내지 않습니다.
    - 실패하면 CHECKIN_RETRY_COOLDOWN_SEC 뒤에 다시 시도합니다. 사람이 직접
      "확인"을 누른 경우(force)에는 대기 없이 바로 다시 보냅니다.
    - 서버의 idempotency_key(단말+학생+날짜)가 최종 중복 방어입니다.

    Returns:
        recorded | duplicate | already | failed | unmapped | cooldown
    """
    today = date.today().strftime('%Y-%m-%d')
    _reset_daily_cache_if_needed(today)

    database = get_face_database()
    face = database.faces.get(face_id, {}) if database is not None else {}
    student_id = (face.get("metadata") or {}).get("student_id")
    if not student_id:
        _warn_unmapped_face(face_id, name)
        return "unmapped"

    if student_id in _today_attendance_cache:
        return "already"
    now = time.monotonic()
    if not force and _checkin_retry_after.get(student_id, 0.0) > now:
        return "cooldown"

    roster = get_roster_cache()
    roster.refresh()
    if roster.is_checked_in(student_id):
        _today_attendance_cache.add(student_id)
        _camera_stats['today_attendance_count'] = len(_today_attendance_cache)
        return "already"

    settings = get_settings()
    if not settings.checkin_ready:
        _checkin_retry_after[student_id] = now + CHECKIN_RETRY_COOLDOWN_SEC
        logger.warning("checkin_not_configured")
        _push_checkin_event(student_id, name, "failed", "Check-in is not configured on this device")
        return "failed"

    try:
        result = get_checkin_client().submit(student_id=student_id, checked_in_on=today)
    except CheckInError as error:
        _checkin_retry_after[student_id] = now + CHECKIN_RETRY_COOLDOWN_SEC
        logger.error("edu_manager_checkin_failed code=%s", error.code or error.status_code)
        if error.code == "UNKNOWN_STUDENT":
            _push_checkin_event(student_id, name, "failed", "Edu Manager does not know this student")
        else:
            _push_checkin_event(student_id, name, "failed", "Check-in could not be sent")
        return "failed"

    _today_attendance_cache.add(student_id)
    _camera_stats['today_attendance_count'] = len(_today_attendance_cache)
    roster.mark_checked_in(student_id, datetime.now().strftime('%H:%M:%S'))
    _push_checkin_event(student_id, result.student_name or name, result.outcome)
    logger.info("edu_manager_checkin_%s", result.outcome)
    return result.outcome if result.outcome in ("recorded", "duplicate") else "recorded"


def _warn_unmapped_face(face_id: str, name: str) -> None:
    """student_id 가 없는 얼굴은 하루에 한 번만 경고/이벤트를 남긴다."""
    if face_id not in _unmapped_faces_warned:
        logger.warning("attendance_student_mapping_missing")
        _unmapped_faces_warned.add(face_id)
        _push_checkin_event("", name, "unmapped", "No Edu Manager student is linked to this face")


def _face_metadata(face_id: str) -> dict:
    database = get_face_database()
    face = database.faces.get(face_id, {}) if database is not None else {}
    return face.get("metadata") or {}


def _is_teacher(metadata: dict) -> bool:
    return metadata.get("role") == TEACHER_ROLE


def _note_checkin_candidate(face_id: str, name: str, confidence: float) -> None:
    """카메라가 인식한 사람을 확인 대기 후보로 올린다 (출석은 아직 기록하지 않는다)."""
    global _checkin_candidate
    _reset_daily_cache_if_needed(date.today().strftime('%Y-%m-%d'))
    metadata = _face_metadata(face_id)
    try:
        if _is_teacher(metadata):
            if face_id not in _teacher_db_checked:
                if get_attendance_db().is_checked_in_today(face_id):
                    _today_teacher_cache.add(face_id)
                _teacher_db_checked.add(face_id)
        elif metadata.get("student_id"):
            # 주기가 지났을 때만 다시 읽는다. 다른 경로로 이미 등원한 학생을 걸러낸다.
            # 추론 스레드에서 불리므로 네트워크를 기다리지 않는다. 확인 버튼을
            # 누를 때는 _record_attendance_if_needed 가 동기로 다시 확인한다.
            get_roster_cache().refresh_in_background()
        else:
            _warn_unmapped_face(face_id, name)
    except Exception:
        logger.warning("checkin_candidate_precheck_failed")
    _checkin_candidate = {
        'face_id': face_id,
        'name': name,
        'confidence': confidence,
        'seen_at': time.monotonic(),
    }


def _checkin_prompt(candidate: dict) -> CheckInPrompt:
    """후보의 현재 상태. 네트워크를 쓰지 않으므로 stats 폴링에서 불러도 된다."""
    face_id = candidate['face_id']
    metadata = _face_metadata(face_id)
    if _is_teacher(metadata):
        kind = "teacher"
        status = "already" if face_id in _today_teacher_cache else "ready"
    else:
        kind = "student"
        student_id = metadata.get("student_id")
        if not student_id:
            status = "unmapped"
        elif student_id in _today_attendance_cache or get_roster_cache().is_checked_in(student_id):
            status = "already"
        else:
            status = "ready"
    return CheckInPrompt(face_id=face_id, name=candidate['name'], kind=kind, status=status)


def _record_teacher_clock_in(face_id: str, name: str, confidence: float) -> str:
    """선생님 출근을 로컬 출석 DB 에 기록한다. recorded | already | failed"""
    try:
        newly_recorded = get_attendance_db().record_attendance(face_id, name, confidence)
    except Exception:
        logger.error("teacher_clock_in_failed")
        _push_checkin_event("", name, "failed", "Clock-in could not be saved", kind="teacher")
        return "failed"
    _today_teacher_cache.add(face_id)
    _teacher_db_checked.add(face_id)
    if newly_recorded:
        _push_checkin_event("", name, "recorded", kind="teacher")
        logger.info("teacher_clock_in_recorded")
        return "recorded"
    return "already"


def _format_age_gender(age, gender) -> str:
    """나이와 성별 정보를 표시 문자열로 변환"""
    if age is None and gender is None:
        return ""
    parts = []
    if gender is not None:
        parts.append("남성" if gender == 1 else "여성")
    if age is not None:
        parts.append(f"{age}세")
    return ", ".join(parts)


def _analyze_camera_frame(recognizer, database, frame):
    results = recognizer.detect_and_extract(frame)
    # 통계 업데이트
    overlays = []
    recognized_count = 0
    current_faces = []

    candidate = None  # (bbox 면적, face_id, name, confidence): 가장 가까이 선 사람

    for face_result in results:
        bbox = face_result['bbox']
        embedding = face_result['embedding']
        age = face_result.get('age')
        gender = face_result.get('gender')
        x1, y1, x2, y2 = bbox

        # 데이터베이스에서 매칭
        match = database.recognize_face(embedding)

        if match:
            recognized_count += 1
            face_id, confidence = match
            face_data = database.faces.get(face_id)
            name = face_data['metadata'].get('name', 'Unknown') if face_data else 'Unknown'

            # 출석은 화면에서 본인이 "확인"을 눌러야 기록한다. 여기서는 후보만 고른다.
            area = max(0, x2 - x1) * max(0, y2 - y1)
            if candidate is None or area > candidate[0]:
                candidate = (area, face_id, name, confidence)

            # 녹색 박스 (인식됨)
            color = (0, 255, 0)
            label = f"{name} ({confidence:.2f})"
        else:
            # 빨간색 박스 (미등록)
            color = (0, 0, 255)
            label = "Unknown"
            name = "Unknown"
            confidence = None

        # 프론트엔드 표시용 얼굴 정보 수집
        gender_str = None
        if gender is not None:
            gender_str = "남성" if gender == 1 else "여성"
        current_faces.append({
            'name': name,
            'confidence': round(confidence, 2) if confidence is not None else None,
            'age': int(age) if age is not None else None,
            'gender': gender_str,
        })

        overlays.append((bbox, color, label))
    if candidate is not None:
        _note_checkin_candidate(candidate[1], candidate[2], candidate[3])
    return overlays, current_faces, recognized_count


_PLACEHOLDER_JPEG: Optional[bytes] = None


def _placeholder_frame() -> bytes:
    """카메라가 끊긴 동안 보내는 안내 프레임 (한 번만 만든다)."""
    global _PLACEHOLDER_JPEG
    if _PLACEHOLDER_JPEG is None:
        image = np.full((480, 640, 3), 32, dtype=np.uint8)
        text = "카메라 연결 대기 중..."
        text_w, text_h = get_text_size(text, 28)
        put_korean_text(image, text, ((640 - text_w) // 2, (480 - text_h) // 2),
                        font_size=28, color=(255, 255, 255))
        ok, buffer = cv2.imencode('.jpg', image, [cv2.IMWRITE_JPEG_QUALITY, 80])
        _PLACEHOLDER_JPEG = buffer.tobytes() if ok else b''
    return b'--frame\r\nContent-Type: image/jpeg\r\n\r\n' + _PLACEHOLDER_JPEG + b'\r\n'


def generate_frames(
    recognizer: FaceRecognizer,
    database: FaceDatabase,
    camera
):
    """Send live frames while one background inference processes a copied frame.

    No inference queue: when busy, skip analysis of incoming frames. Old boxes
    expire to avoid labelling a different person after somebody moves away.
    """
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='face-stream')
    pending = None
    overlays = []
    sampled_at = 0.0
    overlay_sampled_at = 0.0
    window_start = time.monotonic()
    frame_count = 0
    try:
        while True:
            ret, frame = camera.read_frame()
            if not ret:
                # 공유 소스가 살아 있으면 장치만 잠시 끊긴 것: 스트림을 유지하고
                # "연결 대기" 화면을 보내 클라이언트가 멈춘 화면을 보지 않게 한다.
                if not getattr(camera, 'active', False):
                    break
                overlays = []
                _camera_stats.update(fps=0.0, faces_detected=0, faces_recognized=0,
                                     recognized_faces=[],
                                     last_updated=datetime.now().isoformat())
                yield _placeholder_frame()
                continue
            frame = frame.copy()  # 공유 프레임은 읽기 전용, 그리기는 사본에
            now = time.monotonic()
            if pending is not None and pending.done():
                try:
                    overlays, faces, recognized_count = pending.result()
                    overlay_sampled_at = sampled_at
                    _camera_stats.update(
                        faces_detected=len(faces), faces_recognized=recognized_count,
                        recognized_faces=faces,
                    )
                except Exception as exc:
                    overlays = []
                    _camera_stats.update(faces_detected=0, faces_recognized=0,
                                         recognized_faces=[])
                    print(f'Camera recognition failed: {exc}')
                pending = None
            if pending is None:
                sampled_at = now
                pending = executor.submit(_analyze_camera_frame, recognizer,
                                          database, frame.copy())

            if now - overlay_sampled_at <= 1.0:
                for bbox, color, label in overlays:
                    x1, y1, x2, y2 = bbox
                    cv2.rectangle(frame, (x1, y1), (x2, y2), color, 2)
                    text_w, text_h = get_text_size(label, 20)
                    cv2.rectangle(frame, (x1, y1 - text_h - 10),
                                  (x1 + text_w + 4, y1), color, -1)
                    put_korean_text(frame, label, (x1 + 2, y1 - text_h - 6),
                                    font_size=20, color=(255, 255, 255))

            ret, buffer = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
            if not ret:
                continue
            frame_count += 1
            elapsed = time.monotonic() - window_start
            if elapsed >= 1.0:
                _camera_stats['fps'] = frame_count / elapsed
                window_start = time.monotonic()
                frame_count = 0
            _camera_stats['last_updated'] = datetime.now().isoformat()
            yield (b'--frame\r\nContent-Type: image/jpeg\r\n\r\n'
                   + buffer.tobytes() + b'\r\n')
    finally:
        executor.shutdown(wait=False, cancel_futures=True)


@router.get(
    "/camera/stream",
    dependencies=[Depends(require_operator)],
)
async def video_stream(
    recognizer: FaceRecognizer = Depends(get_face_recognizer),
    database: FaceDatabase = Depends(get_face_database),
    camera: SharedCamera = Depends(get_camera_source)
):
    """
    실시간 비디오 스트림 엔드포인트

    MJPEG 형식으로 실시간 얼굴 인식 비디오를 스트리밍합니다.

    Usage:
        HTML에서 <img src="/api/camera/stream">로 사용
    """
    return StreamingResponse(
        generate_frames(recognizer, database, camera.reader()),
        media_type="multipart/x-mixed-replace; boundary=frame"
    )


@router.get(
    "/camera/stats",
    response_model=CameraStatsResponse,
    dependencies=[Depends(require_operator)],
)
async def get_camera_stats():
    """
    실시간 카메라 통계 조회

    Returns:
        현재 프레임의 얼굴 감지/인식 통계 및 FPS
    """
    global _camera_stats

    return CameraStatsResponse(
        faces_detected=_camera_stats['faces_detected'],
        faces_recognized=_camera_stats['faces_recognized'],
        fps=round(_camera_stats['fps'], 1),
        last_updated=_camera_stats['last_updated'],
        recognized_faces=[
            RecognizedFaceInfo(**f) for f in _camera_stats.get('recognized_faces', [])
        ],
        today_attendance_count=_camera_stats.get('today_attendance_count', 0),
        recent_checkins=[CheckInEvent(**e) for e in _camera_stats.get('recent_checkins', [])],
        roster=_roster_summary(),
        checkin_prompt=_visible_checkin_prompt(),
        camera_connected=_camera_source is not None and _camera_source.is_connected,
    )


def _visible_checkin_prompt() -> Optional[CheckInPrompt]:
    candidate = _checkin_candidate
    if candidate is None or time.monotonic() - candidate['seen_at'] > CHECKIN_PROMPT_VISIBLE_SEC:
        return None
    return _checkin_prompt(candidate)


@router.post(
    "/checkin/confirm",
    response_model=CheckInConfirmResponse,
    dependencies=[Depends(require_operator)],
)
def confirm_checkin(request: CheckInConfirmRequest):
    """
    화면의 "확인" 버튼: 방금 카메라가 인식한 사람의 출석(선생님은 출근)을 등록한다.

    카메라가 CHECKIN_CONFIRM_WINDOW_SEC 안에 인식한 바로 그 얼굴만 받는다.
    따라서 이 엔드포인트만으로는 카메라 앞에 없는 사람을 출석시킬 수 없다.
    """
    candidate = _checkin_candidate
    if (
        candidate is None
        or candidate['face_id'] != request.face_id
        or time.monotonic() - candidate['seen_at'] > CHECKIN_CONFIRM_WINDOW_SEC
    ):
        raise HTTPException(status_code=409, detail="This person is no longer in front of the camera")

    face_id, name, confidence = candidate['face_id'], candidate['name'], candidate['confidence']
    if _is_teacher(_face_metadata(face_id)):
        kind = "teacher"
        outcome = _record_teacher_clock_in(face_id, name, confidence)
    else:
        kind = "student"
        outcome = _record_attendance_if_needed(face_id, name, confidence, force=True)
    return CheckInConfirmResponse(
        success=outcome in ("recorded", "duplicate", "already"),
        outcome=outcome,
        kind=kind,
        name=name,
    )


def _roster_summary() -> RosterSummary:
    summary = get_roster_cache().summary()
    return RosterSummary(
        date=summary.get("date"),
        expected_count=int(summary.get("expectedCount") or 0),
        checked_in_count=int(summary.get("checkedInCount") or 0),
        not_yet_count=int(summary.get("notYetCount") or 0),
        loaded=bool(summary.get("loaded")),
        error=summary.get("error"),
    )


# ==================== 카메라 제어 ====================

@router.post("/camera/release", dependencies=[Depends(require_operator)])
def release_camera():
    """
    카메라 리소스 해제

    얼굴 등록 페이지에서 프론트엔드 카메라를 사용하기 위해
    백엔드 카메라를 일시적으로 해제합니다. (장치 스레드가 끝날 때까지 기다림)
    """
    if _stop_camera_source():
        return {"success": True, "message": "카메라가 해제되었습니다."}
    return {"success": True, "message": "카메라가 이미 해제되어 있습니다."}


@router.post("/camera/reopen", dependencies=[Depends(require_operator)])
def reopen_camera():
    """
    카메라 재시작

    대시보드로 돌아올 때 백엔드 카메라를 다시 시작합니다. 장치가 아직 없으면
    백그라운드에서 계속 다시 연결을 시도합니다.
    """
    try:
        was_running = _camera_source is not None and _camera_source.is_running
        source = get_camera_source()
    except Exception:
        logger.error("camera_reopen_failed")
        return {"success": False, "message": "Camera could not be started."}
    if was_running:
        return {"success": True, "message": "카메라가 이미 실행 중입니다.",
                "connected": source.is_connected}
    return {"success": True, "message": "카메라가 시작되었습니다.",
            "connected": source.is_connected}


# ==================== 출석 API ====================

@router.get(
    "/attendance/today",
    response_model=AttendanceListResponse,
    dependencies=[Depends(require_operator)],
)
async def get_today_attendance(principal: Principal = Depends(require_operator)):
    """Today's attendance, sourced from Edu Manager rather than local SQLite."""
    today = date.today().strftime('%Y-%m-%d')
    records = _external_attendance_for_date(_edu_client_for(principal), today)
    return AttendanceListResponse(date=today, total=len(records), records=records)


@router.get(
    "/attendance/date/{target_date}",
    response_model=AttendanceListResponse,
    dependencies=[Depends(require_operator)],
)
async def get_attendance_by_date(target_date: str, principal: Principal = Depends(require_operator)):
    """A date's attendance, sourced from Edu Manager."""
    records = _external_attendance_for_date(_edu_client_for(principal), target_date)
    return AttendanceListResponse(date=target_date, total=len(records), records=records)


@router.get(
    "/attendance/range",
    response_model=AttendanceListResponse,
    dependencies=[Depends(require_operator)],
)
async def get_attendance_range(
    start_date: str = Query(..., description="시작 날짜 (YYYY-MM-DD)"),
    end_date: str = Query(..., description="종료 날짜 (YYYY-MM-DD)"),
    principal: Principal = Depends(require_operator),
):
    """Attendance history, sourced from Edu Manager."""
    records = _external_attendance_for_range(_edu_client_for(principal), start_date, end_date)
    return AttendanceListResponse(total=len(records), records=records)


@router.post(
    "/attendance/person/search",
    response_model=AttendanceListResponse,
    dependencies=[Depends(require_operator)],
)
async def get_attendance_by_person(
    request: AttendancePersonRequest,
    principal: Principal = Depends(require_operator),
):
    """특정 인물 출석 이력 조회"""
    name = request.name.strip()
    if not name or len(name) > 100:
        raise HTTPException(status_code=400, detail="Invalid name")
    if bool(request.start_date) != bool(request.end_date):
        raise HTTPException(status_code=400, detail="Both dates are required")
    end_date = request.end_date or date.today().isoformat()
    start_date = request.start_date or (date.today() - timedelta(days=30)).isoformat()
    records = [record for record in _external_attendance_for_range(_edu_client_for(principal), start_date, end_date) if record.name == name]
    return AttendanceListResponse(
        total=len(records),
        records=records
    )


@router.get(
    "/attendance/stats",
    response_model=AttendanceStatsResponse,
    dependencies=[Depends(require_operator)],
)
async def get_attendance_stats(
    start_date: str = Query(..., description="시작 날짜 (YYYY-MM-DD)"),
    end_date: str = Query(..., description="종료 날짜 (YYYY-MM-DD)"),
    principal: Principal = Depends(require_operator),
):
    """Aggregate external attendance without retaining a second local record set."""
    records = _external_attendance_for_range(_edu_client_for(principal), start_date, end_date)
    grouped: dict[str, int] = {}
    for record in records:
        grouped[record.name] = grouped.get(record.name, 0) + 1
    return AttendanceStatsResponse(
        start_date=start_date,
        end_date=end_date,
        total_days=len({record.date for record in records}),
        total_records=len(records),
        by_person=[{"name": name, "count": count} for name, count in sorted(grouped.items())],
    )


@router.delete(
    "/attendance/{record_id}",
    response_model=AttendanceDeleteResponse,
    dependencies=[Depends(require_operator)],
)
async def delete_attendance(
    record_id: str,
):
    """Edu Manager records are edited at their source, not in a local mirror."""
    raise HTTPException(status_code=405, detail="Edit attendance in Edu Manager")


# ==================== Liveness Detection API ====================

@router.post("/liveness/start", response_model=LivenessSessionResponse)
async def start_liveness_session(
    principal: Principal = Depends(require_device),
    liveness: LivenessDetector = Depends(get_liveness_detector),
):
    """
    Liveness 검증 세션 시작

    2개의 챌린지(서로 반대 방향)를 생성하고 세션을 반환합니다.
    프론트엔드는 각 챌린지의 target_angle을 사용하여 타원 위에 점을 표시합니다.
    IP 기반 재시도 횟수를 제한합니다 (10분 내 최대 5회).

    Returns:
        세션 정보 (session_id, 챌린지 목록 등)
    """
    session, error = liveness.create_session(client_id=principal.subject)

    if error == "retry_limit_exceeded":
        raise HTTPException(
            status_code=429,
            detail="너무 많은 시도입니다. 10분 후에 다시 시도해주세요."
        )

    if session is None:
        raise HTTPException(status_code=500, detail="세션 생성에 실패했습니다.")

    info = liveness.get_session_info(
        session.session_id, owner_id=principal.subject
    )
    return LivenessSessionResponse(**info)


@router.post("/liveness/check", response_model=LivenessCheckResponse)
async def check_liveness(
    session_id: str = Form(...),
    file: UploadFile = File(...),
    principal: Principal = Depends(require_device),
    liveness: LivenessDetector = Depends(get_liveness_detector),
):
    """
    Liveness 검증: 프레임 전송 + Head Pose 검증

    프론트엔드에서 웹캠 프레임을 전송하면:
    1. 얼굴 감지 + 임베딩 추출 + Head Pose 추출
    2. 얼굴 인식 (DB 매칭)
    3. Head Pose와 현재 챌린지의 기대 방향 비교
    4. 일치하면 챌린지 통과

    Args:
        session_id: Liveness 세션 ID
        file: 웹캠 프레임 이미지

    Returns:
        검증 결과 (통과 여부, 세션 완료 여부, 측정값 등)
    """
    # Validate ownership and active state before decoding the upload or touching
    # the model/biometric store. An invalid UUID must not become an identity
    # lookup oracle for a holder of the device role.
    session = liveness.get_session(session_id, owner_id=principal.subject)
    if session is None:
        raise HTTPException(status_code=404, detail="Liveness session not found")
    if session.status == SessionStatus.EXPIRED:
        raise HTTPException(status_code=410, detail="Liveness session expired")
    if session.status != SessionStatus.ACTIVE:
        raise HTTPException(status_code=409, detail="Liveness session is not active")

    # 이미지 디코딩
    image = await _read_image(file)

    # Upload reading is an await point. Recheck state so an overlapping request
    # that just completed the session cannot make this frame record or disclose
    # a second identity.
    session = liveness.get_session(session_id, owner_id=principal.subject)
    if session is None:
        raise HTTPException(status_code=404, detail="Liveness session not found")
    if session.status == SessionStatus.EXPIRED:
        raise HTTPException(status_code=410, detail="Liveness session expired")
    if session.status != SessionStatus.ACTIVE:
        raise HTTPException(status_code=409, detail="Liveness session is not active")

    # Heavy dependencies are intentionally loaded only after both checks.
    recognizer = get_face_recognizer()
    database = get_face_database()

    # 얼굴 감지 + 임베딩 + Head Pose 추출
    results = recognizer.detect_and_extract(image)

    if not results:
        return LivenessCheckResponse(
            challenge_passed=False,
            session_completed=False,
            message="얼굴을 감지할 수 없습니다. 카메라를 확인해주세요.",
            error="no_face_detected",
        )

    # 첫 번째 얼굴 사용
    face = results[0]
    pose = face.get('pose')

    if pose is None or len(pose) < 3:
        return LivenessCheckResponse(
            challenge_passed=False,
            session_completed=False,
            message="Head Pose를 추출할 수 없습니다.",
            error="no_pose_detected",
        )

    yaw, pitch, roll = pose[0], pose[1], pose[2]

    # 얼굴 인식 (DB 매칭)
    face_id = None
    face_name = None
    face_confidence = None

    embedding = face.get('embedding')
    if embedding is not None:
        match = database.recognize_face(embedding)
        if match:
            face_id, face_confidence = match
            face_data = database.faces.get(face_id)
            if face_data:
                face_name = face_data['metadata'].get('name', 'Unknown')

    # Head Pose 검증
    result = liveness.check_pose(
        session_id=session_id,
        yaw=yaw,
        pitch=pitch,
        roll=roll,
        face_id=face_id,
        face_name=face_name,
        face_confidence=face_confidence,
        owner_id=principal.subject,
    )

    # 세션 완료 시에만 출석을 기록하고 identity를 공개합니다. Active or
    # failed challenges return no name/identifier, even though the server uses
    # recognition internally for consistency checks.
    if result.get("session_completed") and face_id and face_name:
        _record_attendance_if_needed(face_id, face_name, face_confidence or 0.0)
        result["face_id"] = face_id
        result["face_name"] = face_name
        result["face_confidence"] = (
            round(face_confidence, 2) if face_confidence is not None else None
        )

    return LivenessCheckResponse(**result)


@router.post("/liveness/status", response_model=LivenessSessionResponse)
async def get_liveness_status(
    request: LivenessStatusRequest,
    principal: Principal = Depends(require_device),
    liveness: LivenessDetector = Depends(get_liveness_detector),
):
    """
    Liveness 세션 상태 조회

    Args:
        session_id: 세션 ID

    Returns:
        세션 상태 정보
    """
    info = liveness.get_session_info(
        request.session_id, owner_id=principal.subject
    )
    if info is None:
        raise HTTPException(status_code=404, detail="세션을 찾을 수 없습니다.")
    return LivenessSessionResponse(**info)


# ==================== 정리 함수 ====================

def cleanup_resources():
    """리소스 정리 함수 (애플리케이션 종료 시 호출)"""
    _stop_camera_source()
