const AUTH_TOKEN_KEY = 'facereco.auth.token';
const AUTH_ROLE_KEY = 'facereco.auth.role';
const AUTH_USER_KEY = 'facereco.auth.user';

export const AUTH_CLEARED_EVENT = 'facereco:auth-cleared';
export const AUTH_ROLES = Object.freeze({
  OPERATOR: 'operator',
  DEVICE: 'device',
});

const isKnownRole = (role) => Object.values(AUTH_ROLES).includes(role);

export function getStoredToken() {
  return sessionStorage.getItem(AUTH_TOKEN_KEY);
}

function readStoredUser() {
  const raw = sessionStorage.getItem(AUTH_USER_KEY);
  if (!raw) return null;
  try {
    const user = JSON.parse(raw);
    return user && typeof user === 'object' ? user : null;
  } catch {
    return null;
  }
}

export function getStoredAuth() {
  const token = getStoredToken();
  const role = sessionStorage.getItem(AUTH_ROLE_KEY);

  if (!token || !isKnownRole(role)) {
    sessionStorage.removeItem(AUTH_TOKEN_KEY);
    sessionStorage.removeItem(AUTH_ROLE_KEY);
    sessionStorage.removeItem(AUTH_USER_KEY);
    return null;
  }

  return { token, role, user: readStoredUser() };
}

export function storeAuth(token, role, user = null) {
  if (!token || !isKnownRole(role)) {
    throw new Error('Invalid authentication session');
  }

  sessionStorage.setItem(AUTH_TOKEN_KEY, token);
  sessionStorage.setItem(AUTH_ROLE_KEY, role);
  if (user) {
    // Display fields only: name, email, role, organization. Never a credential.
    sessionStorage.setItem(AUTH_USER_KEY, JSON.stringify(user));
  } else {
    sessionStorage.removeItem(AUTH_USER_KEY);
  }
}

export function clearAuth() {
  sessionStorage.removeItem(AUTH_TOKEN_KEY);
  sessionStorage.removeItem(AUTH_ROLE_KEY);
  sessionStorage.removeItem(AUTH_USER_KEY);
  window.dispatchEvent(new Event(AUTH_CLEARED_EVENT));
}

export function isKnownAuthRole(role) {
  return isKnownRole(role);
}
