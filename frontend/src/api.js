// The ONLY file that knows how to talk to the backend. Components call these functions
// and never use fetch() directly, so if a URL changes (or Electron changes how we
// connect), there's exactly one place to edit.

const BASE_URL = window.newsApp?.apiBase ?? import.meta.env.VITE_API_URL ?? "http://127.0.0.1:8000";
const TOKEN = window.newsApp?.apiToken ?? import.meta.env.VITE_APP_TOKEN;

async function request(path, { method = "GET", body } = {}) {
  const headers = {};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (TOKEN) headers["X-App-Token"] = TOKEN;

  let response;
  try {
    response = await fetch(`${BASE_URL}${path}`, {
      method,
      headers,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
  } catch {
    // fetch() only throws when the request never got an answer (server down, wrong port...)
    throw new Error("Can't reach the backend.");
  }

  if (!response.ok) {
    // FastAPI sends errors as JSON: {"detail": "message"} or, for validation
    // errors, {"detail": [{"msg": "..."}, ...]}
    let message = `Request failed (${response.status})`;
    try {
      const data = await response.json();
      if (typeof data.detail === "string") message = data.detail;
      else if (Array.isArray(data.detail)) message = data.detail.map((d) => d.msg).join("; ");
    } catch {
      // the error body wasn't JSON; keep the generic message
    }
    throw new Error(message);
  }

  if (response.status === 204) return null; // "No Content": success with nothing to parse
  return response.json();
}

export const api = {
  // topics
  getTopics: () => request("/topics"),
  addTopic: (name) => request("/topics", { method: "POST", body: { name } }),
  deleteTopic: (id) => request(`/topics/${id}`, { method: "DELETE" }),

  // sources
  getSources: () => request("/sources"),
  addSource: (url) => request("/sources", { method: "POST", body: { url } }),
  deleteSource: (id) => request(`/sources/${id}`, { method: "DELETE" }),
  testSource: (url) => request("/sources/test", { method: "POST", body: { url } }),

  // settings
  getSettings: () => request("/settings"),
  saveSettings: (settings) => request("/settings", { method: "PUT", body: settings }),
  getDisplay: () => request("/display"),
  saveDisplay: (d) => request("/display", { method: "PUT", body: d }),

  // refresh jobs
  startRefresh: () => request("/refresh", { method: "POST" }),
  getJob: (id) => request(`/jobs/${id}`),

  // articles
  getArticles: (includeRejected = false) =>
    request(`/articles?include_rejected=${includeRejected}`),
  getSaved: () => request("/saved"),
  saveArticle: (id) => request(`/articles/${id}/save`, { method: "POST" }),
  unsaveArticle: (id) => request(`/articles/${id}/save`, { method: "DELETE" }),
  setFeedback: (id, relevant) =>
    request(`/articles/${id}/feedback`, { method: "PUT", body: { relevant } }),
  clearFeedback: (id) => request(`/articles/${id}/feedback`, { method: "DELETE" }),

  //diagnostics
  getDiagnostics: () => request("/diagnostics"),

  //ai configuration
  getAIConfig: () => request("/ai/config"),
  setAIConfig: (body) => request("/ai/config", { method: "PUT", body: body }),
  saveAIKey: (api_key) => request("/ai/key", { method: "PUT", body: { api_key } }),
  deleteAIKey: () => request("/ai/key", { method: "DELETE" }),
  testAI: (provider) => request("/ai/test", { method: "POST", body: {provider} }),
  getOllama: () => request("/ai/ollama"),
  startOllamaPull: () => request("/ai/ollama/pull", { method: "POST" }),
  getOllamaPull: () => request("/ai/ollama/pull"),

  getOnboarding: () => request("/onboarding"),
  setOnboarding: (completed) => request("/onboarding", { method: "PUT", body: { completed } }),
  getRecommended: () => request("/sources/recommended"),
};
