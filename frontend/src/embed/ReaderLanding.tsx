/** Standalone `/reader` browser landing page directing visitors back to Slack. */

import { MantineProvider, Paper, Text } from "@mantine/core";
import classes from "./ReaderLanding.module.css";

/** Render the dark-mode landing message shown when the `/reader` Work Object URL opens outside Slack. */
function ReaderLanding() {
  return (
    <MantineProvider forceColorScheme="dark">
      <main className={classes.page}>
        <div className={classes.content}>
          <p className={classes.eyebrow}>Rowside</p>
          <h1>SQL Reader</h1>
          <Paper className={classes.source} withBorder p="md">
            <Text>Open the Rowside SQL Reader card in Slack to view your available data sources.</Text>
          </Paper>
        </div>
      </main>
    </MantineProvider>
  );
}

export { ReaderLanding };
