import { useEffect, useState } from "react";
import { api } from "../api";

export default function AISettings({onChange}) {
    const [config, setConfig] = useState(null);
    const [keyInput, setKeyInput] = useState("");
    const [busy, setBusy] = useState(false);
    const [result, setResult] = useState(null);   // answer from /ai/test
    const [error, setError] = useState("");
    const [picked, setPicked] = useState(null); 

    async function load() {
        try { setConfig(await api.getAIConfig()); } catch (e) { setError(e.message); }
    }
    useEffect(() => { load(); }, []);
    useEffect(() => { if (config && onChange) onChange(config); }, [config]);

    async function chooseProvider(p) {
        setError(""); setResult(null);
        if (p === "anthropic" && !config.has_api_key) { setPicked(p); return; }  // wait for the key
        try { setConfig(await api.setAIConfig({ provider: p })); setPicked(null); }
        catch (e) { setError(e.message); }
        }

    async function saveAndTest() {
        setBusy(true); setError(""); setResult(null);
        try {
            const target = keyInput.trim() ? "anthropic" : (picked ?? config.provider);
            if (keyInput.trim()) {
                await api.saveAIKey(keyInput);
                await api.setAIConfig({ provider: "anthropic" });
                setPicked(null);
                setKeyInput("");            // never keep the key on screen
                await load();
            }
            setResult(await api.testAI(target));
        } catch (e) { setError(e.message); }
        setBusy(false);
    }

    async function removeKey() {
        try { await api.deleteAIKey(); setResult(null); await load(); } catch (e) { setError(e.message); }
    }

    if (!config) return <p className="muted">Loading…</p>;
    const provider = picked ?? config.provider;

    return (
        <div className="panel">
        <h3>AI review</h3>
        <p className="muted small">
            The AI reads each article and decides how well it matches your topics. You can use
            Claude (online, needs a key), a model on your own computer (free, slower), or none.
        </p>

        {[
            ["anthropic", "Claude (online)"],
            ["ollama", "Local model (on this computer)"],
            ["none", "None: just show articles"],
        ].map(([value, label]) => (
            <label key={value} style={{ display: "block", margin: "6px 0" }}>
            <input type="radio" name="ai-provider" checked={provider === value}
                    onChange={() => chooseProvider(value)} /> {label}
            </label>
        ))}

        {provider === "anthropic" && (
            <div style={{ marginTop: 12 }}>
            <p className="muted small">
                An API key is like a password that lets this app use Claude on your account. Create
                one in the Anthropic Console, then paste it here. It is stored in Windows Credential
                Manager and never shown again.
            </p>
            <p>{config.has_api_key ? "A key is saved." : "No key saved yet."}</p>
            <input type="password" placeholder="Paste API key" value={keyInput}
                    onChange={(e) => setKeyInput(e.target.value)} style={{ width: "100%" }} />
            <div style={{ marginTop: 8 }}>
                <button className="primary-btn" disabled={busy || (!keyInput.trim() && !config.has_api_key)}
                        onClick={saveAndTest}>
                {busy ? "Testing…" : keyInput.trim() ? "Save and test" : "Test"}
                </button>{" "}
                {config.has_api_key && <button onClick={removeKey} disabled={busy}>Remove key</button>}
            </div>
            </div>
        )}

        {provider === "ollama" && (
            <OllamaCard onTest={saveAndTest} busy={busy} />
        )}

        {result && (
            <p className={result.ok ? "success-text" : "error-text"}>
            {result.ok
                ? `Works. One article took ${result.seconds?.toFixed(1)} s; reviewing 40 articles will take about ${result.estimate_minutes} min.`
                : result.message}
            </p>
        )}
        {error && <p className="error-text">{error}</p>}
        </div>
    );
}

function OllamaCard({ onTest, busy }) {
    const [status, setStatus] = useState(null);   // answer from /ai/ollama
    const [pull, setPull] = useState(null);       // answer from /ai/ollama/pull

    async function check() { setStatus(await api.getOllama()); }
    useEffect(() => { check(); }, []);

    // poll while a download runs
    useEffect(() => {
        if (!pull?.running) return;
        const id = setInterval(async () => {
        const p = await api.getOllamaPull();
        setPull(p);
        if (!p.running) check();
        }, 1000);
        return () => clearInterval(id);
    }, [pull?.running]);

    async function download() { setPull(await api.startOllamaPull()); }

    if (!status) return <p className="muted">Checking Ollama…</p>;
    const state = status.state;

    return (
        <div style={{ marginTop: 12 }}>
            <p className="muted small">
                Ollama is a free program that runs AI models on your own computer, so nothing leaves it.
            </p>
            {state === "not_installed" && (
                <p>Ollama isn't installed. <a href="https://ollama.com/download" target="_blank" rel="noreferrer">Download Ollama</a>,
                    install it, then click Check again.</p>)}
            {state === "not_running" && <p>Ollama is installed but not running. Open it from the Start menu, then click Check again.</p>}
            {state === "model_missing" && !pull?.running && (
                <p>Ollama is running, but the model this app uses isn't downloaded yet (about 2 GB).{" "}
                <button className="primary-btn" onClick={download}>Download model</button></p>)}
            {pull?.running && (
                <div>
                    <progress value={pull.percent ?? 0} max="100" style={{ width: "100%" }} />
                    <p className="muted small">{pull.status}{pull.percent != null ? ` · ${pull.percent}%` : ""}</p>
                </div>)}
            {pull?.status === "failed" && <p className="error-text">{pull.error}</p>}
            {state === "ready" && (
                <button className="primary-btn" disabled={busy} onClick={onTest}>
                    {busy ? "Testing…" : "Test"}
                </button>)}{" "}
            <button onClick={check}>Check again</button>
        </div>
    );
}