import { useCallback, useState, useEffect, useRef } from 'react';
import { useTranslation } from 'react-i18next';
import { Link, useNavigate } from 'react-router-dom';
import AuthenticatedMjpeg from '../components/AuthenticatedMjpeg';
import CheckinPanel from '../components/CheckinPanel';
import { eduAPI, faceAPI } from '../services/api';

const ROSTER_REFRESH_MS = 10000;
// 얼굴이 잠깐 가려져도(버튼을 누르려 손을 뻗을 때 등) 안내를 유지하는 시간
const PROMPT_HOLD_MS = 6000;
// 등록 결과를 보여 준 뒤 초기 화면으로 돌아가는 시간
const RESULT_RESET_MS = 3000;
// 통계(출석 안내 포함) 폴링 간격. 인식 후 안내가 뜨기까지의 지연을 정한다.
const STATS_POLL_MS = 250;
// 미등록 얼굴만 이 시간 동안 이어서 보이면 얼굴 등록을 권한다.
const UNKNOWN_FACE_ASK_AFTER_MS = 5000;
// 미등록 얼굴이 이 시간 넘게 안 보이면 카메라 앞을 떠난 것으로 본다.
// 감지가 한두 프레임 끊기는 것만으로 "아니요"가 풀리지 않게 한다.
const UNKNOWN_FACE_GONE_MS = 1000;

const outcomeStyle = {
  recorded: 'bg-green-100 text-green-700',
  duplicate: 'bg-green-50 text-green-600',
  failed: 'bg-red-100 text-red-700',
  unmapped: 'bg-yellow-100 text-yellow-700',
};

