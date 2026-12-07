import { useEffect, useState } from "react";
import { api } from "../api";

const LABELS = {
    cybersecurity: "Cybersecurity",
    tech: "Technology",
    science: "Science and health",
    world: "World news",
};

export default function RecommendedSources({ existingUrls, onAdded }) {
    const [catalog, setCatalog] = useState(null);
    const [checked, setChecked] = useState(new Set());
    const [results, setResults] = useState({});     // url -> { ok, text }
    const [testing, setTesting] = useState(null);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState("");

    useEffect(() => {
        api.getRecommended().then(setCatalog).catch((e) => setError(e.message));
    }, []);

    if (error && !catalog) return <p className="error-text">{error}</p>;
    if (!catalog) return <p className="muted">Loading…</p>;
    if (catalog.length === 0) return <p className="muted">No recommendations are available.</p>;

    const have = new Set(existingUrls);
    const groups = Object.keys(LABELS)
        .map((cat) => [cat, catalog.filter((e) => e.category === cat)])
        .filter(([, entries]) => entries.length > 0);

    function toggle(url) {
        setChecked((prev) => {
        const next = new Set(prev);
        next.has(url) ? next.delete(url) : next.add(url);
        return next;
        });
    }

    function selectAll(entries) {
        setChecked((prev) => {
        const next = new Set(prev);
        entries.filter((e) => !have.has(e.url)).forEach((e) => next.add(e.url));
        return next;
        });
    }

    async function test(entry) {
        setTesting(entry.url);
        try {
        const r = await api.testSource(entry.url);
        setResults((prev) => ({ ...prev, [entry.url]: { ok: r.ok, text: r.message } }));
        } catch (e) {
        setResults((prev) => ({ ...prev, [entry.url]: { ok: false, text: e.message } }));
        }
        setTesting(null);
    }

    async function addSelected() {
        setBusy(true);
        setError("");
        const failed = [];
        for (const url of checked) {
        try {
            await api.addSource(url);
        } catch (e) {
            if (!/already/i.test(e.message)) failed.push(`${url}: ${e.message}`);
        }
        }
        setChecked(new Set());
        await onAdded();                       // parent reloads its source list
        setBusy(false);
        if (failed.length) setError(failed.join("; "));
    }

    return (
        <div>
        {groups.map(([cat, entries]) => (
            <div key={cat} className="rec-group">
            <h4>
                {LABELS[cat]}{" "}
                <button className="link-btn" onClick={() => selectAll(entries)}>Select all</button>
            </h4>
            {entries.map((e) => (
                <div key={e.url} className="rec-row">
                <input type="checkbox" disabled={have.has(e.url)}
                        checked={have.has(e.url) || checked.has(e.url)} onChange={() => toggle(e.url)} />
                <div className="rec-main">
                    <strong>{e.name}</strong>{have.has(e.url) && <span className="muted small"> · added</span>}
                    <div className="muted small">{e.description}</div>
                    {results[e.url] && (
                    <div className={results[e.url].ok ? "success-text small" : "error-text small"}>
                        {results[e.url].text}
                    </div>
                    )}
                </div>
                <button className="link-btn" disabled={testing === e.url} onClick={() => test(e)}>
                    {testing === e.url ? "Testing…" : "Test"}
                </button>
                </div>
            ))}
            </div>
        ))}
        <button className="primary-btn" disabled={busy || checked.size === 0} onClick={addSelected}>
            {busy ? "Adding…" : `Add selected (${checked.size})`}
        </button>
        {error && <p className="error-text">{error}</p>}
        </div>
    );
}