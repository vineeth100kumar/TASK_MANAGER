// posts.ts - Posts: paste a script, the Pi draws the Instagram carousel and
// emails when it is done (raspberry_pi/posts.py, the Auto Content engine).
//
// Finished slides are plain files on the Pi (/media/posts/..., see posts.py
// "Media files"): the page points <img> and download links straight at them,
// so the browser loads, caches (for a year) and resumes them itself. Only the
// phone's Share button needs the pictures as Files, and it fetches the same
// URLs, which the browser then answers from its cache.

import { piBackendUrl, piHeaders } from './piBackend';

export const POST_EVENT = 'sage:post';

export type PostStatus = 'planned' | 'queued' | 'running' | 'done' | 'failed';

export interface PostLogLine { at: string; text: string }

export interface Post {
  id: string;
  createdAt: string;
  finishedAt: string | null;
  title: string;
  script?: string;              // left out of the list rows
  style: string;
  format: string;
  projectId: string | null;
  taskId: string | null;
  /** ISO time (UTC) it is meant to go live; null when not scheduled. */
  scheduledFor?: string | null;
  /** Dropped: changed your mind, no reminders; the files are kept. */
  wontPost?: boolean;
  status: PostStatus;
  error: string;
  log?: PostLogLine[];
  progress: { done: number; total: number };
  slideCount: number;
  slides: string[];
  caption?: string;
  captionStart?: string;
  hashtags: string[];
  audit: 'pass' | 'fail' | null;
  auditNote: string;
  seconds: number | null;
  review?: 'pending' | 'approved' | 'rejected';
  archived?: boolean;
  /** Name of the weekly zip its slides were packed into on the Pi (the originals are deleted). */
  archivedIn?: string;
  archivedAt?: string | null;
  posted: boolean;
  postedAt: string | null;
  /** Where it went live on Instagram (found after Mark posted). */
  instagramUrl?: string;
  instagramCheck?: 'looking' | 'found' | 'missed' | 'offline';
  emailed: boolean;
  emailError: string;
  /** Where the finished files are; null until the post is done. */
  media?: PostMedia | null;
}

export interface PostMedia { base: string; v: string; t: string }
export type MediaKind = 'thumb' | 'preview' | 'full' | 'png';

export interface MakerStatus {
  ready: boolean;
  problems: string[];
  styles: string[];
  formats: string[];
  emailReady: boolean;
  emailOn: boolean;
  emailTo: string;
  link: string;
  secureLink: boolean;
  qr: boolean;
  queued: number;
  maxScript: number;
}

export interface ScriptIssue { severity: 'ERROR' | 'WARN'; code: string; message: string; line: number | null; slide: number | null; hint: string }
export interface ScriptCheck {
  ok: boolean;
  errors: number;
  warnings: number;
  issues: ScriptIssue[];
  slides: { n: number; type: string; title: string }[];
  caption: string;
  hashtags: string[];
  title: string;
  style: string;
  format: string;
  /** File names the script asks for with image:/photo: lines. */
  pictures?: string[];
}

export const STYLE_LABELS: Record<string, string> = { grid_pill: 'Grid pill', beige_grain: 'Beige grain', studio: 'Studio (shop)' };
export const FORMAT_LABELS: Record<string, string> = { portrait: 'Portrait 4:5', square: 'Square 1:1' };

export const postsAvailable = (): boolean => Boolean(piBackendUrl());

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const isJson = typeof init?.body === 'string';
  const res = await fetch(`${piBackendUrl()}${path}`, { ...init, headers: piHeaders(isJson ? { 'Content-Type': 'application/json' } : {}) });
  const data = await res.json().catch(() => ({}));
  if (!res.ok || data.success === false) throw new Error(data.error || data.detail || `The Pi answered ${res.status}`);
  return data as T;
}

const enc = encodeURIComponent;

export type ReviewAction = 'approve' | 'reject' | 'reset';

