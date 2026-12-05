import { useEffect, useState } from "react";
import { api } from "../api";
import AISettings from "./AISettings";

const DAY_OPTIONS = [1, 3, 7, 14, 30, 60, 90];
const STORY_OPTIONS = [10, 20, 50, 100, 200];

// If the saved value isn't one of the presets (say, set through /docs), still show it.
function withCurrent(options, value) {
  return options.includes(value) ? options : [...options, value].sort((a, b) => a - b);
}

// A small reusable "type something and press Add" form. `onAdd` may throw; we show the message.
function AddForm({ placeholder, buttonLabel, onAdd }) {
  const [value, setValue] = useState("");
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);

  async function handleSubmit(event) {
    event.preventDefault(); // stop the browser's default full-page form submit
    if (!value.trim()) return;
    setBusy(true);
    setError(null);
    try {
      await onAdd(value.trim());
      setValue("");
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={handleSubmit} className="add-form">
      <div className="add-row">
        <input
          type="text"
          value={value}
          onChange={(e) => setValue(e.target.value)}
          placeholder={placeholder}
          disabled={busy}
        />
        <button type="submit" className="primary-btn" disabled={busy || !value.trim()}>
          {buttonLabel}
        </button>
      </div>
      {error && <p className="error-text">{error}</p>}
    </form>
  );
}

function SupportPanel() {
  const [message, setMessage] = useState("");
  const [report, setReport] = useState("");

  async function copyDiagnostics() {
    setMessage("");
    try {
      const text = JSON.stringify(await api.getDiagnostics(), null, 2);
      setReport(text);
      try {
        await navigator.clipboard.writeText(text);
        setMessage("Copied. Paste it into your message.");
      } catch {
        setMessage("Couldn't copy automatically. Select the text below and copy it yourself.");
      }
    } catch (e) {
      setMessage(e.message);
    }
  }

  return (
    <div className="panel">
      <h3>Support</h3>
      <p className="muted small">
        If something isn't working, copy this report and send it to the developer. It never
        includes your API key.
      </p>
      <button className="primary-btn" onClick={copyDiagnostics}>Copy diagnostics</button>
      {message && <p className="success-text">{message}</p>}
      {report && <textarea readOnly value={report} rows={8} style={{ width: "100%", marginTop: 8 }} />}
    </div>
  );
}

