import { page, userEvent } from "vitest/browser";

type Control = ReturnType<typeof page.getByRole>;

/** Choose an option from a native or page-rendered control. */
async function chooseControl(control: Control, value: string): Promise<void> {
  if (control.element().tagName === "SELECT") {
    await userEvent.selectOptions(control, value);
    return;
  }
  await userEvent.click(control);
  const option = page
    .getByRole("option")
    .elements()
    .find((element) => element.getAttribute("value") === value);
  if (!option) throw new Error(`Control option is unavailable: ${value}`);
  await userEvent.click(page.elementLocator(option));
}

export { chooseControl };
