import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { AlertCircle, CheckCircle2, Loader2, Plus, RefreshCw, Trash2, UserRound } from 'lucide-react';
import { toast } from 'sonner';
import { Switch } from '@/components/ui/switch';
import {
  fetchRedditSubscriptions, createRedditSubscription, updateRedditSubscription,
  deleteRedditSubscription, runRedditSubscription, fetchLibraryFolders,
  REDDIT_FREQUENCY_LABELS, type RedditFrequency, type RedditMediaType, type RedditSubscription,
} from '@/lib/api-client';

const inputClass =
  'w-full rounded-md border border-border bg-background px-3 py-2 text-sm text-foreground outline-none transition-all ' +
  'placeholder:text-muted-foreground/60 focus:border-primary/40 focus:shadow-[0_0_0_3px_hsl(var(--primary)/0.08)]';
const selectClass =
  'rounded-md border border-border bg-background px-2 py-1.5 text-sm text-foreground outline-none focus:border-primary/40';
const primaryBtn =
  'inline-flex items-center justify-center gap-1.5 px-3 py-1.5 rounded-md bg-primary text-primary-foreground text-sm font-medium transition-all active:scale-95 disabled:opacity-50 disabled:pointer-events-none';
const secondaryBtn =
  'inline-flex items-center justify-center gap-1.5 px-3 py-1.5 rounded-md border border-border text-sm text-foreground hover:bg-secondary transition-colors active:scale-95 disabled:opacity-50 disabled:pointer-events-none';
const iconBtn =
  'p-1.5 rounded-md text-muted-foreground hover:text-foreground hover:bg-secondary transition-colors disabled:opacity-50 disabled:pointer-events-none';

const FREQUENCIES = Object.keys(REDDIT_FREQUENCY_LABELS) as RedditFrequency[];
const MEDIA_LABELS: Record<RedditMediaType, string> = { all: 'Photos and videos', videos: 'Videos only', images: 'Photos only' };

function folderLabel(path: string) {
  return path ? path.split('/').join(' / ') : 'Library (top level)';
}

/** "in 3 hours", "5 minutes ago": rough is fine for a schedule. */
function relativeTime(iso: string | null) {
  if (!iso) return '';
  const diff = new Date(iso).getTime() - Date.now();
  const abs = Math.abs(diff);
  const [n, unit] =
    abs < 60_000 ? [0, 'minute'] :
    abs < 3_600_000 ? [Math.round(abs / 60_000), 'minute'] :
    abs < 86_400_000 ? [Math.round(abs / 3_600_000), 'hour'] :
    [Math.round(abs / 86_400_000), 'day'];
  if (n === 0) return diff >= 0 ? 'in a moment' : 'just now';
  const text = `${n} ${unit}${n === 1 ? '' : 's'}`;
  return diff >= 0 ? `in ${text}` : `${text} ago`;
}

function lastRunText(s: RedditSubscription) {
  switch (s.lastStatus) {
    case 'running': return 'Checking for new posts now…';
    case 'queued': return 'Waiting for another folder to finish…';
    case 'done': return `Last checked ${relativeTime(s.lastRunAt)}: ${s.lastFiles ? `${s.lastFiles.toLocaleString()} new file${s.lastFiles === 1 ? '' : 's'}` : 'nothing new'}`;
    case 'cancelled': return `Last run cancelled ${relativeTime(s.lastRunAt)}`;
    case 'skipped': return `Skipped ${relativeTime(s.lastRunAt)}: ${s.lastError ?? ''}`;
    case 'interrupted': return 'Last run was interrupted by a restart; it will be retried soon';
    case 'error': return `Last run failed ${relativeTime(s.lastRunAt)}`;
    default: return 'Not run yet';
  }
}

/**
 * Settings → General → Reddit auto-downloads: folders linked to a Reddit profile, whose
 * new posts are downloaded every 6 hours, daily or weekly.
 */
