import { useState } from "react";

export default function AddForm({ placeholder, buttonLabel, onAdd }) {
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