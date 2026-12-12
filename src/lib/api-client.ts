import { mockPhotos, mockFolderTree, type Photo, type Folder } from './mock-data';

const API_BASE = '/api';

let _apiAvailable: boolean | null = null;
let _lastApiCheck = 0;
const API_CHECK_TTL_MS = 5000;

function isJsonResponse(res: Response) {
  const contentType = res.headers.get('content-type') || '';
  return contentType.includes('application/json');
}

/** Fired whenever the server says the session is missing or expired. AuthGate listens for it. */
export const UNAUTHORIZED_EVENT = 'imgvault:unauthorized';

/** Fired after the login is turned on or off from Settings, so AuthGate can re-check. */
export const AUTH_CHANGED_EVENT = 'imgvault:auth-changed';

async function fetchJson<T>(input: string, init?: RequestInit): Promise<T> {
  const res = await fetch(input, init);
  if (res.status === 401) {
    window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
    throw new Error('Not logged in');
  }
  if (!res.ok) throw new Error(`Request failed: ${res.status}`);
  if (!isJsonResponse(res)) {
    throw new Error('API returned non-JSON response');
  }
  return res.json();
}

async function isApiAvailable(force = false): Promise<boolean> {
  const now = Date.now();

  if (!force && _apiAvailable === true) return true;
  if (!force && _apiAvailable === false && now - _lastApiCheck < API_CHECK_TTL_MS) return false;

  _lastApiCheck = now;
  try {
    const res = await fetch(`${API_BASE}/health`, { signal: AbortSignal.timeout(2000) });
    _apiAvailable = res.ok && isJsonResponse(res);
  } catch {
    _apiAvailable = false;
  }
  return _apiAvailable;
}

export async function fetchPhotos(params: {
  query?: string;
  folder?: string;
  dateFrom?: string;
  dateTo?: string;
  type?: string;
  limit?: number;
  offset?: number;
  sort?: string;
  order?: 'asc' | 'desc';
  seed?: string;
}): Promise<{ items: Photo[]; total: number }> {
  if (!(await isApiAvailable())) {
    // Fallback to mock data with client-side filtering
    let photos = [...mockPhotos];

    if (params.folder) {
      photos = photos.filter((p) => p.folder.startsWith(params.folder!));
    }
    if (params.query) {
      const q = params.query.toLowerCase();
      photos = photos.filter((p) =>
        p.filename.toLowerCase().includes(q) ||
        p.metadata.location?.toLowerCase().includes(q) ||
        p.metadata.camera?.toLowerCase().includes(q) ||
        p.metadata.dateTaken?.includes(q) ||
        p.folder.toLowerCase().includes(q) ||
        p.type.toLowerCase().includes(q)
      );
    }
    if (params.dateFrom) {
      photos = photos.filter((p) => p.metadata.dateTaken && p.metadata.dateTaken >= params.dateFrom!);
    }
    if (params.dateTo) {
      photos = photos.filter((p) => p.metadata.dateTaken && p.metadata.dateTaken <= params.dateTo!);
    }
    if (params.type) {
      photos = photos.filter((p) => p.type === params.type);
    }

    const total = photos.length;
    const offset = params.offset || 0;
    const limit = params.limit || 200;
    return { items: photos.slice(offset, offset + limit), total };
  }

  const searchParams = new URLSearchParams();
  if (params.query) searchParams.set('q', params.query);
  if (params.folder) searchParams.set('folder', params.folder);
  if (params.dateFrom) searchParams.set('date_from', params.dateFrom);
  if (params.dateTo) searchParams.set('date_to', params.dateTo);
  if (params.type) searchParams.set('type', params.type);
  if (params.limit) searchParams.set('limit', String(params.limit));
  if (params.offset) searchParams.set('offset', String(params.offset));
  if (params.sort) searchParams.set('sort', params.sort);
  if (params.order) searchParams.set('order', params.order);
  if (params.seed) searchParams.set('seed', params.seed);

  return fetchJson(`${API_BASE}/photos?${searchParams}`);
}

export async function fetchFolders(): Promise<Folder[]> {
  if (!(await isApiAvailable())) return mockFolderTree;

  return fetchJson(`${API_BASE}/folders`);
}

export async function fetchStats(): Promise<any> {
  if (!(await isApiAvailable())) return null;

  return fetchJson(`${API_BASE}/stats`);
}

