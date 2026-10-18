import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, ".", ["ROWSIDE_"]);
  const apiPort = portFromEnv(env.ROWSIDE_DEMO_API_PORT, "ROWSIDE_DEMO_API_PORT", 8000);
  const frontendPort = portFromEnv(env.ROWSIDE_DEMO_FRONTEND_PORT, "ROWSIDE_DEMO_FRONTEND_PORT", 5173);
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
