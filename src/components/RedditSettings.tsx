import { useEffect, useState, type FormEvent } from 'react';
import { CheckCircle2, Loader2 } from 'lucide-react';
import {
  fetchRedditLogin, saveRedditLogin, removeRedditLogin, type RedditLogin,
} from '@/lib/api-client';

const inputClass =
  'w-full rounded-md border border-border bg-background px-3 py-2 text-sm text-foreground outline-none transition-all font-mono ' +
  'placeholder:text-muted-foreground/60 placeholder:font-sans focus:border-primary/40 focus:shadow-[0_0_0_3px_hsl(var(--primary)/0.08)]';
const primaryBtn =
  'inline-flex items-center justify-center gap-1.5 px-3 py-1.5 rounded-md bg-primary text-primary-foreground text-sm font-medium transition-all active:scale-95 disabled:opacity-50 disabled:pointer-events-none';
const secondaryBtn =
  'inline-flex items-center justify-center gap-1.5 px-3 py-1.5 rounded-md border border-border text-sm text-foreground hover:bg-secondary transition-colors active:scale-95 disabled:opacity-50 disabled:pointer-events-none';

/** A value copied from the browser, without the quotes or spaces that sometimes come along. */
function cleanValue(v: string) {
  return v.trim().replace(/^["']|["']$/g, '').replace(/[\t\r\n]/g, '');
}

/** The two login cookies as a cookies.txt the server already understands. */
function toCookiesTxt(values: Record<string, string>) {
  const lines = Object.entries(values)
    .filter(([, v]) => v)
    .map(([name, value]) => ['.reddit.com', 'TRUE', '/', 'TRUE', '0', name, value].join('\t'));
  return ['# Netscape HTTP Cookie File', ...lines].join('\n') + '\n';
}

/**
 * Settings → General → Reddit: the login used for Reddit profile downloads. Reddit blocks
 * most downloads without one, so the user copies their own browser's login cookies here.
 */
export default function RedditSettings() {
  const [login, setLogin] = useState<RedditLogin | null>(null);
  const [loadError, setLoadError] = useState(false);
  const [session, setSession] = useState('');
  const [token, setToken] = useState('');
  const [pasted, setPasted] = useState('');
  const [mode, setMode] = useState<'fields' | 'paste'>('fields');
  const [editing, setEditing] = useState(false);
  const [showHelp, setShowHelp] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  useEffect(() => {
    fetchRedditLogin().then(setLogin).catch(() => setLoadError(true));
  }, []);

  const clearForm = () => {
    setSession('');
    setToken('');
    setPasted('');
    setError(null);
  };

  const handleSave = async (e: FormEvent) => {
    e.preventDefault();
    let body: string;
    if (mode === 'fields') {
      const values = { reddit_session: cleanValue(session), token_v2: cleanValue(token) };
      if (!values.reddit_session && !values.token_v2) {
        setError('Enter the reddit_session value (token_v2 is optional)');
        return;
      }
      body = toCookiesTxt(values);
    } else {
      if (!pasted.trim()) {
        setError('Paste the exported cookies');
        return;
      }
      body = pasted;
    }
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const next = await saveRedditLogin(body);
      setLogin(next);
      clearForm();
      setEditing(false);
      setNotice(next.user ? `Signed in to Reddit as u/${next.user}` : 'Reddit login saved');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not save the Reddit login');
    } finally {
      setBusy(false);
    }
  };

  const handleRemove = async () => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      setLogin(await removeRedditLogin());
      setNotice('Reddit login removed');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not remove the Reddit login');
    } finally {
      setBusy(false);
    }
  };

  const showForm = login && !login.usingApiApp && (!login.signedIn || editing);
  const savedAt = login?.savedAt ? new Date(login.savedAt).toLocaleString() : null;

  return (
    <section className="space-y-3">
      <h2 className="text-sm font-semibold text-foreground">Reddit</h2>
      <p className="text-xs text-muted-foreground">
        Used when you download a Reddit profile (Upload → From link). Reddit blocks most downloads
        without a login, so copy the login from a browser where you're signed in to Reddit.
      </p>

      <div className="rounded-lg border border-border bg-surface p-3 space-y-3">
        {!login && !loadError && (
          <div className="flex items-center gap-2 text-xs text-muted-foreground">
            <Loader2 className="h-3 w-3 animate-spin" /> Loading…
          </div>
        )}
        {loadError && <p className="text-xs text-destructive">Couldn't load the Reddit login status.</p>}

        {login?.usingApiApp && (
          <p className="text-sm text-foreground">
            Signed in with the Reddit app set in the container settings (REDDIT_CLIENT_ID / REDDIT_CLIENT_SECRET).
          </p>
        )}

        {login && !login.usingApiApp && (
          <div className="flex items-start justify-between gap-3">
            <div className="min-w-0">
              {login.signedIn ? (
                <p className="flex items-center gap-1.5 text-sm text-foreground">
                  <CheckCircle2 className="h-4 w-4 text-primary shrink-0" />
                  <span className="truncate">
                    {login.user ? <>Signed in as <span className="font-medium">u/{login.user}</span></> : 'Login saved'}
                  </span>
                </p>
              ) : (
                <p className="text-sm text-foreground">Not signed in</p>
              )}
              {login.signedIn && savedAt && <p className="text-xs text-muted-foreground">Saved {savedAt}</p>}
            </div>
            {login.signedIn && !editing && (
              <div className="flex gap-2 shrink-0">
                <button type="button" className={secondaryBtn} disabled={busy} onClick={() => { setEditing(true); setNotice(null); }}>
                  Change
                </button>
                <button type="button" className={secondaryBtn} disabled={busy} onClick={handleRemove}>
                  {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : 'Remove'}
                </button>
              </div>
            )}
          </div>
        )}

        {showForm && (
          <form onSubmit={handleSave} className="space-y-3">
            {mode === 'fields' ? (
              <>
                <label className="block space-y-1">
                  <span className="text-xs font-medium text-muted-foreground">reddit_session</span>
                  <input
                    type="password"
                    value={session}
                    onChange={(e) => setSession(e.target.value)}
                    placeholder="Value of the reddit_session cookie"
                    autoComplete="off"
                    spellCheck={false}
                    className={inputClass}
                  />
                </label>
                <label className="block space-y-1">
                  <span className="text-xs font-medium text-muted-foreground">token_v2 <span className="font-normal">(optional)</span></span>
                  <input
                    type="password"
                    value={token}
                    onChange={(e) => setToken(e.target.value)}
                    placeholder="Value of the token_v2 cookie"
                    autoComplete="off"
                    spellCheck={false}
                    className={inputClass}
                  />
                </label>
              </>
            ) : (
              <label className="block space-y-1">
                <span className="text-xs font-medium text-muted-foreground">Cookie export (JSON or cookies.txt)</span>
                <textarea
                  value={pasted}
                  onChange={(e) => setPasted(e.target.value)}
                  placeholder="Paste a Cookie-Editor “Export → JSON”, or a cookies.txt file's contents"
                  spellCheck={false}
                  autoComplete="off"
                  className={`${inputClass} h-24 resize-none text-xs`}
                />
              </label>
            )}

            <div className="flex flex-wrap items-center gap-2">
              <button type="submit" className={primaryBtn} disabled={busy}>
                {busy && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                Save login
              </button>
              {editing && (
                <button type="button" className={secondaryBtn} disabled={busy} onClick={() => { setEditing(false); clearForm(); }}>
                  Cancel
                </button>
              )}
              <div className="flex-1" />
              <button
                type="button"
                className="text-xs text-primary hover:underline"
                onClick={() => { setMode(mode === 'fields' ? 'paste' : 'fields'); setError(null); }}
              >
                {mode === 'fields' ? 'Paste a full cookie export instead' : 'Enter the values instead'}
              </button>
            </div>
          </form>
        )}

        {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
        {notice && <p className="text-xs text-primary">{notice}</p>}

        {login && !login.usingApiApp && (
          <div>
            <button type="button" className="text-xs text-muted-foreground hover:text-foreground hover:underline" onClick={() => setShowHelp((v) => !v)}>
              {showHelp ? 'Hide' : 'How do I find these values?'}
            </button>
            {showHelp && (
              <div className="mt-2 space-y-2 text-xs text-muted-foreground">
                <p className="text-foreground">In Chrome (Mac, Windows or Linux):</p>
                <ol className="list-decimal pl-4 space-y-0.5">
                  <li>Go to reddit.com and make sure you're signed in.</li>
                  <li>Open Developer Tools: <span className="text-foreground">Cmd + Option + I</span> on a Mac, <span className="text-foreground">F12</span> on Windows/Linux.</li>
                  <li>Open the <span className="text-foreground">Application</span> tab (behind <span className="text-foreground">»</span> if it's hidden).</li>
                  <li>On the left, under <span className="text-foreground">Storage → Cookies</span>, click <span className="text-foreground">https://www.reddit.com</span>.</li>
                  <li>Find <span className="font-mono text-foreground">reddit_session</span> in the list, double-click its <span className="text-foreground">Value</span>, copy it and paste it above. Do the same for <span className="font-mono text-foreground">token_v2</span> if it's there.</li>
                  <li>Click <span className="text-foreground">Save login</span>. ImgVault checks it with Reddit and shows the account name.</li>
                </ol>
                <p>
                  Firefox works the same way (the tab is called <span className="text-foreground">Storage</span>).
                  The values are a login to your Reddit account: they're kept privately on the server and never shown again.
                  Signing out on reddit.com ends the login; enter fresh values when that happens.
                </p>
              </div>
            )}
          </div>
        )}
      </div>
    </section>
  );
}
