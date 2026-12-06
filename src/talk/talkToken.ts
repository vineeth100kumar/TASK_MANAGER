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

// Running as the installed home-screen app (not a Safari tab).
export function isStandalone(): boolean {
  try {
    return window.matchMedia('(display-mode: standalone)').matches || (navigator as any).standalone === true;
  } catch { return false; }
}

// A pasted full link ("https://.../talk/#t=abc") or just the token -> the token, or null.
export function parsePastedToken(text: string): string | null {
  const v = text.trim();
  if (!v) return null;
  const hash = v.includes('#') ? v.slice(v.indexOf('#')) : '';
  if (hash) return tokenFromHash(hash);
  return /^[A-Za-z0-9_-]{20,}$/.test(v) ? v : null;
}

export function saveTalkToken(token: string): void {
  try { localStorage.setItem(STORAGE, token); } catch { /* storage unavailable */ }
}

// Called once at start. Only the installed app keeps the token and clears it
// from the address: in Safari the address must keep it, so "Add to Home Screen"
// captures the link. Returns whether a token is waiting in the address (Safari).
export function adoptToken(hash: string, standalone: boolean, save: (t: string) => void): 'adopted' | 'pending' | 'none' {
  const found = tokenFromHash(hash);
  if (!found) return 'none';
  if (!standalone) return 'pending';
  save(found);
  return 'adopted';
}

export function adoptTokenFromAddress(): { token: string; pending: boolean } {
  const result = adoptToken(location.hash, isStandalone(), saveTalkToken);
  if (result === 'adopted') history.replaceState(null, '', location.pathname + location.search);
  return { token: getTalkToken(), pending: result === 'pending' };
}

export const talkHeaders = (): Record<string, string> => {
  const token = getTalkToken();
  return token ? { 'X-Talk-Token': token } : {};
};
