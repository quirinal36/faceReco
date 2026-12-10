"""
카메라 핸들러 모듈

OpenCV를 이용한 카메라 스트림 처리
"""

import cv2
import logging
import os
import threading
from pathlib import Path
import numpy as np
from typing import Callable, Optional, Tuple, Union

logger = logging.getLogger(__name__)

# USB 2.0 허브를 다른 장치와 나눠 쓸 때 대역폭을 줄이기 위해 기본은 MJPG.
# 빈 값으로 두면 카메라 기본 포맷을 그대로 쓴다.
DEFAULT_FOURCC = 'MJPG'


def default_camera_device() -> Union[int, str]:
    """Prefer a stable USB camera path over enumeration-dependent video numbers."""
    configured = os.getenv('FACERECO_CAMERA_DEVICE', '').strip()
    if configured:
        return int(configured) if configured.isdecimal() else configured
    devices = sorted(Path('/dev/v4l/by-id').glob('*-video-index0'))
    for device in devices:
        if device.exists():
            return str(device)
    return 0


class CameraHandler:
    """
    카메라 스트림을 처리하는 핸들러 클래스

    Attributes:
        camera_id (int | str): 카메라 장치 번호 또는 고정 경로
        capture (cv2.VideoCapture): OpenCV VideoCapture 객체
        is_opened (bool): 카메라 연결 상태
    """

    def __init__(self, camera_id: Optional[Union[int, str]] = None):
        """
        카메라 핸들러 초기화

        Args:
            camera_id: 장치 번호 또는 경로. 생략하면 USB 카메라를 자동 선택합니다.
        """
        self.camera_id = default_camera_device() if camera_id is None else camera_id
        self.capture: Optional[cv2.VideoCapture] = None
        self.is_opened = False

    def open(self) -> bool:
        """
        카메라 연결 시작

        Returns:
            bool: 연결 성공 여부

        Raises:
            RuntimeError: 카메라 연결 실패 시
        """
        try:
            self.capture = cv2.VideoCapture(self.camera_id)

            if not self.capture.isOpened():
                raise RuntimeError(f"카메라 ID {self.camera_id}를 열 수 없습니다.")

            # 카메라 설정
            fourcc = os.getenv('FACERECO_CAMERA_FOURCC', DEFAULT_FOURCC).strip()
            if len(fourcc) == 4:
                self.capture.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*fourcc))
            self.capture.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
            self.capture.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
            self.capture.set(cv2.CAP_PROP_FPS, 30)

            self.is_opened = True
            print(f"카메라 ID {self.camera_id} 연결 성공")
            return True

        except Exception as e:
            self.release()
            self.is_opened = False
            raise RuntimeError(f"카메라 연결 중 오류 발생: {str(e)}")

    def read_frame(self) -> Tuple[bool, Optional[np.ndarray]]:
        """
        카메라에서 프레임 읽기

        Returns:
            Tuple[bool, Optional[np.ndarray]]: (성공 여부, 프레임 이미지)
        """
        if not self.is_opened or self.capture is None:
            return False, None

        try:
            ret, frame = self.capture.read()
        except cv2.error:
            ret, frame = False, None

        if not ret or frame is None:
            print("프레임을 읽을 수 없습니다.")
            return False, None

        return True, frame

    def release(self) -> None:
        """카메라 리소스 해제"""
        if self.capture is not None:
            self.capture.release()
            self.capture = None
            print("카메라 연결 해제")
        self.is_opened = False

    def get_frame_size(self) -> Tuple[int, int]:
        """
        현재 프레임 크기 반환

        Returns:
            Tuple[int, int]: (width, height)
        """
        if not self.is_opened or self.capture is None:
            return (0, 0)

        width = int(self.capture.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(self.capture.get(cv2.CAP_PROP_FRAME_HEIGHT))

        return (width, height)

    def get_fps(self) -> float:
        """
        현재 FPS 반환

        Returns:
            float: FPS 값
        """
        if not self.is_opened or self.capture is None:
            return 0.0

        return self.capture.get(cv2.CAP_PROP_FPS)

    def __enter__(self):
        """Context manager 진입"""
        self.open()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """Context manager 종료"""
        self.release()

    def __del__(self):
        """소멸자 - 리소스 정리"""
        self.release()


class SharedCamera:
    """한 스레드만 장치를 읽고, 여러 소비자는 가장 최신 프레임을 공유한다.

    - 같은 VideoCapture 를 여러 스레드가 동시에 읽거나 해제하는 일이 없다.
    - 장치가 사라지면(USB 끊김 등) 백오프하며 스스로 다시 연다.
    - 소비자는 timeout 안에 새 프레임이 없으면 (False, None) 을 받아
      "연결 대기" 화면을 보여줄 수 있다.
    """

    def __init__(
        self,
        camera_id: Optional[Union[int, str]] = None,
        handler_factory: Callable[..., CameraHandler] = CameraHandler,
        reconnect_min_sec: float = 0.5,
        reconnect_max_sec: float = 5.0,
        failures_before_reconnect: int = 5,
    ):
        self._camera_id = camera_id
        self._handler_factory = handler_factory
        self._reconnect_min = reconnect_min_sec
        self._reconnect_max = reconnect_max_sec
        self._failures_before_reconnect = failures_before_reconnect
        self._cond = threading.Condition()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._frame: Optional[np.ndarray] = None
        self._seq = 0
        self._connected = False

    # ---- 상태 ----
    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and not self._stop.is_set()

    @property
    def is_connected(self) -> bool:
        return self._connected

    # ---- 수명 ----
    def start(self) -> None:
        if self.is_running:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name='camera-reader', daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 3.0) -> None:
        self._stop.set()
        with self._cond:
            self._cond.notify_all()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)
            if thread.is_alive():
                logger.warning('camera_reader_stop_timeout')

    # ---- 소비자 ----
    def wait_frame(self, last_seq: int, timeout: float) -> Tuple[int, Optional[np.ndarray]]:
        """last_seq 이후의 새 프레임을 기다린다. 반환된 배열은 읽기 전용으로 다룬다."""
        with self._cond:
            self._cond.wait_for(
                lambda: self._stop.is_set() or (self._connected and self._seq > last_seq),
                timeout,
            )
            if self._connected and self._seq > last_seq and not self._stop.is_set():
                return self._seq, self._frame
            return last_seq, None

    def reader(self, timeout: float = 1.0) -> 'SharedCameraReader':
        return SharedCameraReader(self, timeout)

    # ---- 장치 스레드 ----
    def _set_connected(self, connected: bool) -> None:
        with self._cond:
            self._connected = connected
            if not connected:
                self._frame = None
            self._cond.notify_all()

    def _run(self) -> None:
        delay = self._reconnect_min
        logged_failure = False
        while not self._stop.is_set():
            handler = self._handler_factory(self._camera_id)
            try:
                handler.open()
            except Exception:
                handler.release()
                if not logged_failure:
                    logger.warning('camera_open_failed; retrying in background')
                    logged_failure = True
                self._stop.wait(delay)
                delay = min(delay * 2, self._reconnect_max)
                continue

            if logged_failure:
                logger.info('camera_reconnected')
            logged_failure = False
            delay = self._reconnect_min
            self._set_connected(True)
            failures = 0
            try:
                while not self._stop.is_set():
                    ok, frame = handler.read_frame()
                    if ok:
                        failures = 0
                        with self._cond:
                            self._frame = frame
                            self._seq += 1
                            self._cond.notify_all()
                        continue
                    failures += 1
                    if failures >= self._failures_before_reconnect:
                        logger.warning('camera_read_failed; reconnecting')
                        break
                    self._stop.wait(0.05)
            finally:
                self._set_connected(False)
                handler.release()
            self._stop.wait(delay)