export default function RedditSubscriptions() {
  const [subs, setSubs] = useState<RedditSubscription[] | null>(null);
  const [loadError, setLoadError] = useState(false);
  const [adding, setAdding] = useState(false);
  const [pendingIds, setPendingIds] = useState<Set<string>>(() => new Set());

  const refresh = useCallback(async () => {
    try {
      setSubs(await fetchRedditSubscriptions());
      setLoadError(false);
    } catch {
      setLoadError(true);
    }
  }, []);

  useEffect(() => { refresh(); }, [refresh]);

  // Follow runs in progress
  const active = subs?.some((s) => s.lastStatus === 'running' || s.lastStatus === 'queued');
  useEffect(() => {
    if (!active) return;
    const t = window.setInterval(refresh, 5000);
    return () => window.clearInterval(t);
  }, [active, refresh]);

  const replace = (next: RedditSubscription) =>
    setSubs((prev) => (prev ?? []).map((s) => (s.id === next.id ? next : s)));

  const act = async (id: string, fn: () => Promise<void>) => {
    setPendingIds((prev) => new Set(prev).add(id));
    try {
      await fn();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Something went wrong');
    } finally {
      setPendingIds((prev) => {
        const next = new Set(prev);
        next.delete(id);
        return next;
      });
    }
  };

  return (
    <section className="space-y-3">
      <div className="flex items-center justify-between gap-2">
        <h2 className="text-sm font-semibold text-foreground">Reddit auto-downloads</h2>
        {subs && !adding && (
          <button type="button" className={secondaryBtn} onClick={() => setAdding(true)}>
            <Plus className="h-3.5 w-3.5" /> Link a folder
          </button>
        )}
      </div>
      <p className="text-xs text-muted-foreground">
        Link a folder to a Reddit profile and ImgVault checks it for new posts on a schedule.
        Only new posts are fetched, one folder at a time, and never while the library is being scanned.
      </p>

      {adding && (
        <AddForm
          onCancel={() => setAdding(false)}
          onAdded={(sub) => {
            setSubs((prev) => [...(prev ?? []), sub].sort((a, b) => a.folder.localeCompare(b.folder)));
            setAdding(false);
            toast.success(`“${folderLabel(sub.folder)}” is linked to u/${sub.user}`);
          }}
        />
      )}

      <div className="rounded-lg border border-border bg-surface divide-y divide-border">
        {!subs && !loadError && (
          <div className="flex items-center gap-2 p-3 text-xs text-muted-foreground">
            <Loader2 className="h-3 w-3 animate-spin" /> Loading…
          </div>
        )}
        {loadError && <p className="p-3 text-xs text-destructive">Couldn't load the linked folders.</p>}
        {subs && subs.length === 0 && (
          <p className="p-3 text-xs text-muted-foreground">No folders are linked yet.</p>
        )}
        {subs?.map((s) => {
          const busy = pendingIds.has(s.id);
          const running = s.lastStatus === 'running' || s.lastStatus === 'queued';
          return (
            <div key={s.id} className="p-3 space-y-2">
              <div className="flex items-start gap-2">
                <UserRound className="h-4 w-4 mt-0.5 text-muted-foreground shrink-0" />
                <div className="flex-1 min-w-0">
                  <p className="text-sm text-foreground truncate">
                    <span className="font-medium">u/{s.user}</span>
                    <span className="text-muted-foreground"> → {folderLabel(s.folder)}</span>
                  </p>
                  <p className={`text-xs flex items-center gap-1 ${s.lastStatus === 'error' ? 'text-destructive' : 'text-muted-foreground'}`}>
                    {running && <Loader2 className="h-3 w-3 animate-spin shrink-0" />}
                    {s.lastStatus === 'done' && <CheckCircle2 className="h-3 w-3 text-primary shrink-0" />}
                    {s.lastStatus === 'error' && <AlertCircle className="h-3 w-3 shrink-0" />}
                    <span className="truncate" title={s.lastError ?? undefined}>
                      {lastRunText(s)}
                      {!s.enabled ? ' · Paused' : s.nextRunAt && !running ? ` · Next ${relativeTime(s.nextRunAt)}` : ''}
                    </span>
                  </p>
                  {s.lastStatus === 'error' && s.lastError && (
                    <p className="text-[11px] text-destructive line-clamp-2">{s.lastError}</p>
                  )}
                </div>
                <Switch
                  checked={s.enabled}
                  disabled={busy}
                  aria-label={s.enabled ? 'Pause auto-download' : 'Resume auto-download'}
                  title={s.enabled ? 'On' : 'Paused'}
                  onCheckedChange={(enabled) => act(s.id, async () => replace(await updateRedditSubscription(s.id, { enabled })))}
                />
              </div>
              <div className="flex flex-wrap items-center gap-2 pl-6">
                <select
                  className={selectClass}
                  value={s.frequency}
                  disabled={busy}
                  aria-label="How often"
                  onChange={(e) => act(s.id, async () => replace(await updateRedditSubscription(s.id, { frequency: e.target.value as RedditFrequency })))}
                >
                  {FREQUENCIES.map((f) => <option key={f} value={f}>{REDDIT_FREQUENCY_LABELS[f]}</option>)}
                </select>
                <select
                  className={selectClass}
                  value={s.mediaType}
                  disabled={busy}
                  aria-label="Media to download"
                  onChange={(e) => act(s.id, async () => replace(await updateRedditSubscription(s.id, { mediaType: e.target.value as RedditMediaType })))}
                >
                  {(Object.keys(MEDIA_LABELS) as RedditMediaType[]).map((m) => <option key={m} value={m}>{MEDIA_LABELS[m]}</option>)}
                </select>
                <div className="flex-1" />
                <button
                  type="button"
                  className={iconBtn}
                  disabled={busy || running || !s.enabled}
                  title="Check for new posts now"
                  aria-label="Check for new posts now"
                  onClick={() => act(s.id, async () => replace(await runRedditSubscription(s.id)))}
                >
                  <RefreshCw className="h-3.5 w-3.5" />
                </button>
                <button
                  type="button"
                  className={iconBtn}
                  disabled={busy}
                  title="Unlink (downloaded files are kept)"
                  aria-label="Unlink folder"
                  onClick={() => act(s.id, async () => {
                    await deleteRedditSubscription(s.id);
                    setSubs((prev) => (prev ?? []).filter((x) => x.id !== s.id));
                    toast.success(`Unlinked “${folderLabel(s.folder)}”`);
                  })}
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </button>
              </div>
            </div>
          );
        })}
      </div>
    </section>
  );
}

function AddForm({ onCancel, onAdded }: { onCancel: () => void; onAdded: (sub: RedditSubscription) => void }) {
  const [folders, setFolders] = useState<string[]>([]);
  const [user, setUser] = useState('');
  const [folder, setFolder] = useState('');
  const [userSubfolder, setUserSubfolder] = useState(true);
  const [frequency, setFrequency] = useState<RedditFrequency>('daily');
  const [mediaType, setMediaType] = useState<RedditMediaType>('all');
  const [firstRun, setFirstRun] = useState('all');   // 'all' or a number of days
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => { fetchLibraryFolders().then(setFolders).catch(() => setFolders([])); }, []);

  const name = user.trim().replace(/^.*reddit\.com\/(?:u|user)\//i, '').replace(/^\/?u\//i, '').split(/[/?#]/)[0];
  const targetPreview = name
    ? (folder && folder.split('/').pop()?.toLowerCase() === name.toLowerCase()
      ? folder
      : (folder ? `${folder}/${name}` : name))
    : '';

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (!name) {
      setError('Enter a Reddit username or profile link');
      return;
    }
    setBusy(true);
    setError(null);
    try {
      onAdded(await createRedditSubscription({
        user: user.trim(), folder, userSubfolder, frequency, mediaType,
        initialMaxAgeDays: firstRun === 'all' ? null : Number(firstRun),
      }));
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not link the folder');
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={handleSubmit} className="rounded-lg border border-primary/30 bg-surface p-3 space-y-3">
      <label className="block space-y-1">
        <span className="text-xs font-medium text-muted-foreground">Reddit user</span>
        <input
          value={user}
          onChange={(e) => setUser(e.target.value)}
          placeholder="u/name or https://www.reddit.com/user/name"
          autoComplete="off"
          spellCheck={false}
          className={inputClass}
          autoFocus
        />
      </label>
      <label className="block space-y-1">
        <span className="text-xs font-medium text-muted-foreground">Folder</span>
        <select className={`${selectClass} w-full`} value={folder} onChange={(e) => setFolder(e.target.value)}>
          <option value="">{folderLabel('')}</option>
          {folders.map((f) => <option key={f} value={f}>{folderLabel(f)}</option>)}
        </select>
      </label>
      <label className="flex items-center gap-2 text-xs text-foreground cursor-pointer select-none">
        <input type="checkbox" checked={userSubfolder} onChange={(e) => setUserSubfolder(e.target.checked)} />
        Save into a folder named after the user
        {userSubfolder && targetPreview && <span className="text-muted-foreground truncate">({folderLabel(targetPreview)})</span>}
      </label>
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
        <label className="space-y-1">
          <span className="block text-xs font-medium text-muted-foreground">How often</span>
          <select className={`${selectClass} w-full`} value={frequency} onChange={(e) => setFrequency(e.target.value as RedditFrequency)}>
            {FREQUENCIES.map((f) => <option key={f} value={f}>{REDDIT_FREQUENCY_LABELS[f]}</option>)}
          </select>
        </label>
        <label className="space-y-1">
          <span className="block text-xs font-medium text-muted-foreground">Media</span>
          <select className={`${selectClass} w-full`} value={mediaType} onChange={(e) => setMediaType(e.target.value as RedditMediaType)}>
            {(Object.keys(MEDIA_LABELS) as RedditMediaType[]).map((m) => <option key={m} value={m}>{MEDIA_LABELS[m]}</option>)}
          </select>
        </label>
        <label className="space-y-1">
          <span className="block text-xs font-medium text-muted-foreground">First download</span>
          <select className={`${selectClass} w-full`} value={firstRun} onChange={(e) => setFirstRun(e.target.value)}>
            <option value="all">All posts</option>
            <option value="7">Last 7 days</option>
            <option value="30">Last 30 days</option>
            <option value="90">Last 90 days</option>
            <option value="365">Last year</option>
          </select>
        </label>
      </div>
      {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
      <div className="flex items-center gap-2">
        <button type="submit" className={primaryBtn} disabled={busy}>
          {busy && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
          Link and download now
        </button>
        <button type="button" className={secondaryBtn} disabled={busy} onClick={onCancel}>Cancel</button>
      </div>
    </form>
  );
}
