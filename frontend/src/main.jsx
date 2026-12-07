import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import AccountGate from "./components/AccountGate";
import "./styles.css";

// Inside the desktop app with nobody signed in: show the login screen. In a plain browser
// (npm run dev without Electron) there are no accounts, so go straight to the app.
const needsLogin = Boolean(window.newsApp?.accounts) && !window.newsApp.apiBase;

createRoot(document.getElementById("root")).render(
  <StrictMode>{needsLogin ? <AccountGate /> : <App />}</StrictMode>
);