export interface MapCluster {
  id: string;
  label: string;
  country: string | null;
  city: string | null;
  lat: number;
  lng: number;
  count: number;
  thumbnailUrl: string | null;
}

export async function fetchMapPhotos(params: {
  query?: string;
  folder?: string;
  limit?: number;
}): Promise<{ items: Photo[]; total: number }> {
  if (!(await isApiAvailable())) {
    let photos = [...mockPhotos];

    if (params.folder) {
      photos = photos.filter((p) => p.folder.startsWith(params.folder!));
    }
    if (params.query) {
      const q = params.query.toLowerCase();
      photos = photos.filter((p) =>
        p.filename.toLowerCase().includes(q) ||
        p.metadata.location?.toLowerCase().includes(q) ||
        p.metadata.camera?.toLowerCase().includes(q) ||
        p.folder.toLowerCase().includes(q)
      );
    }

    photos = photos.filter((p) => p.metadata.gpsLat != null && p.metadata.gpsLng != null);
    const limit = params.limit || 20000;
    return { items: photos.slice(0, limit), total: photos.length };
  }

  const searchParams = new URLSearchParams();
  if (params.query) searchParams.set('q', params.query);
  if (params.folder) searchParams.set('folder', params.folder);
  if (params.limit) searchParams.set('limit', String(params.limit));

  return fetchJson(`${API_BASE}/map-photos?${searchParams}`);
}

export async function fetchMapClusters(params: {
  query?: string;
  folder?: string;
  country?: string;
  city?: string;
}): Promise<{ clusters: MapCluster[]; total: number }> {
  if (!(await isApiAvailable())) {
    return { clusters: [], total: 0 };
  }
  const searchParams = new URLSearchParams();
  if (params.query) searchParams.set('q', params.query);
  if (params.folder) searchParams.set('folder', params.folder);
  if (params.country) searchParams.set('country', params.country);
  if (params.city) searchParams.set('city', params.city);

  return fetchJson(`${API_BASE}/map-clusters?${searchParams}`);
}

export async function fetchMapCountries(): Promise<{ name: string; count: number }[]> {
  if (!(await isApiAvailable())) return [];
  return fetchJson(`${API_BASE}/map-countries`);
}

export async function fetchMapCities(country?: string): Promise<{ name: string; count: number }[]> {
  if (!(await isApiAvailable())) return [];
  const params = country ? `?country=${encodeURIComponent(country)}` : '';
  return fetchJson(`${API_BASE}/map-cities${params}`);
}

export async function triggerReindex(): Promise<{ message: string }> {
  return fetchJson(`${API_BASE}/reindex?full=true`, { method: 'POST' });
}

export async function triggerQuickReindex(): Promise<{ message: string }> {
  return fetchJson(`${API_BASE}/reindex?quick=true&full=false`, { method: 'POST' });
}

export async function fetchIndexStatus(): Promise<{
  running: boolean;
  progress: number;
  total: number;
  last_run: string | null;
}> {
  if (!(await isApiAvailable())) {
    return { running: false, progress: 0, total: 0, last_run: null };
  }
  return fetchJson(`${API_BASE}/index-status`);
}

export async function fetchDuplicates(): Promise<{
  groups: { hash: string; photos: Photo[] }[];
  totalGroups: number;
  totalDuplicates: number;
}> {
  if (!(await isApiAvailable())) {
    return { groups: [], totalGroups: 0, totalDuplicates: 0 };
  }
  return fetchJson(`${API_BASE}/duplicates`);
}

export async function deletePhotos(ids: string[]): Promise<{ deleted: number }> {
  return fetchJson(`${API_BASE}/photos/delete`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ids }),
  });
}

export async function fetchTrash(): Promise<{
  items: { id: string; filename: string; originalPath: string; folder: string; type: string; width: number; height: number; thumbnailUrl: string | null; fileSize: number; deletedAt: string; metadata: { dateTaken: string | null; location: string | null; camera: string | null } }[];
  total: number;
}> {
  if (!(await isApiAvailable())) return { items: [], total: 0 };
  return fetchJson(`${API_BASE}/trash`);
}

export async function restoreFromTrash(ids: string[]): Promise<{ restored: number }> {
  return fetchJson(`${API_BASE}/trash/restore`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ids }),
  });
}

