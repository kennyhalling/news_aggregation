import { useEffect, useState } from "react";
import { api } from "../api";
import ArticleCard from "./ArticleCard";

export default function SavedPage() {
  const [articles, setArticles] = useState(null);
  const [display, setDisplay] = useState(null);
  const [error, setError] = useState(null);

  // An empty dependency list [] means: run once, when the page first appears.
  useEffect(() => {
    api
      .getSaved()
      .then(setArticles)
      .catch((e) => setError(e.message));

    api.getDisplay().then(setDisplay).catch(() => {});
  }, []);

  function handleChange(updated) {
    setArticles((current) =>
      current.flatMap((a) => {
        if (a.id !== updated.id) return [a];
        if (!updated.saved) return []; // un-saving removes it from this page
        return [updated];
      })
    );
  }

  let content;
  if (error) content = <div className="empty error-text">{error}</div>;
  else if (articles === null) content = <div className="empty muted">Loading…</div>;
  else if (articles.length === 0)
    content = (
      <div className="empty">
        <p>Nothing saved yet.</p>
        <p className="muted">Press ☆ Save on any story in your feed to keep it here.</p>
      </div>
    );
  else
    content = (
      <div className="card-list">
        {articles.map((a) => (
          <ArticleCard key={a.id} article={a} onChange={handleChange} display={display}/>
        ))}
      </div>
    );

  return (
    <section>
      <div className="page-header">
        <h2>Saved stories</h2>
      </div>
      {content}
    </section>
  );
}
