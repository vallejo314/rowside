import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, ".", ["API_", "FRONTEND_"]);
  const apiPort = portFromEnv(env.API_WEB_DEMO_PORT, "API_WEB_DEMO_PORT", 8000);
  const frontendPort = portFromEnv(env.FRONTEND_WEB_DEMO_PORT, "FRONTEND_WEB_DEMO_PORT", 5173);
  return {
    plugins: [react()],
    server: {
      host: "127.0.0.1",
      port: frontendPort,
      strictPort: true,
      proxy: { "/api": `http://127.0.0.1:${apiPort}` },
    },
  };
});

/** Reject malformed ports before Vite starts or configures its API proxy. */
function portFromEnv(value: string | undefined, name: string, fallback: number): number {
  const port = Number(value || fallback);
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    throw new Error(`${name} must be an integer from 1 to 65535`);
  }
  return port;
}
