import { useEffect, useRef, useState } from 'react';
import { clearAuth, getStoredToken } from '../auth/session';
import { getApiUrl } from '../services/api';

const MAX_PENDING_BYTES = 5 * 1024 * 1024;
// No new frame for this long → report the stream as lost and force a reconnect.
const STALL_TIMEOUT_MS = 5000;
const WATCHDOG_INTERVAL_MS = 1000;
const RETRY_MIN_MS = 1000;
const RETRY_MAX_MS = 10000;

function appendBytes(left, right) {
  if (left.length === 0) return right;
  const combined = new Uint8Array(left.length + right.length);
  combined.set(left);
  combined.set(right, left.length);
  return combined;
}

function findMarker(bytes, first, second, fromIndex = 0) {
  let index = bytes.indexOf(first, fromIndex);
  while (index !== -1 && index < bytes.length - 1) {
    if (bytes[index + 1] === second) return index;
    index = bytes.indexOf(first, index + 1);
  }
  return -1;
}

/**
 * Authenticated MJPEG viewer that keeps itself alive.
 *
 * The stream ends or stalls when the USB camera drops or the backend restarts.
 * Instead of freezing on the last frame, this reconnects with backoff, calls
 * onError once frames have been missing for STALL_TIMEOUT_MS, and calls
 * onFrame again when frames resume.
 */
function AuthenticatedMjpeg({ alt, className, onError, onFrame }) {
  const [frameUrl, setFrameUrl] = useState(null);
  const currentUrlRef = useRef(null);
  const onErrorRef = useRef(onError);
  const onFrameRef = useRef(onFrame);

  onErrorRef.current = onError;
  onFrameRef.current = onFrame;

  useEffect(() => {
    let stopped = false;
    let controller = null;
    let reader = null;
    let retryTimer = null;
    let attempt = 0;
    let lastFrameAt = Date.now();
    let healthy = false; // frames are flowing and onFrame has been reported
    let reportedLost = false;

    const publishFrame = (bytes) => {
      const nextUrl = URL.createObjectURL(new Blob([bytes], { type: 'image/jpeg' }));
      const previousUrl = currentUrlRef.current;
      currentUrlRef.current = nextUrl;
      setFrameUrl(nextUrl);
      if (previousUrl) URL.revokeObjectURL(previousUrl);

      lastFrameAt = Date.now();
      attempt = 0;
      if (!healthy) {
        healthy = true;
        reportedLost = false;
        onFrameRef.current?.();
      }
    };

    const reportLost = () => {
      healthy = false;
      if (!reportedLost) {
        reportedLost = true;
        onErrorRef.current?.();
      }
    };

    const scheduleRetry = () => {
      if (stopped || retryTimer) return;
      const delay = Math.min(RETRY_MIN_MS * 2 ** attempt, RETRY_MAX_MS);
      attempt += 1;
      retryTimer = setTimeout(() => {
        retryTimer = null;
        openStream();
      }, delay);
    };

    const openStream = async () => {
      if (stopped) return;
      const connection = new AbortController();
      controller = connection;
      let pending = new Uint8Array(0);

      const consumeFrames = () => {
        while (pending.length > 1) {
          const start = findMarker(pending, 0xff, 0xd8);
          if (start === -1) {
            pending = pending[pending.length - 1] === 0xff
              ? pending.slice(-1)
              : new Uint8Array(0);
            return;
          }

          const end = findMarker(pending, 0xff, 0xd9, start + 2);
          if (end === -1) {
            if (start > 0) pending = pending.slice(start);
            if (pending.length > MAX_PENDING_BYTES) {
              throw new Error('Invalid MJPEG frame');
            }
            return;
          }

          publishFrame(pending.slice(start, end + 2));
          pending = pending.slice(end + 2);
        }
      };

      try {
        const token = getStoredToken();
        if (!token) {
          stopped = true;
          clearAuth();
          return;
        }

        const response = await fetch(getApiUrl('/api/camera/stream'), {
          method: 'GET',
          headers: {
            Accept: 'multipart/x-mixed-replace',
            Authorization: `Bearer ${token}`,
          },
          cache: 'no-store',
          signal: connection.signal,
        });

        if (response.status === 401) {
          stopped = true;
          clearAuth();
          return;
        }
        if (!response.ok || !response.body) {
          throw new Error('Camera stream unavailable');
        }

        reader = response.body.getReader();
        while (!connection.signal.aborted) {
          const { done, value } = await reader.read();
          if (done || connection.signal.aborted) break;
          pending = appendBytes(pending, value);
          consumeFrames();
        }
      } catch {
        // Fall through to reconnect.
      } finally {
        if (controller === connection) controller = null;
      }

      if (stopped) return;
      // A failed first attempt (e.g. 503 while the GPU model loads) shows the
      // error right away; a stream that was flowing gets STALL_TIMEOUT_MS grace.
      if (!healthy && Date.now() - lastFrameAt >= STALL_TIMEOUT_MS) reportLost();
      else if (!healthy && attempt === 0 && !currentUrlRef.current) reportLost();
      scheduleRetry();
    };

    // Watchdog: a connection that stays open but stops delivering frames
    // (blocked camera read, half-open socket) is aborted and reopened.
    const watchdog = setInterval(() => {
      if (stopped) return;
      if (Date.now() - lastFrameAt < STALL_TIMEOUT_MS) return;
      reportLost();
      if (controller) controller.abort();
    }, WATCHDOG_INTERVAL_MS);

    openStream();

    return () => {
      stopped = true;
      clearInterval(watchdog);
      if (retryTimer) clearTimeout(retryTimer);
      if (controller) controller.abort();
      if (reader) reader.cancel().catch(() => {});
      if (currentUrlRef.current) {
        URL.revokeObjectURL(currentUrlRef.current);
        currentUrlRef.current = null;
      }
    };
  }, []);

  if (!frameUrl) {
    return <div className={className} aria-label={alt} />;
  }

  return <img src={frameUrl} alt={alt} className={className} />;
}

export default AuthenticatedMjpeg;
