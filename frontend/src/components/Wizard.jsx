import { useEffect, useState } from "react";
import { api } from "../api";
import AddForm from "./AddForm";
import AISettings from "./AISettings";
import RecommendedSources from "./RecommendedSources";

const STEPS = ["Welcome", "Topics", "Sources", "AI", "First stories"];
const STARTER_TOPICS = ["Cybersecurity", "Artificial intelligence", "Technology", "Science",
    "Health", "Climate", "Space", "Business", "Politics", "Sports"];

export default function Wizard({ job, isRunning, onRefresh, onFinish }) {
    const [step, setStep] = useState(null);       // null while we check what is already saved
    const [topics, setTopics] = useState([]);
    const [sources, setSources] = useState([]);
    const [provider, setProvider] = useState("unset");
    const [error, setError] = useState("");

    useEffect(() => {
        Promise.all([api.getTopics(), api.getSources(), api.getAIConfig()])
        .then(([t, s, c]) => {
            setTopics(t); setSources(s); setProvider(c.provider);
            if (t.length === 0 && s.length === 0 && c.provider === "unset") setStep(0);
            else if (t.length === 0) setStep(1);
            else if (s.length === 0) setStep(2);
            else if (c.provider === "unset") setStep(3);
            else setStep(4);
        })
        .catch((e) => setError(e.message));
    }, []);

    if (error && step === null) return <div className="empty error-text">{error}</div>;
    if (step === null) return <div className="empty muted">Loading…</div>;

    async function toggleTopic(name) {
        const existing = topics.find((t) => t.name.toLowerCase() === name.toLowerCase());
        try {
        if (existing) {
            await api.deleteTopic(existing.id);
            setTopics((c) => c.filter((t) => t.id !== existing.id));
        } else {
            const t = await api.addTopic(name);
            setTopics((c) => [...c, t]);
        }
        } catch (e) { setError(e.message); }
    }

    async function addTopic(name) {              // used by AddForm, which shows the error itself
        const t = await api.addTopic(name);
        setTopics((c) => [...c, t]);
    }

    async function addSource(url) {
        await api.addSource(url);
        setSources(await api.getSources());
    }

    async function startWithoutAI() {
        try {
        await api.setAIConfig({ provider: "none" });
        setProvider("none");
        setStep(4);
        } catch (e) { setError(e.message); }
    }

    async function finish() {
        try { await api.setOnboarding(true); onFinish(); } catch (e) { setError(e.message); }
    }

    const canNext =
        step === 0 ||
        (step === 1 && topics.length > 0) ||
        (step === 2 && sources.length > 0) ||
        (step === 3 && provider !== "unset");

    return (
        <section className="wizard">
        <div className="wizard-steps">
            {STEPS.map((label, i) => (
            <div key={label} className={"wizard-step" + (i === step ? " active" : i < step ? " done" : "")}>
                {i + 1}. {label}
            </div>
            ))}
        </div>

        {step === 0 && (
            <div className="panel">
            <h2>Welcome to News Aggregator</h2>
            <p>
                It collects articles from the websites you choose, keeps the ones about your topics,
                and learns from your 👍 and 👎. Setup takes about two minutes: pick topics, pick
                websites, and choose how articles are reviewed.
            </p>
            </div>
        )}

        {step === 1 && (
            <div className="panel">
            <h2>What are you interested in?</h2>
            <p className="muted">Click to choose, or type your own. Pick at least one.</p>
            <div className="chips big">
                {STARTER_TOPICS.map((name) => {
                const on = topics.some((t) => t.name.toLowerCase() === name.toLowerCase());
                return (
                    <button key={name} className={"chip-btn" + (on ? " selected" : "")}
                            onClick={() => toggleTopic(name)}>
                    {on ? "✓ " : ""}{name}
                    </button>
                );
                })}
            </div>
            <AddForm placeholder="Add your own topic…" buttonLabel="Add topic" onAdd={addTopic} />
            <div className="chips big">
                {topics.filter((t) => !STARTER_TOPICS.some((s) => s.toLowerCase() === t.name.toLowerCase()))
                .map((t) => (
                    <span key={t.id} className="chip removable">
                    {t.name}
                    <button onClick={() => toggleTopic(t.name)} aria-label={`Remove ${t.name}`}>✕</button>
                    </span>
                ))}
            </div>
            </div>
        )}

        {step === 2 && (
            <div className="panel">
            <h2>Where should it look?</h2>
            <p className="muted">
                Choose websites from our checked list, or add your own. Pick at least one. Click Test
                beside a site to confirm it works.
            </p>
            <RecommendedSources existingUrls={sources.map((s) => s.url)}
                                onAdded={async () => setSources(await api.getSources())} />
            <h4>Or add a site yourself</h4>
            <AddForm placeholder="Add a website, like techcrunch.com" buttonLabel="Add source" onAdd={addSource} />
            <p className="muted small">{sources.length} source{sources.length === 1 ? "" : "s"} added so far.</p>
            </div>
        )}

        {step === 3 && (
            <div>
            <h2>How should articles be reviewed?</h2>
            <p className="muted">Pick one. You can change this any time in Settings.</p>
            <AISettings onChange={(c) => setProvider(c.provider)} />
            <button className="link-btn" onClick={startWithoutAI}>Start without AI</button>
            </div>
        )}

        {step === 4 && (
            <div className="panel">
            <h2>Fetch your first stories</h2>
            <p className="muted">
                This reads your sources and finds stories about your topics. It can take a few minutes
                with many sources or AI review.
            </p>
            {!job && <button className="primary-btn" onClick={onRefresh}>Fetch stories</button>}
            {job && (
                <>
                <p>{job.message}</p>
                {isRunning && (
                    <div className="progress">
                    <div className="progress-bar" style={{ width: `${Math.round(job.progress * 100)}%` }} />
                    </div>
                )}
                {job.status === "error" && <button className="primary-btn" onClick={onRefresh}>Try again</button>}
                {job.status === "done" && <button className="primary-btn" onClick={finish}>Open my feed</button>}
                </>
            )}
            </div>
        )}

        {error && <p className="error-text">{error}</p>}

        <div className="wizard-footer">
            <div>{step > 0 && !isRunning && <button onClick={() => setStep(step - 1)}>Back</button>}</div>
            <div>
            {step < 4 && (
                <button className="primary-btn" disabled={!canNext} onClick={() => { setError(""); setStep(step + 1); }}>
                Next
                </button>
            )}
            </div>
        </div>
        </section>
    );
}