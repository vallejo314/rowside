/**
 * Browser entry point mounting the embedded Slack viewer, database reader landing,
 * local demo thread, or default file viewer `<App />`.
 *
 * On `/embed/viewer`, extracts and strips the one-time launch ticket from
 * browser history before rendering `<EmbeddedApp />`.
 */

import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { EmbeddedApp } from "./embed/EmbeddedApp";
import { ReaderLanding } from "./embed/ReaderLanding";
import { takeLaunchTicket } from "./embed/embedSession";
import { DemoThread } from "./viewer/DemoThread";
import "@mantine/core/styles.css";
import "./styles.css";

const root = document.getElementById("root");

if (!root) {
  throw new Error("Viewer root element is missing");
}

const embedded = window.location.pathname === "/embed/viewer";
const reference = embedded ? new URL(window.location.href).searchParams.get("launch") : null;
const ticket = embedded
  ? takeLaunchTicket(window.location.href, (path) => window.history.replaceState(null, "", path))
  : null;

createRoot(root).render(
  <StrictMode>
    {embedded ? (
      <EmbeddedApp ticket={ticket} reference={reference} />
    ) : window.location.pathname === "/reader" ? (
      <ReaderLanding />
    ) : window.location.pathname === "/demo-thread" ? (
      <DemoThread />
    ) : (
      <App />
    )}
  </StrictMode>,
);
