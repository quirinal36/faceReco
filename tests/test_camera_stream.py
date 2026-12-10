import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
import numpy as np
import pytest
from fastapi import HTTPException
from api import routes


def test_recognizer_initialization_failure_stops_stream_startup(monkeypatch):
    monkeypatch.setattr(routes, '_face_recognizer', None)
    with patch.object(routes, 'FaceRecognizer', side_effect=RuntimeError('GPU unavailable')):
        with pytest.raises(HTTPException) as error:
            routes.get_face_recognizer()
    assert error.value.status_code == 503
    assert routes._face_recognizer is None


def test_recognizer_can_retry_after_initialization_failure(monkeypatch):
    monkeypatch.setattr(routes, '_face_recognizer', None)
    recognizer = object()
    with patch.object(routes, 'FaceRecognizer', side_effect=[RuntimeError('GPU unavailable'), recognizer]) as create:
        with pytest.raises(HTTPException):
            routes.get_face_recognizer()
        assert routes.get_face_recognizer() is recognizer
        assert routes.get_face_recognizer() is recognizer
        assert create.call_count == 2


def test_live_frames_do_not_wait_or_queue_inference():
    entered = threading.Event()
    finish = threading.Event()
    calls = []
    class Recognizer:
        def detect_and_extract(self, frame):
            calls.append(frame)
            entered.set()
            assert finish.wait(5)
            return []
    class Camera:
        def read_frame(self):
            return True, np.zeros((48, 64, 3), dtype=np.uint8)
    stream = routes.generate_frames(Recognizer(), None, Camera())
    try:
        assert next(stream).startswith(b'--frame')
        assert entered.wait(1)
        with ThreadPoolExecutor(max_workers=1) as consumer:
            frames = consumer.submit(lambda: [next(stream) for _ in range(30)])
            assert len(frames.result(timeout=2)) == 30
        assert len(calls) == 1
    finally:
        stream.close()
        finish.set()


def test_matching_and_attendance_happen_once_per_analysis():
    class Recognizer:
        def detect_and_extract(self, frame):
            return [{'bbox': [0, 0, 20, 20], 'embedding': np.ones(512), 'age': 30, 'gender': 1}]
    class Database:
        faces = {'person': {'metadata': {'name': 'Test'}}}
        def recognize_face(self, embedding):
            return 'person', 0.9
    # Recognition only nominates the person for the on-screen confirm button;
    # it must not record attendance by itself.
    with patch.object(routes, '_record_attendance_if_needed') as record, \
            patch.object(routes, '_note_checkin_candidate') as nominate:
        overlays, faces, count = routes._analyze_camera_frame(Recognizer(), Database(), None)
        assert count == 1 and faces[0]['name'] == 'Test'
        assert len(overlays) == 1
        record.assert_not_called()
        nominate.assert_called_once_with('person', 'Test', 0.9)


# ---- SharedCamera: one reader thread, automatic reconnect ----

from camera.camera_handler import SharedCamera


class FlakyHandler:
    """Opens on the 2nd attempt, delivers 3 frames, then 'unplugs' once."""
    opens = 0

    def __init__(self, camera_id=None):
        self.is_opened = False
        self.reads = 0

    def open(self):
        FlakyHandler.opens += 1
        if FlakyHandler.opens == 1:
            raise RuntimeError('no device yet')
        self.is_opened = True
        return True

    def read_frame(self):
        self.reads += 1
        if FlakyHandler.opens == 2 and self.reads > 3:
            return False, None  # device vanished
        time.sleep(0.01)
        return True, np.full((4, 4, 3), FlakyHandler.opens, dtype=np.uint8)

    def release(self):
        self.is_opened = False


def _fast_source(factory):
    return SharedCamera(handler_factory=factory, reconnect_min_sec=0.01,
                        reconnect_max_sec=0.02, failures_before_reconnect=2)


def test_shared_camera_reconnects_after_open_failure_and_unplug():
    FlakyHandler.opens = 0
    source = _fast_source(FlakyHandler)
    source.start()
    try:
        reader = source.reader(timeout=2)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            ok, frame = reader.read_frame()
            if ok and frame[0, 0, 0] == 3:
                break
        else:
            pytest.fail('camera did not reconnect')
        assert FlakyHandler.opens >= 3
        assert source.is_connected and reader.active
    finally:
        source.stop()
    assert not source.is_running
    assert reader.active is False


def test_stream_sends_placeholder_while_camera_is_reconnecting():
    class Missing:
        active = True
        def read_frame(self):
            return False, None
    stream = routes.generate_frames(object(), None, Missing())
    try:
        chunk = next(stream)
        assert chunk.startswith(b'--frame') and b'\xff\xd8' in chunk
        assert routes._camera_stats['fps'] == 0.0
    finally:
        stream.close()


def test_stream_ends_when_camera_source_is_released():
    class Released:
        active = False
        def read_frame(self):
            return False, None
    assert list(routes.generate_frames(object(), None, Released())) == []


def test_release_and_reopen_share_one_source(monkeypatch):
    FlakyHandler.opens = 0
    monkeypatch.setattr(routes, '_camera_source', None)
    monkeypatch.setattr(routes, 'SharedCamera', lambda: _fast_source(FlakyHandler))
    first = routes.get_camera_source()
    assert routes.get_camera_source() is first
    assert routes.reopen_camera()['success'] is True
    assert routes.release_camera()['message'] == '카메라가 해제되었습니다.'
    assert not first.is_running and routes._camera_source is None
    assert routes.release_camera()['message'] == '카메라가 이미 해제되어 있습니다.'


def test_detection_size_comes_from_environment(monkeypatch):
    from models.face_recognition import default_det_size
    monkeypatch.delenv('FACERECO_DET_SIZE', raising=False)
    assert default_det_size() == (480, 480)
    monkeypatch.setenv('FACERECO_DET_SIZE', '320')
    assert default_det_size() == (320, 320)
    monkeypatch.setenv('FACERECO_DET_SIZE', '500')  # not a multiple of 32
    assert default_det_size() == (480, 480)