export const postsApi = {
  list: (projectId = '', archived = false) =>
    call<{ status: MakerStatus; posts: Post[] }>(`/api/posts?${projectId ? `projectId=${enc(projectId)}&` : ''}archived=${archived ? 'true' : 'false'}`),
  status: () => call<{ status: MakerStatus }>('/api/posts/status').then(d => d.status),
  check: (script: string, pictures?: string[], postId?: string) =>
    call<{ check: ScriptCheck }>('/api/posts/check', { method: 'POST', body: JSON.stringify({ script, ...(pictures ? { pictures } : {}), ...(postId ? { postId } : {}) }) }).then(d => d.check),
  /** New post with uploaded pictures (multipart). The Pi saves each under the name the script uses. */
  createWithPictures: (body: { script: string; style?: string; format?: string; projectId?: string; scheduledFor?: string }, files: File[]) => {
    const f = new FormData();
    Object.entries(body).forEach(([k, v]) => { if (v) f.append(k, v); });
    files.forEach(x => f.append('pictures', x, x.name));
    return call<{ post: Post }>('/api/posts/with-pictures', { method: 'POST', body: f }).then(d => d.post);
  },
  /** Replace a post's uploaded pictures, then redraw it. */
  replacePictures: (id: string, files: File[]) => {
    const f = new FormData();
    files.forEach(x => f.append('pictures', x, x.name));
    return call<{ pictures: string[] }>(`/api/posts/${enc(id)}/pictures`, { method: 'PUT', body: f }).then(d => d.pictures);
  },
  /** The pictures a post has on the Pi. */
  pictures: (id: string) => call<{ pictures: string[] }>(`/api/posts/${enc(id)}/pictures`).then(d => d.pictures),
  /** Add pictures to a post without touching the others (one with the same name takes its place). */
  addPictures: (id: string, files: File[]) => {
    const f = new FormData();
    files.forEach(x => f.append('pictures', x, x.name));
    return call<{ pictures: string[] }>(`/api/posts/${enc(id)}/pictures`, { method: 'POST', body: f }).then(d => d.pictures);
  },
  /** Remove one uploaded picture from a post. */
  removePicture: (id: string, name: string) =>
    call<{ pictures: string[] }>(`/api/posts/${enc(id)}/pictures/${enc(name)}`, { method: 'DELETE' }).then(d => d.pictures),
  create: (body: { script: string; title?: string; style?: string; format?: string; projectId?: string; scheduledFor?: string }) =>
    call<{ post: Post }>('/api/posts', { method: 'POST', body: JSON.stringify(body) }).then(d => d.post),
  get: (id: string) => call<{ post: Post; status: MakerStatus }>(`/api/posts/${enc(id)}`),
  rerender: (id: string, body: { script?: string; style?: string; format?: string }) =>
    call<{ post: Post }>(`/api/posts/${enc(id)}/rerender`, { method: 'POST', body: JSON.stringify(body) }).then(d => d.post),
  findOnInstagram: (id: string) =>
    call<{ post: Post; found: boolean }>(`/api/posts/${enc(id)}/instagram`, { method: 'POST' }).then(d => d),
  setPosted: (id: string, posted: boolean) =>
    call<{ post: Post }>(`/api/posts/${enc(id)}/posted${posted ? '' : '?undo=true'}`, { method: 'POST' }).then(d => d.post),
  review: (id: string, action: ReviewAction) =>
    call<{ post: Post }>(`/api/posts/${enc(id)}/review`, { method: 'POST', body: JSON.stringify({ action }) }).then(d => d.post),
  skip: (id: string, undo = false) =>
    call<{ post: Post }>(`/api/posts/${enc(id)}/skip`, { method: 'POST', body: JSON.stringify({ undo }) }).then(d => d.post),
  setProject: (id: string, projectId: string) =>
    call<{ post: Post }>(`/api/posts/${enc(id)}/project`, { method: 'POST', body: JSON.stringify({ projectId }) }).then(d => d.post),
  schedule: (id: string, at: string | null) =>
    call<{ post: Post }>(`/api/posts/${enc(id)}/schedule`, { method: 'POST', body: JSON.stringify({ at }) }).then(d => d.post),
  restore: (id: string) => call<{ post: Post }>(`/api/posts/${enc(id)}/restore`, { method: 'POST' }).then(d => d.post),
  send: (id: string) => call<{ post: Post }>(`/api/posts/${enc(id)}/send`, { method: 'POST' }).then(d => d.post),
  remove: (id: string) => call<{ success: boolean }>(`/api/posts/${enc(id)}`, { method: 'DELETE' }),
};

/** A file from the Pi as a Blob (slides, the ZIP, the QR code). */
/** The post script format guide as text, to show inside the app. */
export async function fetchPostFormat(shop = false): Promise<string> {
  const res = await fetch(`${piBackendUrl()}/api/posts/format${shop ? '?kind=shop' : ''}`, { headers: piHeaders({}) });
  if (!res.ok) throw new Error(`The Pi answered ${res.status}`);
  return res.text();
}

