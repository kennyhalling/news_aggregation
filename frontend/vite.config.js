import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  server: {
    // The backend only allows requests from http://localhost:5173 (see CORS in api.py).
    // strictPort makes Vite fail loudly instead of silently picking another port.
    port: 5173,
    strictPort: true,
  },
  // When we package with Electron later, we'll add:  base: "./"
});
