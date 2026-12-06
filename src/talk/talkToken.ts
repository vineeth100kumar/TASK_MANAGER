// talkToken.ts - The Talk app's sign-in: a long-lived token made in Sage's
// Settings (raspberry_pi/talk_api.py). The setup link carries it after the #,
// the page keeps it in this app's own storage (the iPhone home-screen app has
// separate storage from Safari and from Sage) and sends it as X-Talk-Token.

const STORAGE = 'sage.talkToken';

// "#t=abc" -> "abc"; anything else -> null.
export function tokenFromHash(hash: string): string | null {
  const t = new URLSearchParams(hash.replace(/^#/, '')).get('t');
  return t && t.trim() ? t.trim() : null;
}

export function talkLink(origin: string, token: string): string {
  return `${origin}/talk/#t=${token}`;
}

export function getTalkToken(): string {
  try { return localStorage.getItem(STORAGE) || ''; } catch { return ''; }
}

// Called once at start: keeps a token found in the address, then removes it from the address bar.
export function adoptTokenFromAddress(): string {
  const found = tokenFromHash(location.hash);
  if (found) {
    try { localStorage.setItem(STORAGE, found); } catch { /* storage unavailable */ }
    history.replaceState(null, '', location.pathname + location.search);
  }
  return getTalkToken();
}

export const talkHeaders = (): Record<string, string> => {
  const token = getTalkToken();
  return token ? { 'X-Talk-Token': token } : {};
};