export default function SettingsPage() {
  const [topics, setTopics] = useState(null);
  const [sources, setSources] = useState(null);
  const [saved, setSaved] = useState(null); // settings as stored on the backend
  const [draft, setDraft] = useState(null); // what the dropdowns currently show
  const [status, setStatus] = useState(null);
  const [error, setError] = useState(null);
  const [testingId, setTestingId] = useState(null);

  useEffect(() => {
    Promise.all([api.getTopics(), api.getSources(), api.getSettings()])
      .then(([t, s, st]) => {
        setTopics(t);
        setSources(s);
        setSaved(st);
        setDraft(st);
      })
      .catch((e) => setError(e.message));
  }, []);

  async function addTopic(name) {
    const topic = await api.addTopic(name);
    setTopics((current) => [...current, topic].sort((a, b) => a.name.localeCompare(b.name)));
  }

  async function removeTopic(id) {
    try {
      await api.deleteTopic(id);
      setTopics((current) => current.filter((t) => t.id !== id));
    } catch (e) {
      setError(e.message);
    }
  }

  async function testSource(s) {
    setTestingId(s.id);
    try {
      const r = await api.testSource(s.url);
      setSources((current) => current.map((x) => x.id === s.id
        ? { ...x, last_method: r.method, last_status: r.status, last_error: r.ok ? null : r.message }
        : x));
    } catch (e) {
      // leave the old status alone
    }
    setTestingId(null);
  }

  async function addSource(url) {
    const source = await api.addSource(url);
    setSources((current) => [...current, source].sort((a, b) => a.name.localeCompare(b.name)));
    testSource(source);          // no await: the test runs while the form is free again
  }

  async function removeSource(id) {
    try {
      await api.deleteSource(id);
      setSources((current) => current.filter((s) => s.id !== id));
    } catch (e) {
      setError(e.message);
    }
  }

  async function saveSettings() {
    try {
      const result = await api.saveSettings(draft);
      setSaved(result);
      setDraft(result);
      setStatus("Saved ✓");
      setTimeout(() => setStatus(null), 2000);
    } catch (e) {
      setError(e.message);
    }
  }

  if (error && topics === null) return <div className="empty error-text">{error}</div>;
  if (topics === null) return <div className="empty muted">Loading…</div>;

  const settingsChanged =
    draft.days_back !== saved.days_back || draft.max_stories !== saved.max_stories;

  return (
    <section className="settings">
      <div className="page-header">
        <h2>Settings</h2>
      </div>
      {error && <p className="error-text">{error}</p>}

      <div className="panel">
        <h3>Topics</h3>
        <p className="muted">
          Stories are matched against these words and phrases. Short, specific terms work best
          (for example "Semiconductors" or "Climate").
        </p>
        <AddForm placeholder="Add a topic…" buttonLabel="Add topic" onAdd={addTopic} />
        <div className="chips big">
          {topics.length === 0 && <span className="muted">No topics yet.</span>}
          {topics.map((t) => (
            <span key={t.id} className="chip removable">
              {t.name}
              <button onClick={() => removeTopic(t.id)} aria-label={`Remove ${t.name}`}>
                ✕
              </button>
            </span>
          ))}
        </div>
      </div>

      <div className="panel">
        <h3>News sources</h3>
        <p className="muted">
          Only these websites are searched. Enter a site's address, like techcrunch.com.
        </p>
        <AddForm placeholder="Add a website…" buttonLabel="Add source" onAdd={addSource} />
        <ul className="source-list">
          {sources.length === 0 && <li className="muted">No sources yet.</li>}
          {sources.map((s) => (
            <li key={s.id}>
              <div>
                <strong>{s.name}</strong>
                <span className="muted small">
                  {testingId === s.id ? " · testing…"
                    : s.last_method ? ` · last fetched via ${s.last_method}` : " · not fetched yet"}
                </span>
                {s.last_error && <div className="error-text small">{s.last_error}</div>}
              </div>
              <div>
                <button className="link-btn" onClick={() => testSource(s)} disabled={testingId === s.id}>Test</button>
                <button className="link-btn" onClick={() => removeSource(s.id)}>Remove</button>
              </div>
            </li>
          ))}
        </ul>
      </div>

      <AISettings />
      <div className="panel">
        <h3>Timeframe and length</h3>
        <div className="field-row">
          <label>
            Show stories from the past
            <select
              value={draft.days_back}
              onChange={(e) => setDraft({ ...draft, days_back: Number(e.target.value) })}
            >
              {withCurrent(DAY_OPTIONS, saved.days_back).map((d) => (
                <option key={d} value={d}>
                  {d === 1 ? "1 day" : `${d} days`}
                </option>
              ))}
            </select>
          </label>
          <label>
            Number of stories
            <select
              value={draft.max_stories}
              onChange={(e) => setDraft({ ...draft, max_stories: Number(e.target.value) })}
            >
              {withCurrent(STORY_OPTIONS, saved.max_stories).map((n) => (
                <option key={n} value={n}>
                  {n}
                </option>
              ))}
            </select>
          </label>
        </div>
        <div className="save-row">
          <button className="primary-btn" onClick={saveSettings} disabled={!settingsChanged}>
            Save settings
          </button>
          {status && <span className="success-text">{status}</span>}
        </div>
        <p className="muted small">
          After changing these, press Refresh on the Feed page to fetch a new batch.
        </p>
      </div>
      <SupportPanel />
    </section>
  );
}
