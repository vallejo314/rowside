// @vitest-environment jsdom
import { act } from "react";
import { cleanup, renderHook } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { useDatabaseReaderSessions } from "./useDatabaseReaderSessions";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it.each(["constructor", "warehouse"])("retains an independent session for resource %s", (id) => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  const ui = renderHook(({ selectedId }) => useDatabaseReaderSessions(selectedId), {
    initialProps: { selectedId: id },
  });
  expect(ui.result.current.session.draft).toBe("");
  expect(ui.result.current.session.viewsNeedReload).toBe(true);
  act(() => ui.result.current.updateSession(id, (current) => ({ ...current, draft: "SELECT 1" })));
  expect(ui.result.current.session.draft).toBe("SELECT 1");

  ui.rerender({ selectedId: "another-resource" });
  expect(ui.result.current.session.draft).toBe("");
  act(() => ui.result.current.updateSession("another-resource", (current) => ({ ...current, draft: "SELECT 2" })));
  ui.rerender({ selectedId: id });
  expect(ui.result.current.session.draft).toBe("SELECT 1");
  const sessions = ui.result.current.sessions;
  act(() => ui.result.current.updateSession(id, (current) => current));
  expect(ui.result.current.sessions).toBe(sessions);
});
