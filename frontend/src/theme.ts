/** Shared Mantine theme configured with teal accents and the viewer font variable. */

import { createTheme } from "@mantine/core";

const mantineTheme = createTheme({ primaryColor: "teal", fontFamily: "var(--viewer-font-family)" });

export { mantineTheme };
