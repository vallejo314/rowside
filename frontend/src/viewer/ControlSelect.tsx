/** In-page Mantine `Select` wrapper used by viewer and mobile drawer controls. */

import { Select, type SelectProps } from "@mantine/core";
import type { Ref } from "react";

type ControlSelectProps = Omit<SelectProps, "allowDeselect" | "comboboxProps"> & { ref?: Ref<HTMLInputElement> };

/** Render a non-deselectable Mantine `Select` with `withinPortal: false` so options stay inside enclosing drawers. */
function ControlSelect(props: ControlSelectProps) {
  return <Select {...props} allowDeselect={false} comboboxProps={{ withinPortal: false }} />;
}

export { ControlSelect };
