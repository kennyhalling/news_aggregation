import { useEffect, useState } from "react";
import { api } from "../api";
import ArticleCard from "./ArticleCard";

export default function FeedPage({ feedVersion, isRefreshing, onRefresh, onGoToSettings }) {
  const [articles, setArticles] = useState(null); // null means "still loading"
  const [setup, setSetup] = useState({ topics: 0, sources: 0 });
  const [showHidden, setShowHidden] = useState(false);
  const [error, setError] = useState(null);
  const [display, setDisplay] = useState(null);

  // Runs after the first draw, and again whenever feedVersion or showHidden changes
  // (the dependency list at the bottom). feedVersion goes up when a refresh finishes.
  useEffect(() => {
    let cancelled = false; // if the user flips the checkbox mid-request, ignore the stale answer

    async function load() {
      try {
        const [list, topics, sources, disp] = await Promise.all([
          api.getArticles(showHidden),
          api.getTopics(),
          api.getSources(),
          api.getDisplay(),
        ]);
        if (cancelled) return;
        setArticles(list);
        setDisplay(disp);
        setSetup({ topics: topics.length, sources: sources.length });
        setError(null);
      } catch (e) {
        if (!cancelled) setError(e.message);
      }
    }

    load();
    return () => {
      cancelled = true;
    };
  }, [feedVersion, showHidden]);

  function handleChange(updated) {
    setArticles((current) =>
      current.flatMap((a) => {
        if (a.id !== updated.id) return [a];
        // A thumbs-down removes the story from the feed (unless "show hidden" is on)
        if (updated.feedback === false && !showHidden) return [];
        return [updated];
      })
    );
  }

  const needsSetup = setup.topics === 0 || setup.sources === 0;

  let content;
  if (error) {
    content = <div className="empty error-text">{error}</div>;
  } else if (articles === null) {
    content = <div className="empty muted">Loading…</div>;
  } else if (needsSetup) {
    content = (
      <div className="empty">
        <p>To get started, add at least one topic and one news source.</p>
        <button className="primary-btn" onClick={onGoToSettings}>
          Go to Settings
        </button>
      </div>
    );
  } else if (articles.length === 0) {
    content = (
      <div className="empty">
        <p>No stories to show yet.</p>
        <p className="muted">
          Press Refresh to fetch news. If you already did, try broader topics or a longer timeframe
          in Settings.
        </p>
      </div>
    );
  } else {
    content = (
      <div className="card-list">
        {articles.map((a) => (
          <ArticleCard key={a.id} article={a} onChange={handleChange} display={display}/>
        ))}
      </div>
    );
  }

  return (
    <section>
      <div className="page-header">
        <h2>Your feed</h2>
        <div className="page-tools">
          <label className="checkbox">
            <input
              type="checkbox"
              checked={showHidden}
              onChange={(e) => setShowHidden(e.target.checked)}
            />
            Show hidden stories
          </label>
          <button className="primary-btn" onClick={onRefresh} disabled={isRefreshing || needsSetup}>
            {isRefreshing ? "Refreshing…" : "Refresh"}
          </button>
        </div>
      </div>
      {content}
    </section>
  );
}
