// Talking to the backend. Every request carries the launch token: the window
// received it in its URL, and no other page on this computer knows it.

const params = new URLSearchParams(location.search);
let token = params.get('token');
if (token) {
  // Keep the token for reloads, but take it out of the address bar.
  sessionStorage.setItem('tolmach-token', token);
  history.replaceState(null, '', location.pathname);
} else {
  token = sessionStorage.getItem('tolmach-token') || '';
}

export async function api(method, path, body) {
  const response = await fetch(path, {
    method,
    headers: { 'X-Tolmach-Token': token, ...(body ? { 'Content-Type': 'application/json' } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!response.ok) {
    let message = `${response.status}`;
    try {
      const data = await response.json();
      message = data.detail || data.error?.message || message;
      if (typeof message !== 'string') message = JSON.stringify(message);
    } catch { /* not JSON */ }
    throw new Error(message);
  }
  return response;
}

export async function json(method, path, body) {
  return (await api(method, path, body)).json();
}

export function socket(path, extra = '') {
  return new WebSocket(`ws://${location.host}${path}?token=${encodeURIComponent(token)}${extra}`);
}