function Dashboard() {
  const { t } = useTranslation();
  const isDemo = new URLSearchParams(window.location.search).has('demo');
  const previewRef = useRef(null);
  const previewStreamRef = useRef(null);
  const [isStreaming, setIsStreaming] = useState(false);
  const [error, setError] = useState(null);
  const [stats, setStats] = useState({
    faces_detected: 0,
    faces_recognized: 0,
    fps: 0,
    recognized_faces: [],
    recent_checkins: [],
  });
  const [roster, setRoster] = useState(null);
  const [rosterError, setRosterError] = useState('');
  const [rosterVersion, setRosterVersion] = useState(0);
  // 출석 확인 안내: 카메라가 인식한 사람(prompt) → 확인 → 결과(result) → 초기 화면
  const [prompt, setPrompt] = useState(null);
  const promptSeenAtRef = useRef(0);
  const [submitting, setSubmitting] = useState(false);
  const [result, setResult] = useState(null);
  // 방금 등록을 마친 사람은 카메라 앞을 떠날 때까지 다시 안내하지 않는다.
  const [dismissedFaceId, setDismissedFaceId] = useState(null);
  // 인식되지 않는 사람: 미등록 얼굴이 이어서 보인 시각과 등록 권유 상태
  const navigate = useNavigate();
  const unknownSinceRef = useRef(null);
  const lastUnknownAtRef = useRef(0);
  const [askRegister, setAskRegister] = useState(false);
  // "아니요"를 누르면 그 사람이 카메라 앞을 떠날 때까지 다시 묻지 않는다.
  const registerDeclinedRef = useRef(false);

  const trackUnknownFaces = useCallback((faces) => {
    const now = Date.now();
    const hasUnknown = faces.some((face) => face.name === 'Unknown');
    const hasKnown = faces.some((face) => face.name !== 'Unknown');
    if (hasKnown) {
      // 인식된 사람이 있으면 출석 안내가 우선이다.
      unknownSinceRef.current = null;
      setAskRegister(false);
      return;
    }
    if (!hasUnknown) {
      if (now - lastUnknownAtRef.current >= UNKNOWN_FACE_GONE_MS) {
        unknownSinceRef.current = null;
        registerDeclinedRef.current = false;
        setAskRegister(false);
      }
      return;
    }
    lastUnknownAtRef.current = now;
    if (unknownSinceRef.current === null) unknownSinceRef.current = now;
    if (now - unknownSinceRef.current >= UNKNOWN_FACE_ASK_AFTER_MS && !registerDeclinedRef.current) {
      setAskRegister(true);
    }
  }, []);

  const handleRegisterYes = () => {
    setAskRegister(false);
    unknownSinceRef.current = null;
    navigate('/register');
  };

  const handleRegisterNo = () => {
    setAskRegister(false);
    unknownSinceRef.current = null;
    registerDeclinedRef.current = true;
  };

  const trackPrompt = useCallback((nextPrompt) => {
    if (nextPrompt) {
      promptSeenAtRef.current = Date.now();
      setPrompt(nextPrompt);
      setDismissedFaceId((dismissed) => (dismissed && dismissed !== nextPrompt.face_id ? null : dismissed));
    } else if (Date.now() - promptSeenAtRef.current > PROMPT_HOLD_MS) {
      setPrompt(null);
      setDismissedFaceId(null);
    }
  }, []);

  useEffect(() => {
    if (!result) return undefined;
    const timeoutId = setTimeout(() => {
      if (result.success) setDismissedFaceId(result.faceId);
      setResult(null);
    }, RESULT_RESET_MS);
    return () => clearTimeout(timeoutId);
  }, [result]);

  const handleConfirm = async () => {
    if (!prompt || submitting) return;
    const { face_id: faceId, kind } = prompt;
    setSubmitting(true);
    try {
      const response = await faceAPI.confirmCheckin(faceId);
      setResult({ success: Boolean(response.data.success), kind: response.data.kind || kind, faceId });
      if (response.data.outcome === 'recorded') setRosterVersion((version) => version + 1);
    } catch {
      setResult({ success: false, kind, faceId });
    } finally {
      setSubmitting(false);
    }
  };

  // 오늘 등원 예정 명단 (Edu Manager). 체크인이 새로 기록되면 즉시 다시 읽는다.
  useEffect(() => {
    if (isDemo) return undefined;
    let cancelled = false;

    const fetchRoster = async () => {
      try {
        const response = await eduAPI.getRoster();
        if (!cancelled) {
          setRoster(response.data);
          setRosterError('');
        }
      } catch {
        if (!cancelled) setRosterError(t('dashboard.roster.error'));
      }
    };

    fetchRoster();
    const intervalId = setInterval(fetchRoster, ROSTER_REFRESH_MS);
    return () => {
      cancelled = true;
      clearInterval(intervalId);
    };
  }, [isDemo, t, rosterVersion]);

  // Electron demo mode intentionally uses the device camera directly. It is a
  // UI/permission check only and does not invoke the CUDA-backed API.
  useEffect(() => {
    if (!isDemo) return undefined;

    let cancelled = false;

    const startLocalPreview = async () => {
      try {
        const stream = await navigator.mediaDevices.getUserMedia({
          video: { facingMode: 'user' },
          audio: false,
        });

        if (cancelled) {
          stream.getTracks().forEach((track) => track.stop());
          return;
        }

        previewStreamRef.current = stream;
        if (previewRef.current) {
          previewRef.current.srcObject = stream;
          await previewRef.current.play();
        }
        setIsStreaming(true);
        setError(null);
      } catch (cameraError) {
        console.error('Demo camera preview failed:', cameraError);
        setError(t('dashboard.demo.cameraError'));
        setIsStreaming(false);
      }
    };

    startLocalPreview();

    return () => {
      cancelled = true;
      previewStreamRef.current?.getTracks().forEach((track) => track.stop());
      previewStreamRef.current = null;
    };
  }, [isDemo, t]);

  // 컴포넌트 마운트 시 백엔드 카메라 재시작
  useEffect(() => {
    if (isDemo) return undefined;

    const startBackendCamera = async () => {
      try {
        await faceAPI.reopenCamera();
      } catch {
        // Stream startup reports camera availability to the user.
      }
    };

    startBackendCamera();
  }, [isDemo]);

  // 실시간 통계 업데이트
  useEffect(() => {
    let timeoutId = null;
    let cancelled = false;

    const fetchStats = async () => {
      try {
        const response = await faceAPI.getCameraStats();
        const recentCheckins = response.data.recent_checkins || [];
        trackPrompt(response.data.checkin_prompt || null);
        trackUnknownFaces(response.data.recognized_faces || []);
        setStats((previous) => {
          const latest = recentCheckins[0];
          const previousLatest = previous.recent_checkins?.[0];
          const newlyRecorded = latest && latest.outcome === 'recorded'
            && (!previousLatest || latest.at !== previousLatest.at || latest.student_id !== previousLatest.student_id);
          if (newlyRecorded) setRosterVersion((version) => version + 1);
          return {
            faces_detected: response.data.faces_detected,
            faces_recognized: response.data.faces_recognized,
            fps: response.data.fps,
            recognized_faces: response.data.recognized_faces || [],
            recent_checkins: recentCheckins,
            camera_connected: response.data.camera_connected,
          };
        });
      } catch {
        // A transient stats failure does not interrupt the camera stream.
        trackPrompt(null);
      }
    };

    // 스트리밍 중일 때만 통계 업데이트. 응답이 늦어도 요청이 쌓이지 않도록
    // 이전 응답을 받은 뒤에 다음 요청을 예약한다.
    if (isStreaming && !isDemo) {
      const poll = async () => {
        await fetchStats();
        if (!cancelled) timeoutId = setTimeout(poll, STATS_POLL_MS);
      };
      poll();
    }

    return () => {
      cancelled = true;
      if (timeoutId) clearTimeout(timeoutId);
    };
  }, [isDemo, isStreaming, trackPrompt, trackUnknownFaces]);

  // The backend keeps the stream open with a "waiting for camera" frame while
  // the USB camera reconnects; camera_connected tells the two apart.
  const cameraLive = isStreaming && stats.camera_connected !== false;

  const handleStreamError = () => {
    setError(t('dashboard.reconnecting'));
    setIsStreaming(false);
  };

  const handleStreamFrame = () => {
    setIsStreaming(true);
    setError(null);
  };

  let kioskView = 'idle';
  if (result) {
    kioskView = result.success ? 'done' : 'failed';
  } else if (isStreaming && !error && prompt && prompt.face_id !== dismissedFaceId) {
    kioskView = { ready: 'prompt', already: 'already', unmapped: 'unmapped' }[prompt.status] || 'idle';
  } else if (isStreaming && !error && askRegister) {
    kioskView = 'register';
  }

  return (
    <div className="space-y-4 sm:space-y-6">
      <div>
        <h2 className="text-2xl sm:text-3xl font-bold text-gray-800">{t('dashboard.title')}</h2>
        <p className="text-sm sm:text-base text-gray-600 mt-1 sm:mt-2">{t('dashboard.subtitle')}</p>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-5 gap-4 sm:gap-6">
        <div className="md:col-span-2">
          <CheckinPanel
            view={kioskView}
            name={prompt?.name}
            kind={result?.kind || prompt?.kind}
            submitting={submitting}
            onConfirm={handleConfirm}
            onRegisterYes={handleRegisterYes}
            onRegisterNo={handleRegisterNo}
          />
        </div>

      <div className="md:col-span-3 bg-white rounded-lg shadow-md p-3 sm:p-6">
        <div className="space-y-4">
          <div className="flex items-center justify-between">
            <h3 className="text-xl font-semibold text-gray-800">{t('dashboard.cameraFeed')}</h3>
            <div className="flex items-center space-x-2">
              <div
                className={`w-3 h-3 rounded-full ${
                  cameraLive ? 'bg-green-500 animate-pulse' : 'bg-red-500'
                }`}
              ></div>
              <span className="text-sm font-medium text-gray-700">
                {cameraLive ? t('dashboard.live') : t('dashboard.offline')}
              </span>
            </div>
          </div>

          <div className="relative bg-gray-900 rounded-lg overflow-hidden aspect-video">
            {/* The stream stays mounted under the error overlay so it can reconnect by itself. */}
            {isDemo ? (
              <>
                <video
                  ref={previewRef}
                  autoPlay
                  muted
                  playsInline
                  className="w-full h-full object-contain"
                />
                <div className="absolute top-3 left-3 rounded bg-amber-500 px-3 py-1 text-xs font-bold tracking-wide text-white shadow">
                  {t('dashboard.demo.badge')}
                </div>
              </>
            ) : (
              <AuthenticatedMjpeg
                alt="Camera Stream"
                className="w-full h-full object-contain"
                onError={handleStreamError}
                onFrame={handleStreamFrame}
              />
            )}
            {error && (
              <div className="absolute inset-0 z-10 flex items-center justify-center bg-gray-900/90">
                <div className="text-center space-y-3">
                  <svg
                    className="w-16 h-16 text-red-400 mx-auto"
                    fill="none"
                    stroke="currentColor"
                    viewBox="0 0 24 24"
                  >
                    <path
                      strokeLinecap="round"
                      strokeLinejoin="round"
                      strokeWidth={2}
                      d="M12 8v4m0 4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z"
                    />
                  </svg>
                  <p className="text-white">{error}</p>
                  <button
                    onClick={() => window.location.reload()}
                    className="px-4 py-2 bg-blue-600 text-white rounded-lg hover:bg-blue-700 transition-colors"
                  >
                    {t('dashboard.retry')}
                  </button>
                </div>
              </div>
            )}
            {isStreaming && !error && stats.recognized_faces.length > 0 && (
              <div
                data-testid="face-info-overlay"
                className="absolute inset-x-0 bottom-0 h-1/5 flex items-center gap-2 sm:gap-4 bg-black/50 px-2 sm:px-4 text-white"
              >
                <h3 className="shrink-0 text-[10px] sm:text-sm font-semibold">
                  {t('dashboard.faceInfo.title')}
                </h3>
                <div className="flex h-full min-w-0 flex-1 items-center gap-2 sm:gap-3 overflow-x-auto">
                  {stats.recognized_faces.map((face, index) => (
                    <div
                      key={index}
                      className={`flex shrink-0 items-center gap-2 border-l-2 pl-2 sm:pl-3 ${
                        face.name === 'Unknown' ? 'border-red-400' : 'border-green-400'
                      }`}
                    >
                      <span className="text-xs sm:text-xl font-bold">
                        {face.name === 'Unknown' ? t('dashboard.faceInfo.unknown') : face.name}
                      </span>
                      {face.confidence != null && (
                        <span className="text-[10px] sm:text-sm text-white/80">
                          {Math.round(face.confidence * 100)}%
                        </span>
                      )}
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>

          <div className="grid grid-cols-3 gap-2 sm:gap-4 mt-4 sm:mt-6">
            <div className="bg-blue-50 rounded-lg p-2 sm:p-4">
              <div className="flex flex-col sm:flex-row items-center sm:space-x-3 text-center sm:text-left">
                <div className="w-8 h-8 sm:w-12 sm:h-12 bg-blue-500 rounded-full flex items-center justify-center flex-shrink-0 mb-1 sm:mb-0">
                  <svg
                    className="w-4 h-4 sm:w-6 sm:h-6 text-white"
                    fill="none"
                    stroke="currentColor"
                    viewBox="0 0 24 24"
                  >
                    <path
                      strokeLinecap="round"
                      strokeLinejoin="round"
                      strokeWidth={2}
                      d="M15 12a3 3 0 11-6 0 3 3 0 016 0z"
                    />
                  </svg>
                </div>
                <div>
                  <p className="text-xs sm:text-sm text-gray-600">{t('dashboard.stats.detected')}</p>
                  <p className="text-lg sm:text-2xl font-bold text-gray-800">
                    {isStreaming ? stats.faces_detected : '-'}
                  </p>
                </div>
              </div>
            </div>

            <div className="bg-green-50 rounded-lg p-2 sm:p-4">
              <div className="flex flex-col sm:flex-row items-center sm:space-x-3 text-center sm:text-left">
                <div className="w-8 h-8 sm:w-12 sm:h-12 bg-green-500 rounded-full flex items-center justify-center flex-shrink-0 mb-1 sm:mb-0">
                  <svg
                    className="w-4 h-4 sm:w-6 sm:h-6 text-white"
                    fill="none"
                    stroke="currentColor"
                    viewBox="0 0 24 24"
                  >
                    <path
                      strokeLinecap="round"
                      strokeLinejoin="round"
                      strokeWidth={2}
                      d="M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z"
                    />
                  </svg>
                </div>
                <div>
                  <p className="text-xs sm:text-sm text-gray-600">{t('dashboard.stats.recognized')}</p>
                  <p className="text-lg sm:text-2xl font-bold text-gray-800">
                    {isStreaming ? stats.faces_recognized : '-'}
                  </p>
                </div>
              </div>
            </div>

            <div className="bg-purple-50 rounded-lg p-2 sm:p-4">
              <div className="flex flex-col sm:flex-row items-center sm:space-x-3 text-center sm:text-left">
                <div className="w-8 h-8 sm:w-12 sm:h-12 bg-purple-500 rounded-full flex items-center justify-center flex-shrink-0 mb-1 sm:mb-0">
                  <svg
                    className="w-4 h-4 sm:w-6 sm:h-6 text-white"
                    fill="none"
                    stroke="currentColor"
                    viewBox="0 0 24 24"
                  >
                    <path
                      strokeLinecap="round"
                      strokeLinejoin="round"
                      strokeWidth={2}
                      d="M12 8v4l3 3m6-3a9 9 0 11-18 0 9 9 0 0118 0z"
                    />
                  </svg>
                </div>
                <div>
                  <p className="text-xs sm:text-sm text-gray-600">{t('dashboard.stats.fps')}</p>
                  <p className="text-lg sm:text-2xl font-bold text-gray-800">
                    {isStreaming ? `${stats.fps}` : '-'}
                  </p>
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>
      </div>

      {!isDemo && (
        <div className="grid grid-cols-1 lg:grid-cols-3 gap-4 sm:gap-6">
          <div className="lg:col-span-2 bg-white rounded-lg shadow-md overflow-hidden" data-testid="today-roster">
            <div className="p-3 sm:p-4 border-b flex items-center justify-between">
              <div>
                <h3 className="text-lg font-semibold text-gray-800">{t('dashboard.roster.title')}</h3>
                <p className="text-xs text-gray-500">{roster?.date || ''}</p>
              </div>
              {roster && (
                <div className="flex items-center space-x-2 text-sm">
                  <span className="px-2 py-1 rounded-full bg-green-100 text-green-700 font-medium">
                    {t('dashboard.roster.checkedIn', { count: roster.checked_in_count })}
                  </span>
                  <span className="px-2 py-1 rounded-full bg-gray-100 text-gray-700 font-medium">
                    {t('dashboard.roster.notYet', { count: roster.not_yet_count })}
                  </span>
                </div>
              )}
            </div>
            {rosterError ? (
              <div role="alert" className="p-6 text-center text-sm text-red-600">{rosterError}</div>
            ) : !roster ? (
              <div className="p-6 text-center text-sm text-gray-500">{t('app.loading')}</div>
            ) : roster.rows.length === 0 ? (
              <div className="p-6 text-center text-sm text-gray-500">{t('dashboard.roster.empty')}</div>
            ) : (
              <ul className="divide-y divide-gray-100 max-h-96 overflow-y-auto">
                {roster.rows.map((row) => (
                  <li key={row.enrollment_id} className="px-3 sm:px-4 py-2.5 flex items-center justify-between gap-3">
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <span className="font-medium text-gray-800 truncate">{row.name}</span>
                        {!row.face_registered && (
                          <Link
                            to={`/register?student=${encodeURIComponent(row.student_id)}`}
                            className="text-xs text-blue-600 hover:underline whitespace-nowrap"
                          >
                            {t('dashboard.roster.registerFace')}
                          </Link>
                        )}
                      </div>
                      <div className="text-xs text-gray-500 truncate">
                        {row.start_time} · {row.subject} · {row.teacher}
                      </div>
                    </div>
                    {row.checked_in_at ? (
                      <span className="shrink-0 inline-flex items-center px-2 py-1 rounded-full text-xs font-medium bg-green-100 text-green-700">
                        {row.checked_in_at}
                        {row.source ? ` · ${t(`dashboard.roster.source.${row.source}`, { defaultValue: row.source })}` : ''}
                      </span>
                    ) : (
                      <span className="shrink-0 inline-flex px-2 py-1 rounded-full text-xs font-medium bg-gray-100 text-gray-600">
                        {t('dashboard.roster.waiting')}
                      </span>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </div>

          <div className="bg-white rounded-lg shadow-md overflow-hidden" data-testid="recent-checkins">
            <div className="p-3 sm:p-4 border-b">
              <h3 className="text-lg font-semibold text-gray-800">{t('dashboard.checkins.title')}</h3>
            </div>
            {stats.recent_checkins.length === 0 ? (
              <div className="p-6 text-center text-sm text-gray-500">{t('dashboard.checkins.empty')}</div>
            ) : (
              <ul className="divide-y divide-gray-100 max-h-96 overflow-y-auto">
                {stats.recent_checkins.map((event, index) => (
                  <li key={`${event.student_id}-${event.at}-${index}`} className="px-3 sm:px-4 py-2.5">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-medium text-gray-800 truncate">{event.name}</span>
                      <span className={`shrink-0 px-2 py-0.5 rounded-full text-xs font-medium ${outcomeStyle[event.outcome] || 'bg-gray-100 text-gray-600'}`}>
                        {event.kind === 'teacher' && event.outcome === 'recorded'
                          ? t('dashboard.checkins.outcome.clockedIn')
                          : t(`dashboard.checkins.outcome.${event.outcome}`, { defaultValue: event.outcome })}
                      </span>
                    </div>
                    <div className="text-xs text-gray-500">
                      {event.at}
                      {event.message ? ` · ${event.message}` : ''}
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      )}

      {isDemo && (
        <div className="bg-amber-50 border border-amber-200 rounded-lg p-3 sm:p-4 text-sm text-amber-900">
          <span className="font-semibold">{t('dashboard.demo.title')}</span>{' '}
          {t('dashboard.demo.description')}
        </div>
      )}

      <div className="bg-blue-50 border border-blue-200 rounded-lg p-3 sm:p-4 hidden sm:block">
        <div className="flex items-start space-x-3">
          <svg
            className="w-6 h-6 text-blue-600 flex-shrink-0 mt-0.5"
            fill="none"
            stroke="currentColor"
            viewBox="0 0 24 24"
          >
            <path
              strokeLinecap="round"
              strokeLinejoin="round"
              strokeWidth={2}
              d="M13 16h-1v-4h-1m1-4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z"
            />
          </svg>
          <div>
            <h4 className="font-semibold text-blue-800">{t('dashboard.info.title')}</h4>
            <p className="text-sm text-blue-700 mt-1">
              {t('dashboard.info.description')}
              <br />
              <code className="bg-blue-100 px-2 py-1 rounded">{t('dashboard.info.serverCommand')}</code>
            </p>
          </div>
        </div>
      </div>
    </div>
  );
}

export default Dashboard;