/** Download the post script format guide (POST_FORMAT.md) from the Pi. */
export async function downloadPostFormat(shop = false): Promise<void> {
  const res = await fetch(`${piBackendUrl()}/api/posts/format${shop ? '?kind=shop' : ''}`, { headers: piHeaders({}) });
  if (!res.ok) throw new Error(`The Pi answered ${res.status}`);
  const url = URL.createObjectURL(await res.blob());
  const a = document.createElement('a');
  a.href = url;
  a.download = shop ? 'SHOP_FORMAT.md' : 'POST_FORMAT.md';
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export async function fetchBlob(path: string): Promise<Blob> {
  const res = await fetch(`${piBackendUrl()}${path}`, { headers: piHeaders() });
  if (!res.ok) throw new Error(`The Pi answered ${res.status}`);
  return res.blob();
}

const slideStem = (post: Post, n: number) =>
  (post.slides?.[n - 1] || '').replace(/\.png$/, '') || `slide_${String(n).padStart(2, '0')}`;

/** A finished file's address: thumb (240 px), preview (540 px), full (full-size JPEG) or png (original).
 * Pass download to get it saved under that name instead of shown. '' while the post isn't done. */
export function mediaUrl(post: Post, kind: MediaKind, n: number, download = ''): string {
  const m = post.media;
  if (!m) return '';
  const ext = kind === 'png' ? 'png' : 'jpg';
  const q = `v=${enc(m.v)}&t=${enc(m.t)}${download ? `&download=${enc(download)}` : ''}`;
  return `${piBackendUrl()}${m.base}/${kind}/${slideStem(post, n)}.${ext}?${q}`;
}

/** The whole post as one ZIP (slides as PNGs, caption, script), made once when it was drawn. */
export function zipUrl(post: Post): string {
  const m = post.media;
  if (!m) return '';
  const name = post.title.replace(/[^A-Za-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 40) || 'post';
  return `${piBackendUrl()}${m.base}/zip/post.zip?v=${enc(m.v)}&t=${enc(m.t)}&download=${enc(name)}`;
}

export const slidePath = (id: string, n: number) => `/api/posts/${enc(id)}/slides/${n}.png`;
/** JPEG copy of a slide, for the share sheet (Instagram lists itself for JPEGs). */
export const sharePath = (id: string, n: number) => `/api/posts/${enc(id)}/slides/${n}.jpg`;
/** Small JPEG of a slide (540 px wide) for the post page; the full PNGs are far too heavy to show. */
export const previewPath = (id: string, n: number, version = '') =>
  `/api/posts/${enc(id)}/preview/${n}.jpg${version ? `?v=${encodeURIComponent(version)}` : ''}`;
export const zipPath = (id: string) => `/api/posts/${enc(id)}/zip`;
export const qrPath = (id: string) => `/api/posts/${enc(id)}/qr.svg`;

/** The link that opens a post in Sage (used for "open on your phone"). */
export function postLink(post: Post, status: MakerStatus | null): string {
  const base = (status?.link || window.location.origin).replace(/\/+$/, '');
  return `${base}/?post=${post.id}`;
}

export const fileName = (post: Post, n: number, ext = 'png') =>
  `${post.title.replace(/[^A-Za-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 30) || 'post'}-${String(n).padStart(2, '0')}.${ext}`;

/** Can this browser hand image files to the share sheet? */
export function canShareFiles(files: File[]): boolean {
  try {
    return typeof navigator.share === 'function' && typeof navigator.canShare === 'function' && navigator.canShare({ files });
  } catch { return false; }
}

export async function copyText(text: string): Promise<boolean> {
  try { await navigator.clipboard.writeText(text); return true; } catch { return false; }
}

export function saveBlob(blob: Blob, name: string): void {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url; a.download = name;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
}

export const EXAMPLE_SCRIPT = `---
autocontent: post
title: My first post
---

## cover
headline: Three habits that save an hour a day
Swipe to see them.

## point
headline: 1. Plan the night before
body: Ten minutes tonight removes the morning scramble.

## point
headline: 2. One task first
body: Do the hardest thing before you open messages.

## cta
headline: Save this
body: Follow for more.

## caption
Three small habits that give you an hour back. Which one will you try?

## hashtags
#productivity #habits
`;

/** Opens the Posts page, optionally on one post, a new post, or a project's posts. */
export function openPosts(detail: { postId?: string; projectId?: string; newPost?: boolean } = {}): void {
  window.dispatchEvent(new CustomEvent('sage:open-posts', { detail }));
}