export async function emptyTrash(ids?: string[]): Promise<{ deleted: number }> {
  return fetchJson(`${API_BASE}/trash/empty`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ids: ids || null }),
  });
}

export async function fetchCleanup(): Promise<{
  screenshots: Photo[];
  shortVideos: Photo[];
  largeVideos: Photo[];
  similarGroups: Photo[][];
  similarVideoGroups: Photo[][];
  duplicateGroups: Photo[][];
  summary: {
    screenshotCount: number;
    screenshotSize: number;
    shortVideoCount: number;
    shortVideoSize: number;
    largeVideoCount: number;
    largeVideoSize: number;
    similarGroupCount: number;
    similarPhotoCount: number;
    similarVideoGroupCount: number;
    similarVideoCount: number;
    similarVideoSize: number;
    duplicateGroupCount: number;
    duplicatePhotoCount: number;
    duplicateSize: number;
  };
}> {
  if (!(await isApiAvailable())) {
    return {
      screenshots: [], shortVideos: [], largeVideos: [], similarGroups: [], similarVideoGroups: [], duplicateGroups: [],
      summary: {
        screenshotCount: 0, screenshotSize: 0, shortVideoCount: 0, shortVideoSize: 0,
        largeVideoCount: 0, largeVideoSize: 0, similarGroupCount: 0, similarPhotoCount: 0,
        similarVideoGroupCount: 0, similarVideoCount: 0, similarVideoSize: 0,
        duplicateGroupCount: 0, duplicatePhotoCount: 0, duplicateSize: 0,
      },
    };
  }
  return fetchJson(`${API_BASE}/cleanup`);
}

// ── Albums ────────────────────────────────────────────────────────

export interface Album {
  id: string;
  name: string;
  description: string;
  photoCount: number;
  coverUrl: string | null;
  createdAt: string;
  updatedAt: string;
}

export async function fetchAlbums(): Promise<{ items: Album[] }> {
  if (!(await isApiAvailable())) return { items: [] };
  return fetchJson(`${API_BASE}/albums`);
}

export async function createAlbum(name: string, description = ''): Promise<{ id: string; name: string }> {
  return fetchJson(`${API_BASE}/albums`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name, description }),
  });
}

export async function updateAlbum(albumId: string, name: string, description = '', coverPhotoId?: string): Promise<void> {
  await fetchJson(`${API_BASE}/albums/${albumId}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name, description, cover_photo_id: coverPhotoId || undefined }),
  });
}

export async function deleteAlbum(albumId: string): Promise<void> {
  await fetchJson(`${API_BASE}/albums/${albumId}`, { method: 'DELETE' });
}

export async function fetchAlbumPhotos(albumId: string, limit = 500, offset = 0): Promise<{ items: Photo[]; total: number }> {
  return fetchJson(`${API_BASE}/albums/${albumId}/photos?limit=${limit}&offset=${offset}`);
}

export async function addPhotosToAlbum(albumId: string, photoIds: string[]): Promise<void> {
  await fetchJson(`${API_BASE}/albums/${albumId}/photos`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ photo_ids: photoIds }),
  });
}

export async function removePhotosFromAlbum(albumId: string, photoIds: string[]): Promise<void> {
  await fetchJson(`${API_BASE}/albums/${albumId}/photos/remove`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ photo_ids: photoIds }),
  });
}

// ── Recently added ────────────────────────────────────────────────

export async function fetchRecentPhotos(limit = 200): Promise<{ items: Photo[]; total: number }> {
  if (!(await isApiAvailable())) return { items: [], total: 0 };
  return fetchJson(`${API_BASE}/recent?limit=${limit}`);
}

export async function fetchSettings(): Promise<Record<string, string>> {
  if (!(await isApiAvailable())) return {};
  return fetchJson(`${API_BASE}/settings`);
}

export async function updateSetting(key: string, value: string): Promise<void> {
  await fetchJson(`${API_BASE}/settings/${key}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ value }),
  });
}

export { isApiAvailable };

// ---------- Login ----------

export interface AuthStatus {
  enabled: boolean;
  authenticated: boolean;
  username: string | null;
}

/** Returns null if the backend can't be reached (e.g. frontend-only dev mode). */
export async function fetchAuthStatus(): Promise<AuthStatus | null> {
  try {
    const res = await fetch(`${API_BASE}/auth/status`, { cache: 'no-store' });
    if (!res.ok || !isJsonResponse(res)) return null;
    return res.json();
  } catch {
    return null;
  }
}

