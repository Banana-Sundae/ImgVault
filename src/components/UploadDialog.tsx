import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Upload, Folder as FolderIcon, FolderPlus, ChevronsUpDown, Check, X, Link2, Loader2,
  ImageIcon, Film, CheckCircle2, AlertCircle, RotateCcw, UserRound,
} from 'lucide-react';
import { toast } from 'sonner';
import { cn } from '@/lib/utils';
import {
  Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle,
} from '@/components/ui/dialog';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import {
  Command, CommandEmpty, CommandGroup, CommandInput, CommandItem, CommandList,
} from '@/components/ui/command';
import { Input } from '@/components/ui/input';
import { Button } from '@/components/ui/button';
import { Progress } from '@/components/ui/progress';
import { Checkbox } from '@/components/ui/checkbox';
import {
  fetchLibraryFolders, createLibraryFolder, uploadFile, startUrlDownload,
  fetchDownloadJobs, cancelDownloadJob, type DownloadJob, type RedditMediaType,
  fetchRedditLogin, saveRedditLogin, removeRedditLogin, type RedditLogin,
  createRedditSubscription, REDDIT_FREQUENCY_LABELS, type RedditFrequency,
} from '@/lib/api-client';

// Keep in step with IMAGE_EXTENSIONS / VIDEO_EXTENSIONS in backend/indexer.py
const IMAGE_EXT = ['.jpg', '.jpeg', '.png', '.gif', '.bmp', '.webp', '.tiff', '.tif', '.heic', '.heif', '.avif'];
const VIDEO_EXT = ['.mp4', '.mov', '.avi', '.mkv', '.webm', '.m4v', '.wmv', '.flv'];
const ACCEPT = ['image/*', 'video/*', ...IMAGE_EXT, ...VIDEO_EXT].join(',');
const PARALLEL_UPLOADS = 2;

function extOf(name: string) {
  const i = name.lastIndexOf('.');
  return i >= 0 ? name.slice(i).toLowerCase() : '';
}

function isSupported(name: string) {
  const ext = extOf(name);
  return IMAGE_EXT.includes(ext) || VIDEO_EXT.includes(ext);
}

