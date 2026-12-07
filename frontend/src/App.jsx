import { useEffect, useState } from "react";
import { api } from "./api";
import FeedPage from "./components/FeedPage";
import SavedPage from "./components/SavedPage";
import SettingsPage from "./components/SettingsPage";
import RefreshBanner from "./components/RefreshBanner";
import Wizard from "./components/Wizard";

const PAGES = [
  { id: "feed", label: "Feed" },
  { id: "saved", label: "Saved" },
  { id: "settings", label: "Settings" },
];

export default function App() {
  // STATE: values React remembers. When a setter is called, React re-runs this
  // function and redraws whatever changed.
  const [page, setPage] = useState("feed");
  const [job, setJob] = useState(null); // the current/most recent refresh job from the backend
  const [refreshError, setRefreshError] = useState(null);
  const [feedVersion, setFeedVersion] = useState(0); // bumped when a refresh finishes -> Feed reloads
  const [onboarded, setOnboarded] = useState(null);   // null = still checking
  const [gateError, setGateError] = useState(null);

  // The job lives here (not inside FeedPage) so progress keeps updating even if the
  // user switches to another tab while a refresh is running. This is called
  // "lifting state up": state lives in the nearest component above everything that needs it.
  const isRunning = job !== null && (job.status === "queued" || job.status === "running");

  async function handleRefresh() {
    setRefreshError(null);
    try {
      setJob(await api.startRefresh()); // if one is already running, the backend returns that one
    } catch (e) {
      setRefreshError(e.message);
    }
  }

  // EFFECT: code that talks to the outside world. While a job is running, ask the
  // backend for its progress once per second. The returned function is cleanup:
  // React calls it to stop the timer when the job finishes or the component goes away.
  useEffect(() => {
    if (!isRunning) return;
    const timer = setInterval(async () => {
      try {
        const latest = await api.getJob(job.id);
        setJob(latest);
        if (latest.status === "done") setFeedVersion((v) => v + 1);
      } catch (e) {
        setRefreshError(e.message);
        setJob(null);
      }
    }, 1000);
    return () => clearInterval(timer);
  }, [isRunning, job?.id]);

  useEffect(() => {
    api.getOnboarding().then((r) => setOnboarded(r.completed)).catch((e) => setGateError(e.message));
  }, []);

  function dismissBanner() {
    setJob(null);
    setRefreshError(null);
  }

  if (gateError) return <div className="empty error-text">{gateError}</div>;
  if (onboarded === null) return <div className="empty muted">Loading…</div>;
  if (!onboarded) {
    return (
      <div className="app">
        <main>
          <Wizard job={job} isRunning={isRunning} onRefresh={handleRefresh}
                  onFinish={() => { setOnboarded(true); setFeedVersion((v) => v + 1); }} />
        </main>
      </div>
    );
  }

  return (
    <div className="app">
      <header className="app-header">
        <h1>News Aggregator</h1>
        <nav>
          {PAGES.map((p) => (
            <button
              key={p.id}
              className={"nav-btn" + (page === p.id ? " active" : "")}
              onClick={() => setPage(p.id)}
            >
              {p.label}
            </button>
          ))}
        </nav>
        {window.newsApp?.user && (
          <div style={{ marginLeft: "auto" }}>
            <span className="muted small">{window.newsApp.user} · </span>
            <button className="link-btn" onClick={() => window.newsApp.accounts.logout()}>
              Log out
            </button>
          </div>
        )}
      </header>

      <RefreshBanner job={job} error={refreshError} onDismiss={dismissBanner} />

      <main>
        {page === "feed" && (
          <FeedPage
            feedVersion={feedVersion}
            isRefreshing={isRunning}
            onRefresh={handleRefresh}
            onGoToSettings={() => setPage("settings")}
          />
        )}
        {page === "saved" && <SavedPage />}
        {page === "settings" && <SettingsPage />}
      </main>
    </div>
  );
}