class SharedCameraReader:
    """generate_frames 가 쓰는 소비자별 읽기 위치. CameraHandler.read_frame 과 같은 모양."""

    def __init__(self, source: SharedCamera, timeout: float):
        self._source = source
        self._timeout = timeout
        self._seq = 0

    @property
    def active(self) -> bool:
        """장치가 잠시 끊겨도 소스가 살아 있으면 True (스트림을 유지할 이유)."""
        return self._source.is_running

    def read_frame(self) -> Tuple[bool, Optional[np.ndarray]]:
        seq, frame = self._source.wait_frame(self._seq, self._timeout)
        if frame is None:
            return False, None
        self._seq = seq
        return True, frame


def test_camera(camera_id: int = 0, duration: int = 10) -> None:
    """
    카메라 테스트 함수

    Args:
        camera_id (int): 테스트할 카메라 ID
        duration (int): 테스트 지속 시간 (초)
    """
    print(f"카메라 테스트 시작 (ID: {camera_id}, 지속시간: {duration}초)")

    try:
        with CameraHandler(camera_id) as camera:
            width, height = camera.get_frame_size()
            fps = camera.get_fps()

            print(f"카메라 정보 - 해상도: {width}x{height}, FPS: {fps}")
            print("프레임 캡처 중... (q를 눌러 종료)")

            frame_count = 0

            while True:
                ret, frame = camera.read_frame()

                if not ret:
                    break

                frame_count += 1

                # 프레임 정보 표시
                cv2.putText(
                    frame,
                    f"Frame: {frame_count}",
                    (10, 30),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    1,
                    (0, 255, 0),
                    2
                )

                # 프레임 표시
                cv2.imshow('Camera Test', frame)

                # 'q' 키를 누르면 종료
                if cv2.waitKey(1) & 0xFF == ord('q'):
                    break

            cv2.destroyAllWindows()
            print(f"테스트 완료 - 총 {frame_count} 프레임 캡처")

    except Exception as e:
        print(f"카메라 테스트 중 오류: {str(e)}")


if __name__ == "__main__":
    # 카메라 테스트 실행
    test_camera()
