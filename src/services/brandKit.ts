// A commercial project's brand kit for the studio post style: defaults, and the logo calls to the Pi.
import type { BrandFontPair, BrandKit } from './types';
import { piBackendUrl, piHeaders } from './piBackend';

export const DEFAULT_BRAND: BrandKit = { bg: '#F6EFE4', ink: '#1D1D1B', accent: '#C81D63', soft: '#FFD66E', fontPair: 'rounded' };

export const FONT_PAIRS: { id: BrandFontPair; label: string; family: string; for: string }[] = [
  { id: 'rounded', label: 'Rounded', family: 'Fredoka, system-ui, sans-serif', for: 'baby, kids, toys' },
  { id: 'warm-serif', label: 'Warm serif', family: 'Fraunces, Georgia, serif', for: 'food, cafes' },
  { id: 'editorial', label: 'Editorial', family: '"DM Serif Display", Georgia, serif', for: 'beauty' },
  { id: 'fashion', label: 'Fashion', family: '"Bodoni Moda", Georgia, serif', for: 'clothes' },
  { id: 'sport', label: 'Sport', family: 'Anton, Impact, sans-serif', for: 'shoes, gear' },
  { id: 'tech', label: 'Tech', family: 'Sora, system-ui, sans-serif', for: 'gadgets' },
];

export const isHex = (v: string): boolean => /^#[0-9a-fA-F]{6}$/.test(v);

const enc = encodeURIComponent;

/** Upload a logo. The Pi stores the bytes exactly as sent and answers with the new version. */
export async function uploadLogo(projectId: string, file: File): Promise<NonNullable<BrandKit['logo']>> {
  const f = new FormData();
  f.append('file', file, file.name);
  const res = await fetch(`${piBackendUrl()}/api/projects/${enc(projectId)}/logo`, { method: 'PUT', body: f, headers: piHeaders({}) });
  const data = await res.json().catch(() => ({}));
  if (!res.ok || data.success === false) throw new Error(data.error || data.detail || `The Pi answered ${res.status}`);
  return { file: data.file, v: data.v, w: data.w, h: data.h };
}

export async function removeLogo(projectId: string): Promise<void> {
  const res = await fetch(`${piBackendUrl()}/api/projects/${enc(projectId)}/logo`, { method: 'DELETE', headers: piHeaders({}) });
  if (!res.ok) throw new Error(`The Pi answered ${res.status}`);
}

/** The logo as an object URL for a preview (the Pi wants the sign-in header, so an <img> cannot load it directly). */
export async function fetchLogoUrl(projectId: string, v: number): Promise<string> {
  const res = await fetch(`${piBackendUrl()}/api/projects/${enc(projectId)}/logo?v=${v}`, { headers: piHeaders({}) });
  if (!res.ok) throw new Error('No logo');
  return URL.createObjectURL(await res.blob());
}