/** remember = "Keep me signed in" on this device. */
export async function login(username: string, password: string, remember = false): Promise<{ ok: boolean; error?: string }> {
  try {
    const res = await fetch(`${API_BASE}/auth/login`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username, password, remember }),
    });
    if (res.ok) return { ok: true };
    const body = isJsonResponse(res) ? await res.json().catch(() => null) : null;
    return { ok: false, error: body?.detail || 'Login failed' };
  } catch {
    return { ok: false, error: "Can't reach ImgVault. Is the container running?" };
  }
}

/** Ends the session and wipes this browser's offline caches (thumbnails etc.). */
export async function logout(): Promise<void> {
  try {
    await fetch(`${API_BASE}/auth/logout`, { method: 'POST' });
  } catch { /* still clear local data below */ }
  try {
    if ('caches' in window) {
      const keys = await caches.keys();
      await Promise.all(keys.map((k) => caches.delete(k)));
    }
  } catch { /* ignore */ }
}

async function postAuth(path: string, method: string, body: unknown): Promise<{ ok: boolean; error?: string }> {
  try {
    const res = await fetch(`${API_BASE}/auth/${path}`, {
      method,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    if (res.status === 401) {
      window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
      return { ok: false, error: 'Your session has expired. Please sign in again.' };
    }
    if (res.ok) return { ok: true };
    const data = isJsonResponse(res) ? await res.json().catch(() => null) : null;
    return { ok: false, error: data?.detail || 'Something went wrong' };
  } catch {
    return { ok: false, error: "Can't reach ImgVault. Is the container running?" };
  }
}

/** Turn the login on (only works while no login exists). Signs this device in. */
export const setupLogin = async (username: string, password: string) => {
  const result = await postAuth('setup', 'POST', { username, password });
  if (result.ok) window.dispatchEvent(new Event(AUTH_CHANGED_EVENT));
  return result;
};

/** Change username and/or password. Leave newPassword empty to keep the current one. */
export const changeLogin = (currentPassword: string, username: string, newPassword?: string) =>
  postAuth('credentials', 'PUT', { current_password: currentPassword, username, new_password: newPassword || null });

/** Turn the login off. */
export const disableLogin = async (currentPassword: string) => {
  const result = await postAuth('disable', 'POST', { current_password: currentPassword });
  if (result.ok) window.dispatchEvent(new Event(AUTH_CHANGED_EVENT));
  return result;
};

/**
 * Tells the server you're still using the app, which pushes the 30-minute idle deadline back.
 * Returns false (and shows the login page) if the session has already ended.
 */
export async function sendActivity(): Promise<boolean> {
  try {
    const res = await fetch(`${API_BASE}/auth/activity`, { method: 'POST', cache: 'no-store' });
    if (res.status === 401) {
      window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
      return false;
    }
    return true;
  } catch {
    return true;   // server unreachable: not a reason to lock
  }
}

// ── Uploads ───────────────────────────────────────────────────────

/** Like fetchJson, but surfaces the server's own error message ("Unsupported file type", ...). */
async function uploadApi<T>(input: string, init?: RequestInit): Promise<T> {
  const res = await fetch(input, init);
  if (res.status === 401) {
    window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
    throw new Error('Not logged in');
  }
  const body = isJsonResponse(res) ? await res.json().catch(() => null) : null;
  if (!res.ok) throw new Error(body?.detail || `Request failed: ${res.status}`);
  if (res.status !== 204 && body === null) {
    throw new Error('API returned non-JSON response');
  }
  return body as T;
}

/** Every folder in the library on disk, including empty ones. Paths are relative, '' = top level. */
export async function fetchLibraryFolders(): Promise<string[]> {
  if (!(await isApiAvailable())) return [];
  const res = await uploadApi<{ folders: string[] }>(`${API_BASE}/upload/folders`);
  return res.folders;
}

export async function createLibraryFolder(parent: string, name: string): Promise<string> {
  const res = await uploadApi<{ path: string }>(`${API_BASE}/upload/folders`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ parent, name }),
  });
  return res.path;
}

export interface UploadResult {
  path: string;
  filename: string;
  photo: Photo | null;
}

/**
 * Upload one file into a library folder. The body is the raw file (streamed to disk on the
 * server). Uses XHR rather than fetch so we get upload progress.
 */
