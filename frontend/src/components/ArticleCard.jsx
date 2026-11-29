import { useState } from "react";
import { api } from "../api";

function timeAgo(isoString) {
  const seconds = (Date.now() - new Date(isoString).getTime()) / 1000;
  const units = [
    ["day", 86400],
    ["hour", 3600],
    ["minute", 60],
  ];
  const formatter = new Intl.RelativeTimeFormat("en", { numeric: "auto" });
  for (const [unit, size] of units) {
    if (seconds >= size) return formatter.format(-Math.floor(seconds / size), unit);
  }
  return "just now";
}

function truncate(text, max) {
  if (!text) return "";
  return text.length > max ? text.slice(0, max).trimEnd() + "…" : text;
}

// `onChange` is how the card tells its parent "this article changed" (saved, voted on).
// The parent owns the list, so the parent decides what to do with the update.
export default function ArticleCard({ article, onChange }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  async function run(apiCall, changes) {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await apiCall(); // tell the backend first...
      onChange({ ...article, ...changes }); // ...then update what's on screen
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  const toggleSave = () =>
    run(
      () => (article.saved ? api.unsaveArticle(article.id) : api.saveArticle(article.id)),
      { saved: !article.saved }
    );

  // Clicking the vote that's already active clears it (a toggle).
  const vote = (value) => {
    const clearing = article.feedback === value;
    return run(
      () => (clearing ? api.clearFeedback(article.id) : api.setFeedback(article.id, value)),
      { feedback: clearing ? null : value }
    );
  };

  const summary = truncate(article.summary, 240);

  return (
    <article className={"card" + (article.feedback === false ? " card-dimmed" : "")}>
      <h3 className="card-title">
        <a href={article.url} target="_blank" rel="noreferrer">
          {article.headline}
        </a>
      </h3>

      <p className="card-meta">
        {article.source} · {article.author ?? "Author unknown"} · {timeAgo(article.published)}
      </p>

      <p className={"card-summary" + (summary ? "" : " muted")}>
        {summary || "No summary available yet."}
      </p>

      <div className="card-footer">
        <div className="chips">
          {article.topics.map((t) => (
            <span key={t} className="chip">
              {t}
            </span>
          ))}
        </div>

        <div className="card-actions">
          <button
            className={"action-btn" + (article.saved ? " on" : "")}
            onClick={toggleSave}
            disabled={busy}
            title={article.saved ? "Remove from saved" : "Save for later"}
          >
            {article.saved ? "★ Saved" : "☆ Save"}
          </button>
          <button
            className={"action-btn" + (article.feedback === true ? " on" : "")}
            onClick={() => vote(true)}
            disabled={busy}
            title="This fits what I want"
            aria-label="Relevant"
          >
            👍
          </button>
          <button
            className={"action-btn" + (article.feedback === false ? " on" : "")}
            onClick={() => vote(false)}
            disabled={busy}
            title="This doesn't fit what I want"
            aria-label="Not relevant"
          >
            👎
          </button>
        </div>
      </div>

      {error && <p className="error-text">{error}</p>}
    </article>
  );
}
