import { useState } from "react";

// Shown only inside the desktop app, before anyone has signed in (no backend is running yet).
export default function AccountGate() {
    const [mode, setMode] = useState("login");           // "login" or "create"
    const [email, setEmail] = useState("");
    const [password, setPassword] = useState("");
    const [confirm, setConfirm] = useState("");
    const [error, setError] = useState("");
    const [busy, setBusy] = useState(false);

    async function submit(event) {
        event.preventDefault();
        setError("");
        if (mode === "create" && password !== confirm) {
        setError("The two passwords don't match.");
        return;
        }
        setBusy(true);
        const accounts = window.newsApp.accounts;
        const result = mode === "create"
        ? await accounts.create(email, password)
        : await accounts.login(email, password);
        // On success the app replaces this window, so there is nothing more to do here.
        if (result && result.ok) return;
        setError(result?.error || "Something went wrong.");
        setBusy(false);
    }

    return (
        <div className="auth">
        <form className="panel" onSubmit={submit}>
            <h2>{mode === "create" ? "Create an account" : "Sign in"}</h2>
            <p className="muted small">
            Accounts keep each person's topics, saved articles and settings separate on this
            computer. They never leave it.
            </p>
            <input type="email" placeholder="Email" value={email} autoFocus
                onChange={(e) => setEmail(e.target.value)} disabled={busy} />
            <input type="password" placeholder="Password" value={password}
                onChange={(e) => setPassword(e.target.value)} disabled={busy} />
            {mode === "create" && (
            <>
                <input type="password" placeholder="Repeat the password" value={confirm}
                    onChange={(e) => setConfirm(e.target.value)} disabled={busy} />
                <p className="muted small">At least 8 characters. There is no password reset, so keep it somewhere safe.</p>
            </>
            )}
            {error && <p className="error-text">{error}</p>}
            <button type="submit" className="primary-btn" disabled={busy || !email || !password}>
            {busy ? "Please wait…" : mode === "create" ? "Create account" : "Sign in"}
            </button>
            <button type="button" className="link-btn" disabled={busy}
                    onClick={() => { setError(""); setMode(mode === "create" ? "login" : "create"); }}>
            {mode === "create" ? "I already have an account" : "Create a new account"}
            </button>
        </form>
        </div>
    );
}