export function uploadFile(
  file: File,
  folder: string,
  onProgress?: (fraction: number) => void,
  signal?: AbortSignal,
): Promise<UploadResult> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException('Upload cancelled', 'AbortError'));
      return;
    }
    const params = new URLSearchParams({ filename: file.name, folder });
    if (file.lastModified) params.set('last_modified', String(file.lastModified));
    const xhr = new XMLHttpRequest();
    const onAbort = () => xhr.abort();
    const cleanup = () => signal?.removeEventListener('abort', onAbort);
    xhr.open('POST', `${API_BASE}/upload?${params}`);
    xhr.setRequestHeader('Content-Type', 'application/octet-stream');
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable && onProgress) onProgress(e.loaded / e.total);
    };
    xhr.onload = () => {
      cleanup();
      let body: { detail?: string } | null = null;
      try { body = JSON.parse(xhr.responseText); } catch { /* not JSON */ }
      if (xhr.status === 401) {
        window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
        reject(new Error('Not logged in'));
      } else if (xhr.status >= 200 && xhr.status < 300 && body) {
        resolve(body as unknown as UploadResult);
      } else if (xhr.status === 413) {
        reject(new Error('File is too large for the server'));
      } else {
        reject(new Error(body?.detail || `Upload failed (${xhr.status})`));
      }
    };
    xhr.onerror = () => {
      cleanup();
      reject(new Error('Network error'));
    };
    xhr.onabort = () => {
      cleanup();
      reject(new DOMException('Upload cancelled', 'AbortError'));
    };
    signal?.addEventListener('abort', onAbort, { once: true });
    xhr.send(file);
  });
}

export type DownloadStatus = 'queued' | 'downloading' | 'processing' | 'done' | 'error' | 'cancelled';

export type RedditMediaType = 'all' | 'videos' | 'images';

/** Progress of a job that downloads everything a Reddit user has posted. */
export interface RedditProgress {
  user: string;
  postsChecked: number;
  filesSaved: number;
  alreadyDownloaded: number;
  /** Unavailable links (deleted, removed, not a photo/video) */
  skipped: number;
  failed: number;
  /** Crossposts, reposts and files whose exact content was already in the library */
  duplicates: number;
  /** Title of the post being downloaded right now */
  current: string | null;
  /** Optional cutoff in days applied when starting the job */
  maxAgeDays?: number | null;
  /** Media filter applied when starting the job */
  mediaType?: RedditMediaType;
  /** Started by the folder's Reddit schedule rather than by hand */
  scheduled?: boolean;
}

export interface DownloadJob {
  id: string;
  /** 'reddit' when the link was a Reddit profile */
  kind: 'link' | 'reddit';
  reddit: RedditProgress | null;
  url: string;
  folder: string;
  status: DownloadStatus;
  progress: number;
  downloadedBytes: number;
  totalBytes: number | null;
  speed: number | null;
  eta: number | null;
  title: string | null;
  error: string | null;
  photoIds: string[];
  /** Library paths saved (the latest 50 for a Reddit profile) */
  files: string[];
  createdAt: string;
}

export interface RedditDownloadOptions {
  userSubfolder?: boolean;
  maxAgeDays?: number | null;
  mediaType?: RedditMediaType;
}

/**
 * Download a video (YouTube and other sites, via yt-dlp) or a direct media link into a folder.
 * A Reddit profile link downloads everything that user has posted, into a subfolder named after them.
 */
export async function startUrlDownload(
  url: string,
  folder: string,
  /** Reddit profiles: options or legacy boolean for userSubfolder */
  options: boolean | RedditDownloadOptions = true,
): Promise<DownloadJob> {
  const opts: RedditDownloadOptions = typeof options === 'boolean' ? { userSubfolder: options } : options;
  return uploadApi(`${API_BASE}/upload/url`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      url,
      folder,
      user_subfolder: opts.userSubfolder ?? true,
      max_age_days: opts.maxAgeDays ?? null,
      media_type: opts.mediaType ?? 'all',
    }),
  });
}

/** Reddit login used for profile downloads: cookies exported from the user's browser. */
export interface RedditLogin {
  signedIn: boolean;
  /** Account name, when Reddit could be asked at the time the cookies were saved */
  user: string | null;
  savedAt: string | null;
  /** REDDIT_CLIENT_ID / _SECRET are set on the container; they are used instead of cookies */
  usingApiApp: boolean;
}

