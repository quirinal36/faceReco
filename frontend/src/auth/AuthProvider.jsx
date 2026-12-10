import { useCallback, useEffect, useMemo, useState } from 'react';
import { authAPI, getHttpStatus } from '../services/api';
import AuthContext from './AuthContext';
import {
  AUTH_CLEARED_EVENT,
  clearAuth,
  getStoredAuth,
  isKnownAuthRole,
  storeAuth,
} from './session';

const failureReason = (error) => {
  const status = getHttpStatus(error);
  if (status === 401 || status === 403) return 'invalid';
  if (status === 429) return 'rateLimited';
  if (status === 503) return 'notConfigured';
  return 'unavailable';
};

function AuthProvider({ children }) {
  const [role, setRole] = useState(null);
  const [user, setUser] = useState(null);
  const [isChecking, setIsChecking] = useState(true);

  // Static operator/device credential (or Electron PIN) → validated by whoami.
  const authenticate = useCallback(async (token) => {
    const candidate = token.trim();
    if (!candidate) {
      return { ok: false, reason: 'invalid' };
    }

    try {
      const response = await authAPI.whoami(candidate);
      const validatedRole = response.data?.role;

      if (!isKnownAuthRole(validatedRole)) {
        return { ok: false, reason: 'invalid' };
      }

      const validatedUser = response.data?.user ?? null;
      storeAuth(candidate, validatedRole, validatedUser);
      setRole(validatedRole);
      setUser(validatedUser);
      return { ok: true, role: validatedRole };
    } catch (error) {
      return { ok: false, reason: failureReason(error) };
    }
  }, []);

  // Teacher sign-in with Edu Manager email/password → local session token.
  const loginTeacher = useCallback(async (email, password) => {
    if (!email.trim() || !password) {
      return { ok: false, reason: 'invalid' };
    }

    try {
      const response = await authAPI.login(email.trim(), password);
      const { token, role: issuedRole, user: issuedUser } = response.data ?? {};

      if (!token || !isKnownAuthRole(issuedRole)) {
        return { ok: false, reason: 'unavailable' };
      }

      storeAuth(token, issuedRole, issuedUser ?? null);
      setRole(issuedRole);
      setUser(issuedUser ?? null);
      return { ok: true, role: issuedRole };
    } catch (error) {
      return { ok: false, reason: failureReason(error) };
    }
  }, []);

  const logout = useCallback(async () => {
    try {
      // Revokes a teacher session on the local API; a no-op for static tokens.
      await authAPI.logout();
    } catch {
      // The browser-side session is cleared regardless.
    }
    clearAuth();
  }, []);

  useEffect(() => {
    let active = true;

    const restoreSession = async () => {
      const stored = getStoredAuth();
      if (!stored) {
        if (active) setIsChecking(false);
        return;
      }

      const result = await authenticate(stored.token);
      if (!active) return;

      if (!result.ok) {
        clearAuth();
      }
      setIsChecking(false);
    };

    const handleAuthCleared = () => {
      setRole(null);
      setUser(null);
      setIsChecking(false);
    };

    window.addEventListener(AUTH_CLEARED_EVENT, handleAuthCleared);
    restoreSession();

    return () => {
      active = false;
      window.removeEventListener(AUTH_CLEARED_EVENT, handleAuthCleared);
    };
  }, [authenticate]);

  const value = useMemo(() => ({
    authenticate,
    loginTeacher,
    isAuthenticated: Boolean(role),
    isChecking,
    isTeacher: Boolean(user),
    logout,
    role,
    user,
  }), [authenticate, loginTeacher, isChecking, logout, role, user]);

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export default AuthProvider;
