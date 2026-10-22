import { useCallback, useEffect, useState } from "react";
import { Button, MantineProvider, Paper, Text } from "@mantine/core";
import { readMetadataResponse } from "../api/responses";
import classes from "./DatabaseReaderPreview.module.css";

type DatabaseResource = { id: string; label: string; kind: "postgres" };

/** Show authorized resource names before the SQL reader is connected in the next stage. */
export function DatabaseReaderPreview({ token }: { token: string }) {
  const [resources, setResources] = useState<DatabaseResource[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [revision, setRevision] = useState(0);

  const retry = useCallback(() => {
    setError(null);
    setResources(null);
    setRevision((value) => value + 1);
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void fetch("/api/viewer/database/resources", {
      headers: { Authorization: `Bearer ${token}` },
      signal: controller.signal,
    })
      .then((response) => readMetadataResponse<DatabaseResource[]>(response))
      .then((items) => {
        if (!controller.signal.aborted) setResources(items);
      })
      .catch((cause: unknown) => {
        if (!controller.signal.aborted)
          setError(cause instanceof Error ? cause.message : "Could not load data sources.");
      });
    return () => controller.abort();
  }, [revision, token]);

  return (
    <MantineProvider forceColorScheme="dark">
      <main className={classes.page}>
        <div className={classes.content}>
          <p className={classes.eyebrow}>Rowside</p>
          <h1>SQL Reader</h1>
          <Text c="dimmed">Configured data sources available to your Slack account.</Text>
          <section className={classes.sources} aria-label="Available Sources">
            <h2>Available Sources</h2>
            {!resources && !error && <p role="status">Loading sources…</p>}
            {error && (
              <div>
                <p role="alert">{error}</p>
                <Button variant="light" onClick={retry}>
                  Retry
                </Button>
              </div>
            )}
            {resources?.length === 0 && <p>No database resources are available for this account.</p>}
            {resources?.map((source) => (
              <Paper className={classes.source} key={source.id} withBorder p="md">
                <div>
                  <strong>{source.label}</strong>
                  <Text size="sm" c="dimmed">
                    PostgreSQL · {source.id}
                  </Text>
                </div>
                <Text size="sm" c="dimmed">
                  Reader setup is ready. Querying comes in the next stage.
                </Text>
              </Paper>
            ))}
          </section>
        </div>
      </main>
    </MantineProvider>
  );
}
