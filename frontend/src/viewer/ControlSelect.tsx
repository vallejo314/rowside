import { Select, type SelectProps } from "@mantine/core";
import type { Ref } from "react";

type ControlSelectProps = Omit<SelectProps, "allowDeselect" | "comboboxProps"> & { ref?: Ref<HTMLInputElement> };

/** Keep control options in the page and inside an enclosing dialog. */
function ControlSelect(props: ControlSelectProps) {
  return <Select {...props} allowDeselect={false} comboboxProps={{ withinPortal: false }} />;
}

export { ControlSelect };
