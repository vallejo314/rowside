/** Grouped Mantine `Select` option builder for private and shared saved views. */

type SavedViewOption = {
  id: string;
  kind: "private" | "shared";
  name: string;
};

/** Build grouped Saved Views options for ControlSelect while preferring the active view's latest name. */
function savedViewSelectData(views: readonly SavedViewOption[] | undefined, activeView: SavedViewOption | null) {
  const listed = views ?? [];
  const missingActive =
    activeView && !listed.some((item) => item.id === activeView.id && item.kind === activeView.kind)
      ? [{ value: `${activeView.kind}:${activeView.id}`, label: activeView.name }]
      : [];
  return [
    { value: "", label: "New View" },
    ...missingActive,
    ...(["private", "shared"] as const).map((kind) => ({
      group: kind === "private" ? "Private Views" : "Shared Views",
      items: listed
        .filter((view) => view.kind === kind)
        .map((view) => ({
          value: `${kind}:${view.id}`,
          label: activeView?.kind === kind && activeView.id === view.id ? activeView.name : view.name,
        })),
    })),
  ];
}

export { savedViewSelectData, type SavedViewOption };