function formatBytes(n: number | null | undefined) {
  if (!n) return '';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(i > 1 ? 1 : 0)} ${units[i]}`;
}

/** The sidebar calls the top level "Root"; uploads use '' for it. */
function toUploadFolder(sidebarFolder: string | null | undefined) {
  return !sidebarFolder || sidebarFolder === 'Root' ? '' : sidebarFolder;
}

/** The username when the link is a Reddit profile (not a single post). Matches backend/reddit_dl.py. */
const REDDIT_PROFILE = /^(?:https?:\/\/)?(?:[\w-]+\.)?reddit\.com\/(?:u|user)\/([\w-]{2,30})\/?(?:(?:submitted|posts|overview)\/?)?(?:[?#].*)?$/i;

function redditProfileUser(url: string): string | null {
  return REDDIT_PROFILE.exec(url.trim())?.[1] ?? null;
}

function plural(n: number, word: string) {
  return `${n.toLocaleString()} ${word}${n === 1 ? '' : 's'}`;
}

function folderLabel(path: string) {
  return path ? path.split('/').join(' / ') : 'Library (top level)';
}

// ── Folder picker ─────────────────────────────────────────────────

function FolderPicker({ folders, value, onChange, onCreated, disabled }: {
  folders: string[];
  value: string;
  onChange: (path: string) => void;
  onCreated: (path: string) => void;
  disabled?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [creating, setCreating] = useState(false);
  const [newName, setNewName] = useState('');
  const [busy, setBusy] = useState(false);

  const handleCreate = async () => {
    const name = newName.trim();
    if (!name || busy) return;
    setBusy(true);
    try {
      const path = await createLibraryFolder(value, name);
      onCreated(path);
      toast.success(`Created folder “${folderLabel(path)}”`);
      setNewName('');
      setCreating(false);
    } catch (e) {
      toast.error(e instanceof Error ? e.message : 'Could not create folder');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-2">
      <label className="text-xs font-medium text-muted-foreground">Save to folder</label>
      <div className="flex gap-2">
        <Popover open={open} onOpenChange={setOpen}>
          <PopoverTrigger asChild>
            <Button
              variant="outline"
              role="combobox"
              aria-expanded={open}
              disabled={disabled}
              className="flex-1 min-w-0 justify-between font-normal h-9"
            >
              <span className="flex items-center gap-2 min-w-0">
                <FolderIcon className="h-4 w-4 shrink-0 text-accent" />
                <span className="truncate">{folderLabel(value)}</span>
              </span>
              <ChevronsUpDown className="h-3.5 w-3.5 shrink-0 opacity-50" />
            </Button>
          </PopoverTrigger>
          <PopoverContent className="p-0 w-[var(--radix-popover-trigger-width)] min-w-[16rem]" align="start">
            <Command>
              <CommandInput placeholder="Find a folder…" />
              <CommandList className="max-h-64">
                <CommandEmpty>No folder found.</CommandEmpty>
                <CommandGroup>
                  {['', ...folders].map((path) => {
                    const depth = path ? path.split('/').length : 0;
                    const name = path ? path.split('/').pop() : 'Library (top level)';
                    return (
                      <CommandItem
                        key={path || '/'}
                        value={path || 'library top level root'}
                        onSelect={() => { onChange(path); setOpen(false); }}
                        className="text-xs"
                      >
                        <span style={{ paddingLeft: `${Math.max(depth - 1, 0) * 14}px` }} className="flex items-center gap-2 min-w-0 flex-1">
                          <FolderIcon className="h-3.5 w-3.5 shrink-0 text-accent" />
                          <span className="truncate">{name}</span>
                        </span>
                        <Check className={cn('h-3.5 w-3.5 ml-2', value === path ? 'opacity-100' : 'opacity-0')} />
                      </CommandItem>
                    );
                  })}
                </CommandGroup>
              </CommandList>
            </Command>
          </PopoverContent>
        </Popover>
        <Button
          variant="outline"
          size="icon"
          className="h-9 w-9 shrink-0"
          onClick={() => setCreating((c) => !c)}
          disabled={disabled}
          aria-label="New folder"
          title="New folder"
        >
          <FolderPlus className="h-4 w-4" />
        </Button>
      </div>
      {creating && (
        <div className="flex gap-2 fade-in">
          <Input
            autoFocus
            placeholder={`New folder in ${value ? value.split('/').pop() : 'top level'}…`}
            value={newName}
            onChange={(e) => setNewName(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') handleCreate();
              if (e.key === 'Escape') { e.stopPropagation(); setCreating(false); }
            }}
            className="h-8 text-xs"
          />
          <Button size="sm" className="h-8 text-xs" onClick={handleCreate} disabled={!newName.trim() || busy}>
            {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : 'Create'}
          </Button>
        </div>
      )}
    </div>
  );
}

// ── File uploads ──────────────────────────────────────────────────

type ItemStatus = 'pending' | 'uploading' | 'done' | 'error' | 'cancelled';

interface UploadItem {
  key: string;
  file: File;
  folder: string;
  status: ItemStatus;
  progress: number;
  error?: string;
  savedAs?: string;
}

function StatusIcon({ status }: { status: ItemStatus | DownloadJob['status'] }) {
  if (status === 'done') return <CheckCircle2 className="h-4 w-4 text-primary shrink-0" />;
  if (status === 'error') return <AlertCircle className="h-4 w-4 text-destructive shrink-0" />;
  if (status === 'uploading' || status === 'downloading' || status === 'processing') {
    return <Loader2 className="h-4 w-4 animate-spin text-primary shrink-0" />;
  }
  return null;
}

// ── Reddit login ──────────────────────────────────────────────────

/**
 * Reddit blocks most downloads without a login, and new API apps need Reddit's approval,
 * so we sign in with cookies exported from the user's own browser.
 */
function RedditLoginControl() {
  const [login, setLogin] = useState<RedditLogin | null>(null);
  const [busy, setBusy] = useState(false);
  const [showHelp, setShowHelp] = useState(false);
  const [pasting, setPasting] = useState(false);
  const [pasted, setPasted] = useState('');
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => { fetchRedditLogin().then(setLogin).catch(() => setLogin(null)); }, []);

  const handleSave = async (cookies: File | string) => {
    setBusy(true);
    try {
      const next = await saveRedditLogin(cookies);
      setLogin(next);
      setShowHelp(false);
      setPasting(false);
      setPasted('');
      toast.success(next.user ? `Signed in to Reddit as u/${next.user}` : 'Reddit login saved');
    } catch (e) {
      toast.error(e instanceof Error ? e.message : 'Could not save the Reddit login');
    } finally {
      setBusy(false);
    }
  };

  const handleRemove = async () => {
    setBusy(true);
    try {
      setLogin(await removeRedditLogin());
      toast.success('Reddit login removed');
    } catch (e) {
      toast.error(e instanceof Error ? e.message : 'Could not remove the Reddit login');
    } finally {
      setBusy(false);
    }
  };

  if (!login) return null;
  if (login.usingApiApp) {
    return <p className="text-[11px] text-muted-foreground">Signed in to Reddit with the app set in the container settings.</p>;
  }

  return (
    <div className="space-y-1.5 border-t border-border/60 pt-1.5">
      <div className="flex items-center gap-2 text-[11px]">
        {login.signedIn ? (
          <span className="flex items-center gap-1.5 text-foreground min-w-0">
            <CheckCircle2 className="h-3.5 w-3.5 text-primary shrink-0" />
            <span className="truncate">{login.user ? <>Signed in to Reddit as <span className="font-medium">u/{login.user}</span></> : 'Reddit login saved'}</span>
          </span>
        ) : (
          <span className="text-muted-foreground">Not signed in to Reddit — it usually blocks downloads without a login.</span>
        )}
        <div className="flex-1" />
        {busy && <Loader2 className="h-3.5 w-3.5 animate-spin text-muted-foreground shrink-0" />}
        <button type="button" className="text-primary hover:underline shrink-0" disabled={busy} onClick={() => inputRef.current?.click()}>
          {login.signedIn ? 'Change' : 'Sign in…'}
        </button>
        <button type="button" className="text-primary hover:underline shrink-0" disabled={busy} onClick={() => setPasting((v) => !v)}>
          Paste
        </button>
        {login.signedIn && (
          <button type="button" className="text-muted-foreground hover:text-foreground hover:underline shrink-0" disabled={busy} onClick={handleRemove}>
            Remove
          </button>
        )}
        <button type="button" className="text-muted-foreground hover:text-foreground hover:underline shrink-0" onClick={() => setShowHelp((v) => !v)}>
          How?
        </button>
      </div>
      <input
        ref={inputRef}
        type="file"
        accept=".txt,.json,text/plain,application/json"
        className="hidden"
        onChange={(e) => {
          const file = e.target.files?.[0];
          if (file) handleSave(file);
          e.target.value = '';
        }}
      />
      {pasting && (
        <div className="space-y-1.5 fade-in">
          <textarea
            autoFocus
            value={pasted}
            onChange={(e) => setPasted(e.target.value)}
            placeholder="Paste the exported Reddit cookies (JSON or cookies.txt)…"
            spellCheck={false}
            autoComplete="off"
            className="w-full h-20 rounded-md border border-input bg-background px-2 py-1.5 text-[11px] font-mono resize-none focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
          />
          <div className="flex justify-end gap-2">
            <Button variant="ghost" size="sm" className="h-7 text-xs" onClick={() => { setPasting(false); setPasted(''); }}>Cancel</Button>
            <Button size="sm" className="h-7 text-xs" disabled={!pasted.trim() || busy} onClick={() => handleSave(pasted)}>
              {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : 'Save login'}
            </Button>
          </div>
        </div>
      )}
      {showHelp && (
        <div className="text-[11px] text-muted-foreground space-y-1">
          <ol className="list-decimal pl-4 space-y-0.5">
            <li>In your browser, sign in on reddit.com.</li>
            <li>Install a cookie export extension, e.g. “Cookie-Editor” or “Get cookies.txt LOCALLY”. On Android, use Firefox: it runs Cookie-Editor too.</li>
            <li>On reddit.com, export the cookies: Cookie-Editor's <span className="text-foreground">Export → JSON</span> copies them, then click <span className="text-foreground">Paste</span> here. Or save them to a file and click <span className="text-foreground">Sign in…</span>.</li>
            <li>They're checked with Reddit, then kept privately on the server. An exported file is a login to your account: delete it afterwards.</li>
          </ol>
          <p>
            On a computer you can skip the extension: <span className="font-mono text-foreground">scripts/reddit_login.py</span> reads
            the login straight from Firefox (or Chrome on Mac/Linux) and sends it here. See the README.
          </p>
        </div>
      )}
    </div>
  );
}

// ── Reddit profile job ────────────────────────────────────────────

function RedditJobRow({ job, running, onCancel }: { job: DownloadJob; running: boolean; onCancel: () => void }) {
  const r = job.reddit!;
  const filterTags = [
    r.mediaType === 'videos' ? 'videos only' : r.mediaType === 'images' ? 'photos only' : '',
    r.scheduled ? 'auto' : '',
    r.maxAgeDays ? `last ${Math.ceil(r.maxAgeDays)}d` : '',
  ].filter(Boolean).join(' · ');
  const notes = [
    r.alreadyDownloaded ? `${r.alreadyDownloaded.toLocaleString()} posts already downloaded` : '',
    r.duplicates ? `${plural(r.duplicates, 'duplicate')} skipped` : '',
    r.skipped ? `${r.skipped.toLocaleString()} unavailable` : '',
  ].filter(Boolean).join(' · ');
  return (
    <div className="flex items-center gap-2 rounded-md bg-secondary/40 px-2 py-1.5">
      <UserRound className="h-4 w-4 text-muted-foreground shrink-0" />
      <div className="flex-1 min-w-0">
        <p className="text-xs truncate text-foreground" title={job.url}>
          u/{r.user}{' '}
          {filterTags && <span className="text-[10px] text-primary font-medium">({filterTags}) </span>}
          <span className="text-muted-foreground">→ {folderLabel(job.folder)}</span>
        </p>
        {job.status === 'queued' && <p className="text-[10px] text-muted-foreground">Waiting…</p>}
        {running && job.status !== 'queued' && (
          <>
            <p className="text-[10px] text-muted-foreground tabular-nums">
              {plural(r.filesSaved, 'file')} saved · {plural(r.postsChecked, 'post')} checked
              {r.duplicates ? ` · ${plural(r.duplicates, 'duplicate')} skipped` : ''}
            </p>
            {r.current && <p className="text-[10px] text-muted-foreground truncate" title={r.current}>{r.current}</p>}
          </>
        )}
        {job.status === 'done' && (
          <p className="text-[10px] text-muted-foreground truncate" title={notes}>
            {plural(r.filesSaved, 'new file')} from {plural(r.postsChecked, 'post')}{notes ? ` · ${notes}` : ''}
          </p>
        )}
        {r.failed > 0 && job.status !== 'error' && (
          <p className="text-[10px] text-destructive">{plural(r.failed, 'item')} failed — download again to retry</p>
        )}
        {job.status === 'error' && <p className="text-[10px] text-destructive line-clamp-2" title={job.error || ''}>{job.error}</p>}
        {job.status === 'cancelled' && (
          <p className="text-[10px] text-muted-foreground">Stopped after {plural(r.filesSaved, 'file')} — download again to continue</p>
        )}
      </div>
      <StatusIcon status={job.status} />
      <button
        onClick={onCancel}
        className="p-1 rounded hover:bg-secondary"
        aria-label={running ? 'Stop download' : 'Dismiss'}
        title={running ? 'Stop download' : 'Dismiss'}
      >
        <X className="h-3.5 w-3.5 text-muted-foreground" />
      </button>
    </div>
  );
}

// ── Dialog ────────────────────────────────────────────────────────

interface UploadDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Folder currently open in the sidebar — the default destination. */
  currentFolder: string | null;
  /** Called when new media has landed in the library, so views can refresh. */
  onUploaded: () => void;
  /** Reports whether uploads or downloads are still running (for a header indicator). */
  onBusyChange?: (busy: boolean) => void;
}

/**
 * Upload photos/videos from this device, or download them from a link (yt-dlp), into any
 * folder of the library. Lives outside the dialog content so transfers keep going and
 * finish properly when the dialog is closed.
 */
export default function UploadDialog({ open, onOpenChange, currentFolder, onUploaded, onBusyChange }: UploadDialogProps) {
  const [folders, setFolders] = useState<string[]>([]);
  const [folder, setFolder] = useState('');
  const [tab, setTab] = useState<'files' | 'url'>('files');

  // Each time the dialog opens: refresh folders and default to the folder being viewed
  useEffect(() => {
    if (!open) return;
    const wanted = toUploadFolder(currentFolder);
    fetchLibraryFolders()
      .then((list) => {
        setFolders(list);
        setFolder(wanted && !list.includes(wanted) ? '' : wanted);
      })
      .catch(() => setFolder(wanted));
  }, [open, currentFolder]);

  const handleFolderCreated = (path: string) => {
    setFolders((prev) => Array.from(new Set([...prev, path])).sort((a, b) => a.localeCompare(b, undefined, { sensitivity: 'base' })));
    setFolder(path);
  };

  // ── files ──
  const [items, setItems] = useState<UploadItem[]>([]);
  const [dragOver, setDragOver] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const controllers = useRef(new Map<string, AbortController>());
  const running = useRef(0);
  const finishedInBatch = useRef(0);
  const itemsRef = useRef(items);
  itemsRef.current = items;

  const patchItem = (key: string, patch: Partial<UploadItem>) =>
    setItems((prev) => prev.map((it) => (it.key === key ? { ...it, ...patch } : it)));

  const addFiles = (list: FileList | File[]) => {
    const files = Array.from(list);
    const ok = files.filter((f) => isSupported(f.name));
    const skipped = files.length - ok.length;
    if (skipped) toast.error(`${skipped} file(s) skipped — not a supported photo or video format`);
    if (!ok.length) return;
    setItems((prev) => [
      ...prev,
      ...ok.map((file) => ({
        key: `${file.name}-${file.size}-${file.lastModified}-${Math.random().toString(36).slice(2, 8)}`,
        file, folder, status: 'pending' as const, progress: 0,
      })),
    ]);
  };

  const pump = useCallback(() => {
    const queue = itemsRef.current.filter((it) => it.status === 'pending' && !controllers.current.has(it.key));
    while (running.current < PARALLEL_UPLOADS && queue.length) {
      const item = queue.shift()!;
      const ctrl = new AbortController();
      controllers.current.set(item.key, ctrl);
      running.current++;
      // mark synchronously in the ref so the next pump doesn't pick it again
      itemsRef.current = itemsRef.current.map((it) => (it.key === item.key ? { ...it, status: 'uploading' } : it));
      patchItem(item.key, { status: 'uploading', progress: 0, error: undefined });
      uploadFile(item.file, item.folder, (p) => patchItem(item.key, { progress: p }), ctrl.signal)
        .then((res) => {
          patchItem(item.key, { status: 'done', progress: 1, savedAs: res.path });
          finishedInBatch.current++;
        })
        .catch((e) => {
          if (e?.name === 'AbortError') patchItem(item.key, { status: 'cancelled' });
          else patchItem(item.key, { status: 'error', error: e instanceof Error ? e.message : 'Upload failed' });
        })
        .finally(() => {
          controllers.current.delete(item.key);
          running.current--;
          const stillQueued = itemsRef.current.some((it) => it.status === 'pending' && !controllers.current.has(it.key));
          if (running.current === 0 && !stillQueued) {
            if (finishedInBatch.current > 0) {
              toast.success(`Uploaded ${finishedInBatch.current} file(s)`);
              onUploaded();
            }
            finishedInBatch.current = 0;
          } else {
            pump();
          }
        });
    }
  }, [onUploaded]);

  const startUploads = () => {
    // Pending items go to the folder chosen now
    setItems((prev) => {
      const next = prev.map((it) => (it.status === 'pending' ? { ...it, folder } : it));
      itemsRef.current = next;
      return next;
    });
    pump();
  };

  const retry = (key: string) => {
    setItems((prev) => {
      const next = prev.map((it) => (it.key === key ? { ...it, status: 'pending' as const, progress: 0, error: undefined } : it));
      itemsRef.current = next;
      return next;
    });
    if (running.current > 0) pump(); // otherwise waits for the Upload button
  };

  const removeItem = (key: string) => {
    controllers.current.get(key)?.abort();
    itemsRef.current = itemsRef.current.filter((it) => it.key !== key);
    setItems((prev) => prev.filter((it) => it.key !== key));
  };

  // Abort any in-flight file uploads if the dialog unmounts (e.g., idle logout)
  useEffect(() => {
    const ctrls = controllers.current;
    return () => {
      ctrls.forEach((c) => c.abort());
      ctrls.clear();
    };
  }, []);

  const pendingCount = items.filter((it) => it.status === 'pending').length;
  const uploadingCount = items.filter((it) => it.status === 'uploading').length;
  const finishedCount = items.filter((it) => it.status === 'done' || it.status === 'cancelled').length;

  // ── URL downloads ──
  const [url, setUrl] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [jobs, setJobs] = useState<DownloadJob[]>([]);
  const jobStatus = useRef(new Map<string, DownloadJob['status']>());
  const jobFiles = useRef(new Map<string, number>());
  const lastLiveRefresh = useRef(0);
  const redditUser = redditProfileUser(url);
  const [userSubfolder, setUserSubfolder] = useState(true);
  const activeJobs = jobs.some((j) => j.status === 'queued' || j.status === 'downloading' || j.status === 'processing');

  const refreshJobs = useCallback(async () => {
    try {
      const list = await fetchDownloadJobs();
      let newlyDone = 0;
      let newFiles = false;
      for (const j of list) {
        const before = jobStatus.current.get(j.id);
        if (before && before !== j.status) {
          if (j.status === 'done') {
            newlyDone++;
            if (j.reddit) {
              toast.success(`u/${j.reddit.user}: ${plural(j.reddit.filesSaved, 'new file')} downloaded`);
            } else {
              toast.success(`Downloaded “${j.title || j.files[0] || j.url}”`);
            }
          }
          if (j.status === 'error') toast.error(`Download failed: ${j.error || j.url}`);
        }
        jobStatus.current.set(j.id, j.status);
        // A profile download saves files one by one; show them in the library as they arrive
        const saved = j.reddit?.filesSaved ?? 0;
        if (saved > (jobFiles.current.get(j.id) ?? 0)) newFiles = true;
        jobFiles.current.set(j.id, saved);
      }
      setJobs(list);
      if (newlyDone) {
        onUploaded();
      } else if (newFiles && Date.now() - lastLiveRefresh.current > 10_000) {
        lastLiveRefresh.current = Date.now();
        onUploaded();
      }
    } catch { /* ignore — next poll will retry */ }
  }, [onUploaded]);

  useEffect(() => { if (open) refreshJobs(); }, [open, refreshJobs]);
  useEffect(() => {
    if (!activeJobs) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const poll = async () => {
      await refreshJobs();
      if (!cancelled) timer = setTimeout(poll, 1000);
    };
    timer = setTimeout(poll, 1000);
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [activeJobs, refreshJobs]);

  const [redditPromptOpen, setRedditPromptOpen] = useState(false);
  const [redditRangeMode, setRedditRangeMode] = useState<'all' | 'days'>('all');
  const [redditDays, setRedditDays] = useState('30');
  const [redditMediaType, setRedditMediaType] = useState<RedditMediaType>('all');
  const [redditSchedule, setRedditSchedule] = useState<RedditFrequency | 'off'>('off');

  const startDownload = async (opts?: { maxAgeDays?: number | null; mediaType?: RedditMediaType }) => {
    const link = url.trim();
    if (!link || submitting) return;
    setSubmitting(true);
    try {
      const job = await startUrlDownload(link, folder, {
        userSubfolder,
        maxAgeDays: opts?.maxAgeDays ?? null,
        mediaType: opts?.mediaType ?? 'all',
      });
      jobStatus.current.set(job.id, job.status);
      setJobs((prev) => [job, ...prev]);
      setUrl('');
      setRedditPromptOpen(false);
    } catch (e) {
      toast.error(e instanceof Error ? e.message : 'Could not start download');
    } finally {
      setSubmitting(false);
    }
  };

  const handleDownload = () => {
    const link = url.trim();
    if (!link || submitting) return;
    if (redditUser) {
      setRedditPromptOpen(true);
      return;
    }
    startDownload();
  };

  const handleConfirmRedditDownload = () => {
    let maxAgeDays: number | null = null;
    if (redditRangeMode === 'days') {
      const parsed = Math.floor(Number(redditDays));
      if (!Number.isFinite(parsed) || parsed < 1 || parsed > 36500) {
        toast.error('Enter a valid number of days (1 or more)');
        return;
      }
      maxAgeDays = parsed;
    }
    if (redditSchedule === 'off') {
      startDownload({ maxAgeDays, mediaType: redditMediaType });
      return;
    }
    linkFolder(maxAgeDays, redditSchedule);
  };

  /** Link the folder to the profile: the schedule starts the first download now, then keeps it updated. */
  const linkFolder = async (maxAgeDays: number | null, frequency: RedditFrequency) => {
    if (submitting) return;
    setSubmitting(true);
    try {
      const sub = await createRedditSubscription({
        user: url.trim(), folder, userSubfolder, frequency,
        mediaType: redditMediaType, initialMaxAgeDays: maxAgeDays,
      });
      toast.success(`“${folderLabel(sub.folder)}” will be updated from u/${sub.user} ${REDDIT_FREQUENCY_LABELS[frequency].toLowerCase()}`, {
        description: 'Change or stop it in Settings → Reddit auto-downloads.',
      });
      setUrl('');
      setRedditSchedule('off');
      setRedditPromptOpen(false);
      refreshJobs();
    } catch (e) {
      toast.error(e instanceof Error ? e.message : 'Could not link the folder');
    } finally {
      setSubmitting(false);
    }
  };

  const handleCancelJob = async (job: DownloadJob) => {
    try {
      await cancelDownloadJob(job.id);
      if (job.status === 'done' || job.status === 'error' || job.status === 'cancelled') {
        setJobs((prev) => prev.filter((j) => j.id !== job.id));
      } else {
        refreshJobs();
      }
    } catch { /* already gone */ setJobs((prev) => prev.filter((j) => j.id !== job.id)); }
  };

  const busy = uploadingCount > 0 || activeJobs;
  useEffect(() => { onBusyChange?.(busy); }, [busy, onBusyChange]);

  const totalUploadProgress = useMemo(() => {
    const active = items.filter((it) => it.status !== 'cancelled' && it.status !== 'error');
    const total = active.reduce((s, it) => s + it.file.size, 0);
    if (!total) return 0;
    return active.reduce((s, it) => s + it.file.size * (it.status === 'done' ? 1 : it.status === 'uploading' ? it.progress : 0), 0) / total;
  }, [items]);

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg max-h-[90dvh] flex flex-col gap-4 overflow-hidden">
        <DialogHeader>
          <DialogTitle>Add to library</DialogTitle>
          <DialogDescription>
            Photos and videos are saved into your library folders and indexed straight away.
          </DialogDescription>
        </DialogHeader>

        <FolderPicker
          folders={folders}
          value={folder}
          onChange={setFolder}
          onCreated={handleFolderCreated}
        />

        <Tabs value={tab} onValueChange={(v) => setTab(v as 'files' | 'url')} className="flex flex-col min-h-0 flex-1">
          <TabsList className="grid grid-cols-2 w-full">
            <TabsTrigger value="files" className="gap-1.5 text-xs"><Upload className="h-3.5 w-3.5" />Files</TabsTrigger>
            <TabsTrigger value="url" className="gap-1.5 text-xs"><Link2 className="h-3.5 w-3.5" />From link</TabsTrigger>
          </TabsList>

          {/* Files */}
          <TabsContent value="files" className="flex flex-col gap-3 min-h-0 flex-1 data-[state=inactive]:hidden">
            <button
              type="button"
              onClick={() => fileInputRef.current?.click()}
              onDragOver={(e) => { e.preventDefault(); setDragOver(true); }}
              onDragLeave={() => setDragOver(false)}
              onDrop={(e) => {
                e.preventDefault();
                setDragOver(false);
                if (e.dataTransfer.files?.length) addFiles(e.dataTransfer.files);
              }}
              className={cn(
                'w-full rounded-lg border-2 border-dashed px-4 py-6 text-center transition-colors',
                dragOver ? 'border-primary bg-primary/5' : 'border-border hover:border-primary/50 hover:bg-secondary/40',
              )}
            >
              <Upload className="h-6 w-6 mx-auto mb-2 text-muted-foreground" />
              <p className="text-sm text-foreground">Drop photos and videos here, or <span className="text-primary font-medium">browse</span></p>
              <p className="text-[11px] text-muted-foreground mt-1">JPG, PNG, HEIC, WebP, MP4, MOV, MKV and more</p>
            </button>
            <input
              ref={fileInputRef}
              type="file"
              multiple
              accept={ACCEPT}
              className="hidden"
              onChange={(e) => {
                if (e.target.files) addFiles(e.target.files);
                e.target.value = '';
              }}
            />

            {items.length > 0 && (
              <>
                <div className="overflow-y-auto scrollbar-thin -mx-1 px-1 space-y-1.5 min-h-0 max-h-60">
                  {items.map((it) => {
                    const isVideo = VIDEO_EXT.includes(extOf(it.file.name));
                    return (
                      <div key={it.key} className="flex items-center gap-2 rounded-md bg-secondary/40 px-2 py-1.5">
                        {isVideo ? <Film className="h-4 w-4 text-muted-foreground shrink-0" /> : <ImageIcon className="h-4 w-4 text-muted-foreground shrink-0" />}
                        <div className="flex-1 min-w-0">
                          <div className="flex items-baseline gap-2">
                            <span className="text-xs truncate text-foreground" title={it.file.name}>{it.file.name}</span>
                            <span className="text-[10px] text-muted-foreground tabular-nums ml-auto shrink-0">{formatBytes(it.file.size)}</span>
                          </div>
                          {it.status === 'uploading' && <Progress value={it.progress * 100} className="h-1 mt-1" />}
                          {it.status === 'error' && <p className="text-[10px] text-destructive truncate" title={it.error}>{it.error}</p>}
                          {it.status === 'done' && it.savedAs && <p className="text-[10px] text-muted-foreground truncate" title={it.savedAs}>Saved to {it.savedAs}</p>}
                          {it.status === 'cancelled' && <p className="text-[10px] text-muted-foreground">Cancelled</p>}
                        </div>
                        <StatusIcon status={it.status} />
                        {it.status === 'error' && (
                          <button onClick={() => retry(it.key)} className="p-1 rounded hover:bg-secondary" aria-label="Retry" title="Retry">
                            <RotateCcw className="h-3.5 w-3.5 text-muted-foreground" />
                          </button>
                        )}
                        {it.status !== 'done' && (
                          <button onClick={() => removeItem(it.key)} className="p-1 rounded hover:bg-secondary" aria-label={it.status === 'uploading' ? 'Cancel' : 'Remove'} title={it.status === 'uploading' ? 'Cancel' : 'Remove'}>
                            <X className="h-3.5 w-3.5 text-muted-foreground" />
                          </button>
                        )}
                      </div>
                    );
                  })}
                </div>
                {uploadingCount > 0 && <Progress value={totalUploadProgress * 100} className="h-1.5" />}
                <div className="flex items-center gap-2">
                  {finishedCount > 0 && (
                    <Button
                      variant="ghost"
                      size="sm"
                      className="text-xs"
                      onClick={() => setItems((prev) => prev.filter((it) => it.status !== 'done' && it.status !== 'cancelled'))}
                    >
                      Clear finished
                    </Button>
                  )}
                  <div className="flex-1" />
                  <Button size="sm" onClick={startUploads} disabled={pendingCount === 0} className="gap-1.5">
                    {uploadingCount > 0 ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Upload className="h-3.5 w-3.5" />}
                    {pendingCount > 0 ? `Upload ${pendingCount} file${pendingCount === 1 ? '' : 's'}` : uploadingCount > 0 ? 'Uploading…' : 'Upload'}
                  </Button>
                </div>
              </>
            )}
          </TabsContent>

          {/* From link */}
          <TabsContent value="url" className="flex flex-col gap-3 min-h-0 flex-1 data-[state=inactive]:hidden">
            <div className="flex gap-2">
              <Input
                type="url"
                inputMode="url"
                placeholder="https://www.youtube.com/watch?v=…"
                value={url}
                onChange={(e) => setUrl(e.target.value)}
                onKeyDown={(e) => e.key === 'Enter' && handleDownload()}
                className="h-9 text-sm"
              />
              <Button onClick={handleDownload} disabled={!url.trim() || submitting} className="h-9 gap-1.5 shrink-0">
                {submitting ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : redditUser ? <UserRound className="h-3.5 w-3.5" /> : <Link2 className="h-3.5 w-3.5" />}
                {redditUser ? 'Download…' : 'Download'}
              </Button>
            </div>
            {redditUser ? (
              <div className="-mt-1 rounded-md bg-primary/10 px-2 py-1.5 space-y-1.5">
                <p className="text-[11px] text-foreground">
                  Reddit profile: media <span className="font-medium">u/{redditUser}</span> has posted
                  is saved into {userSubfolder
                    ? <>a <span className="font-medium">{redditUser}</span> folder inside “{folderLabel(folder)}”</>
                    : <>“{folderLabel(folder)}”</>}.
                  Posts already downloaded there, crossposts and anything already in your library are skipped,
                  so run it again later to get only what's new.
                </p>
                <label className="flex items-center gap-2 text-[11px] text-foreground cursor-pointer select-none">
                  <Checkbox
                    checked={userSubfolder}
                    onCheckedChange={(v) => setUserSubfolder(v === true)}
                    className="h-3.5 w-3.5"
                  />
                  Put them in a folder named after the user
                </label>
                <RedditLoginControl />
              </div>
            ) : (
              <p className="text-[11px] text-muted-foreground -mt-1">
                Works with YouTube and the many other sites yt-dlp supports, or a direct link to a photo or video.
                Paste a Reddit profile link (reddit.com/user/…) to get everything that user has posted.
                Videos are saved as MP4. Downloads keep going if you close this window.
              </p>
            )}

            {jobs.length > 0 && (
              <div className="overflow-y-auto scrollbar-thin -mx-1 px-1 space-y-1.5 min-h-0 max-h-60">
                {jobs.map((job) => {
                  const running = job.status === 'queued' || job.status === 'downloading' || job.status === 'processing';
                  if (job.reddit) return <RedditJobRow key={job.id} job={job} running={running} onCancel={() => handleCancelJob(job)} />;
                  return (
                    <div key={job.id} className="flex items-center gap-2 rounded-md bg-secondary/40 px-2 py-1.5">
                      <Film className="h-4 w-4 text-muted-foreground shrink-0" />
                      <div className="flex-1 min-w-0">
                        <p className="text-xs truncate text-foreground" title={job.url}>{job.title || job.url}</p>
                        {job.status === 'queued' && <p className="text-[10px] text-muted-foreground">Waiting…</p>}
                        {job.status === 'downloading' && (
                          <>
                            <Progress value={job.progress * 100} className="h-1 mt-1" />
                            <p className="text-[10px] text-muted-foreground tabular-nums mt-0.5">
                              {Math.round(job.progress * 100)}%
                              {job.totalBytes ? ` of ${formatBytes(job.totalBytes)}` : job.downloadedBytes ? ` · ${formatBytes(job.downloadedBytes)}` : ''}
                              {job.speed ? ` · ${formatBytes(job.speed)}/s` : ''}
                            </p>
                          </>
                        )}
                        {job.status === 'processing' && <p className="text-[10px] text-muted-foreground">Processing…</p>}
                        {job.status === 'done' && <p className="text-[10px] text-muted-foreground truncate" title={job.files.join(', ')}>Saved to {job.files.join(', ')}</p>}
                        {job.status === 'error' && <p className="text-[10px] text-destructive line-clamp-2" title={job.error || ''}>{job.error}</p>}
                        {job.status === 'cancelled' && <p className="text-[10px] text-muted-foreground">Cancelled</p>}
                      </div>
                      <StatusIcon status={job.status} />
                      <button
                        onClick={() => handleCancelJob(job)}
                        className="p-1 rounded hover:bg-secondary"
                        aria-label={running ? 'Cancel download' : 'Dismiss'}
                        title={running ? 'Cancel download' : 'Dismiss'}
                      >
                        <X className="h-3.5 w-3.5 text-muted-foreground" />
                      </button>
                    </div>
                  );
                })}
              </div>
            )}
          </TabsContent>
        </Tabs>

        {/* Reddit profile options prompt */}
        <Dialog open={redditPromptOpen} onOpenChange={setRedditPromptOpen}>
          <DialogContent className="sm:max-w-md gap-4">
            <DialogHeader>
              <DialogTitle className="flex items-center gap-2">
                <UserRound className="h-4 w-4 text-primary" />
                Download u/{redditUser}
              </DialogTitle>
              <DialogDescription>
                Choose how far back to fetch posts and which media types to include.
              </DialogDescription>
            </DialogHeader>

            <div className="space-y-4">
              {/* Time window */}
              <div className="space-y-2">
                <label className="text-xs font-medium text-foreground">Post age</label>
                <div className="flex flex-wrap gap-1.5">
                  <button
                    type="button"
                    onClick={() => setRedditRangeMode('all')}
                    className={cn(
                      'px-2.5 py-1.5 rounded-md text-xs font-medium border transition-colors',
                      redditRangeMode === 'all'
                        ? 'border-primary bg-primary/10 text-primary'
                        : 'border-border bg-background text-muted-foreground hover:text-foreground hover:bg-secondary/50',
                    )}
                  >
                    All time
                  </button>
                  {[7, 30, 90, 365].map((preset) => {
                    const active = redditRangeMode === 'days' && Number(redditDays) === preset;
                    return (
                      <button
                        key={preset}
                        type="button"
                        onClick={() => {
                          setRedditRangeMode('days');
                          setRedditDays(String(preset));
                        }}
                        className={cn(
                          'px-2.5 py-1.5 rounded-md text-xs font-medium border transition-colors',
                          active
                            ? 'border-primary bg-primary/10 text-primary'
                            : 'border-border bg-background text-muted-foreground hover:text-foreground hover:bg-secondary/50',
                        )}
                      >
                        Last {preset}d
                      </button>
                    );
                  })}
                  <button
                    type="button"
                    onClick={() => setRedditRangeMode('days')}
                    className={cn(
                      'px-2.5 py-1.5 rounded-md text-xs font-medium border transition-colors',
                      redditRangeMode === 'days' && ![7, 30, 90, 365].includes(Number(redditDays))
                        ? 'border-primary bg-primary/10 text-primary'
                        : 'border-border bg-background text-muted-foreground hover:text-foreground hover:bg-secondary/50',
                    )}
                  >
                    Custom
                  </button>
                </div>

                {redditRangeMode === 'days' && (
                  <div className="flex items-center gap-2 pt-1 fade-in">
                    <span className="text-xs text-muted-foreground">Only posts from the most recent</span>
                    <Input
                      type="number"
                      min={1}
                      max={36500}
                      value={redditDays}
                      onChange={(e) => setRedditDays(e.target.value)}
                      onKeyDown={(e) => e.key === 'Enter' && handleConfirmRedditDownload()}
                      className="w-20 h-8 text-xs text-center tabular-nums"
                      autoFocus
                    />
                    <span className="text-xs text-muted-foreground">days</span>
                  </div>
                )}
              </div>

              {/* Media type */}
              <div className="space-y-2">
                <label className="text-xs font-medium text-foreground">Media to download</label>
                <div className="grid grid-cols-3 gap-1.5">
                  {([
                    { id: 'all', label: 'All media', icon: Upload },
                    { id: 'videos', label: 'Videos only', icon: Film },
                    { id: 'images', label: 'Photos only', icon: ImageIcon },
                  ] as const).map(({ id, label, icon: Icon }) => {
                    const active = redditMediaType === id;
                    return (
                      <button
                        key={id}
                        type="button"
                        onClick={() => setRedditMediaType(id)}
                        className={cn(
                          'flex items-center justify-center gap-1.5 px-2.5 py-2 rounded-md text-xs font-medium border transition-colors',
                          active
                            ? 'border-primary bg-primary/10 text-primary'
                            : 'border-border bg-background text-muted-foreground hover:text-foreground hover:bg-secondary/50',
                        )}
                      >
                        <Icon className="h-3.5 w-3.5 shrink-0" />
                        <span>{label}</span>
                      </button>
                    );
                  })}
                </div>
              </div>

              {/* Keep the folder updated on a schedule */}
              <div className="space-y-2">
                <label className="text-xs font-medium text-foreground">Keep this folder updated</label>
                <div className="grid grid-cols-4 gap-1.5">
                  {(['off', '6h', 'daily', 'weekly'] as const).map((id) => {
                    const active = redditSchedule === id;
                    return (
                      <button
                        key={id}
                        type="button"
                        onClick={() => setRedditSchedule(id)}
                        className={cn(
                          'px-2 py-1.5 rounded-md text-xs font-medium border transition-colors',
                          active
                            ? 'border-primary bg-primary/10 text-primary'
                            : 'border-border bg-background text-muted-foreground hover:text-foreground hover:bg-secondary/50',
                        )}
                      >
                        {id === 'off' ? 'Just once' : REDDIT_FREQUENCY_LABELS[id]}
                      </button>
                    );
                  })}
                </div>
                {redditSchedule !== 'off' && (
                  <p className="text-[11px] text-muted-foreground fade-in">
                    The folder is linked to u/{redditUser}: new posts are downloaded {REDDIT_FREQUENCY_LABELS[redditSchedule].toLowerCase()}.
                    The time range above applies to this first download only.
                  </p>
                )}
              </div>

              <p className="text-[11px] text-muted-foreground">
                Saving into {userSubfolder
                  ? <><span className="font-medium text-foreground">{redditUser}</span> inside “{folderLabel(folder)}”</>
                  : <span className="font-medium text-foreground">“{folderLabel(folder)}”</span>}.
              </p>
            </div>

            <div className="flex justify-end gap-2">
              <Button variant="outline" size="sm" onClick={() => setRedditPromptOpen(false)} disabled={submitting}>
                Cancel
              </Button>
              <Button size="sm" onClick={handleConfirmRedditDownload} disabled={submitting} className="gap-1.5">
                {submitting ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <UserRound className="h-3.5 w-3.5" />}
                {redditSchedule === 'off' ? 'Start download' : 'Link folder and download'}
              </Button>
            </div>
          </DialogContent>
        </Dialog>
      </DialogContent>
    </Dialog>
  );
}