export async function fetchRedditLogin(): Promise<RedditLogin> {
  return uploadApi(`${API_BASE}/reddit/login`);
}

/** Save a cookies export (cookies.txt or JSON), as a file or pasted text. Checked with Reddit first. */
export async function saveRedditLogin(cookies: File | string): Promise<RedditLogin> {
  return uploadApi(`${API_BASE}/reddit/login`, {
    method: 'POST',
    headers: { 'Content-Type': 'text/plain' },
    body: typeof cookies === 'string' ? cookies : await cookies.text(),
  });
}

export async function removeRedditLogin(): Promise<RedditLogin> {
  return uploadApi(`${API_BASE}/reddit/login`, { method: 'DELETE' });
}

export async function fetchDownloadJobs(): Promise<DownloadJob[]> {
  if (!(await isApiAvailable())) return [];
  const res = await uploadApi<{ items: DownloadJob[] }>(`${API_BASE}/upload/jobs`);
  return res.items;
}

/** Cancels a running download, or removes a finished one from the list. */
export async function cancelDownloadJob(id: string): Promise<void> {
  await uploadApi(`${API_BASE}/upload/jobs/${id}`, { method: 'DELETE' });
}

// ── Folders kept in sync with a Reddit profile ──────────────────────

export type RedditFrequency = '6h' | 'daily' | 'weekly';

export const REDDIT_FREQUENCY_LABELS: Record<RedditFrequency, string> = {
  '6h': 'Every 6 hours',
  daily: 'Daily',
  weekly: 'Weekly',
};

export interface RedditSubscription {
  id: string;
  /** Library folder the posts are saved into ('' = top level) */
  folder: string;
  user: string;
  frequency: RedditFrequency;
  mediaType: RedditMediaType;
  initialMaxAgeDays: number | null;
  enabled: boolean;
  createdAt: string;
  /** null while paused */
  nextRunAt: string | null;
  lastRunAt: string | null;
  lastSuccessAt: string | null;
  lastStatus: 'running' | 'queued' | 'done' | 'error' | 'cancelled' | 'skipped' | 'interrupted' | null;
  lastError: string | null;
  /** New files saved by the last run */
  lastFiles: number | null;
  /** The download job of the run in progress */
  jobId: string | null;
}

export interface NewRedditSubscription {
  /** Username, u/name or profile link */
  user: string;
  folder: string;
  userSubfolder?: boolean;
  frequency: RedditFrequency;
  mediaType?: RedditMediaType;
  /** First run only: posts from the last N days (null = everything) */
  initialMaxAgeDays?: number | null;
  /** Start the first download straight away (default) */
  runNow?: boolean;
}

export async function fetchRedditSubscriptions(): Promise<RedditSubscription[]> {
  if (!(await isApiAvailable())) return [];
  const res = await uploadApi<{ items: RedditSubscription[] }>(`${API_BASE}/reddit/subscriptions`);
  return res.items;
}

export async function createRedditSubscription(sub: NewRedditSubscription): Promise<RedditSubscription> {
  return uploadApi(`${API_BASE}/reddit/subscriptions`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      user: sub.user,
      folder: sub.folder,
      user_subfolder: sub.userSubfolder ?? true,
      frequency: sub.frequency,
      media_type: sub.mediaType ?? 'all',
      initial_max_age_days: sub.initialMaxAgeDays ?? null,
      run_now: sub.runNow ?? true,
    }),
  });
}

export async function updateRedditSubscription(
  id: string,
  changes: { frequency?: RedditFrequency; enabled?: boolean; mediaType?: RedditMediaType },
): Promise<RedditSubscription> {
  return uploadApi(`${API_BASE}/reddit/subscriptions/${id}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ frequency: changes.frequency, enabled: changes.enabled, media_type: changes.mediaType }),
  });
}

/** Unlink the folder. Files already downloaded stay in the library. */
export async function deleteRedditSubscription(id: string): Promise<void> {
  await uploadApi(`${API_BASE}/reddit/subscriptions/${id}`, { method: 'DELETE' });
}

/** Check for new posts now instead of waiting for the schedule. */
export async function runRedditSubscription(id: string): Promise<RedditSubscription> {
  return uploadApi(`${API_BASE}/reddit/subscriptions/${id}/run`, { method: 'POST' });
}
