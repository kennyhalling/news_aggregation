// PROPS: inputs a parent passes into a component, like function arguments.
// This component owns no state; it just draws whatever job/error it is given.
export default function RefreshBanner({ job, error, onDismiss }) {
  if (error) {
    return (
      <div className="banner banner-error">
        <div className="banner-main">
          <span>{error}</span>
          <button className="icon-btn" onClick={onDismiss} aria-label="Dismiss">
            ✕
          </button>
        </div>
      </div>
    );
  }

  if (!job) return null; // returning null draws nothing

  const running = job.status === "queued" || job.status === "running";
  const kind = job.status === "error" ? "error" : job.status === "done" ? "success" : "info";
  const percent = Math.round(job.progress * 100);

  return (
    <div className={`banner banner-${kind}`}>
      <div className="banner-main">
        <span>{job.message}</span>
        {!running && (
          <button className="icon-btn" onClick={onDismiss} aria-label="Dismiss">
            ✕
          </button>
        )}
      </div>

      {running && (
        <div className="progress">
          <div className="progress-bar" style={{ width: `${percent}%` }} />
        </div>
      )}

      {job.notes.length > 0 && (
        <details className="banner-notes">
          <summary>
            {job.notes.length} note{job.notes.length === 1 ? "" : "s"} from the last refresh
          </summary>
          <ul>
            {job.notes.map((note, i) => (
              <li key={i}>{note}</li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}
