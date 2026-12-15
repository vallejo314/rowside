import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from "react";
import _ from "lodash";
import {
  Button,
  Drawer,
  Loader,
  LoadingOverlay,
  MantineProvider,
  NativeSelect,
  Skeleton,
  TextInput,
} from "@mantine/core";
import { useMediaQuery } from "@mantine/hooks";
import { EXPORT_FORMATS, type ExportFormat } from "../api/types";
import { ExportStatus } from "../export/ExportStatus";
import { QueryGrid } from "../grid/QueryGrid";
import { viewerTheme } from "../grid/gridSetup";
import { JsonResultView } from "../json/JsonResultView";
import { ResultArea } from "../ResultArea";
import { SqlEditor } from "../sql/SqlEditor";
import { sqlConfigForDatabaseCatalog } from "../sql/sqlCompletion";
import { DatabaseCatalogPane } from "./DatabaseCatalogPane";
import type { DatabaseExplorerState, DatabaseScope, PendingDatabaseView } from "../database/types";
import type { ViewerRecovery } from "../viewer/types";
import { useDatabaseReaderSession } from "./useDatabaseReaderSession";
import { useDatabaseReaderPosition } from "./useDatabaseReaderPosition";
import { mantineTheme } from "../theme";
import { COMPACT_QUERY } from "../viewer/compactReader";
import { ControlSelect } from "../viewer/ControlSelect";
import classes from "./DatabaseReader.module.css";

type DatabaseReaderProps = { token: string; scope?: DatabaseScope; recovery?: ViewerRecovery };

const NARROW_QUERY = "(max-width: 64rem)";

/** Reset database state when the authorization token changes. */
function DatabaseReader(props: DatabaseReaderProps) {
  return <DatabaseReaderSession key={props.token} {...props} />;
}

/** Retain drafts and results when switching between granted database resources. */
function DatabaseReaderSession({ token, scope, recovery }: DatabaseReaderProps) {
  const [mode, setMode] = useState<"dark" | "light">("dark");
  const [desktopPaneOpen, setDesktopPaneOpen] = useState(true);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const browseButtonRef = useRef<HTMLButtonElement>(null);
  const [controlsOpen, setControlsOpen] = useState(false);
  const [explorerSnapshot, setExplorerSnapshot] = useState<{
    resourceId: string;
    state: DatabaseExplorerState;
  } | null>(null);
  const isNarrow = useMediaQuery(NARROW_QUERY, window.matchMedia(NARROW_QUERY).matches, {
    getInitialValueInEffect: false,
  });
  const compact = useMediaQuery(COMPACT_QUERY, window.matchMedia(COMPACT_QUERY).matches, {
    getInitialValueInEffect: false,
  });
  const controlsVisible = compact && controlsOpen;
  const {
    resources,
    resourcesError,
    sourceUnavailable,
    sessionExpired,
    retryResources,
    selectedId,
    selectedResource,
    selectedEngine,
    session,
    refreshCatalog,
    chooseCatalogQuery,
    clearActiveView,
    setViewName,
    setResultView,
    retryViews,
    setDraft,
    selectResource,
    running,
    resuming,
    resumeAvailable,
    resumeResult,
    positionTracking,
    observeReadingPosition,
    getPagePosition,
    checkingResult,
    controlsBusy,
    launch,
    launchError,
    launchLoading,
    initialViewFailed,
    retryLaunch,
    pendingView,
    exportFlow,
    api,
    observeGrid,
    observeColumns,
    runQuery,
    openSaved,
    saveView,
    shareView,
    copyView,
    deleteView,
  } = useDatabaseReaderSession(token, scope, recovery);
  const { mainRef, contentRef, noteInput, observePage, restorePage, observeTable, observeJson } =
    useDatabaseReaderPosition({
      key: JSON.stringify([selectedId, session.result?.result_id, session.resultView, session.grid]),
      enabled: positionTracking && !drawerOpen && !controlsVisible && !pendingView && !checkingResult && !running,
      compact,
      getPagePosition,
      observe: observeReadingPosition,
    });
  const sqlConfig = useMemo(
    () =>
      selectedEngine
        ? sqlConfigForDatabaseCatalog(session.catalog ?? { database_name: "", columns: [] }, selectedEngine)
        : undefined,
    [session.catalog, selectedEngine],
  );
  const showResultStatus =
    running ||
    resuming ||
    checkingResult !== null ||
    (!controlsVisible && Boolean(exportFlow.error || exportFlow.prepared));
  const resultPaneClass = `viewer__result-pane ${showResultStatus ? "" : classes.resultGap}`;

  useEffect(() => {
    const media = window.matchMedia(NARROW_QUERY);
    const closeOnWide = (event: MediaQueryListEvent) => {
      if (!event.matches) setDrawerOpen(false);
    };
    media.addEventListener("change", closeOnWide);
    const controlsMedia = window.matchMedia(COMPACT_QUERY);
    const closeControlsOnWide = (event: MediaQueryListEvent) => {
      if (!event.matches) setControlsOpen(false);
    };
    controlsMedia.addEventListener("change", closeControlsOnWide);
    return () => {
      media.removeEventListener("change", closeOnWide);
      controlsMedia.removeEventListener("change", closeControlsOnWide);
    };
  }, []);

  const rememberExplorerState = useCallback(
    (state: DatabaseExplorerState) => {
      setExplorerSnapshot((current) =>
        current?.resourceId === selectedId && _.isEqual(current.state, state)
          ? current
          : { resourceId: selectedId, state },
      );
    },
    [selectedId],
  );

  const catalogPane = selectedEngine && (
    <DatabaseCatalogPane
      key={`catalog:${selectedId}`}
      sourceLabel={selectedResource?.label ?? "Database Source"}
      engine={selectedEngine}
      catalog={session.catalog}
      error={session.catalogError}
      collapsed={!isNarrow && !desktopPaneOpen}
      queryDisabled={pendingView !== null}
      initialState={explorerSnapshot?.resourceId === selectedId ? explorerSnapshot.state : null}
      onStateChange={rememberExplorerState}
      onToggle={isNarrow ? undefined : () => setDesktopPaneOpen((open) => !open)}
      onRefresh={refreshCatalog}
      onUseQuery={(target) => {
        if (pendingView) return;
        chooseCatalogQuery(target);
        if (isNarrow) setDrawerOpen(false);
      }}
    />
  );
  const savedControls = selectedResource && (
    <section className={classes.saved} aria-label="Saved Views">
      <label className={classes.control}>
        <span>Saved Views</span>
        <NativeSelect
          aria-label="Saved Views"
          value={session.activeView ? `${session.activeView.kind}:${session.activeView.id}` : ""}
          disabled={controlsBusy || !session.views}
          onChange={(event) => {
            const value = event.currentTarget.value;
            const selected = session.views?.find((item) => `${item.kind}:${item.id}` === value);
            if (selected) void openSaved(selected);
            else clearActiveView();
          }}
        >
          <option value="">New View</option>
          {(["private", "shared"] as const).map((kind) => (
            <optgroup key={kind} label={kind === "private" ? "Private Views" : "Shared Views"}>
              {session.views
                ?.filter((view) => view.kind === kind)
                .map((view) => (
                  <option key={view.id} value={`${view.kind}:${view.id}`}>
                    {view.name}
                  </option>
                ))}
            </optgroup>
          ))}
        </NativeSelect>
      </label>
      <label className={classes.control}>
        <span>View Name</span>
        <TextInput
          aria-label="View Name"
          value={session.viewName}
          maxLength={100}
          disabled={controlsBusy}
          onChange={(event) => setViewName(event.currentTarget.value)}
        />
      </label>
      <Button
        variant="light"
        disabled={!session.result || !session.viewName.trim() || controlsBusy}
        onClick={() => void saveView()}
      >
        {session.activeView ? "Update View" : "Save View"}
      </Button>
      {session.activeView?.kind === "private" && (
        <Button variant="light" disabled={!launch?.launch.thread || controlsBusy} onClick={() => void shareView()}>
          Share View
        </Button>
      )}
      {session.activeView?.kind === "shared" && (
        <Button variant="light" disabled={controlsBusy} onClick={() => void copyView()}>
          Copy to Private
        </Button>
      )}
      {session.activeView && (
        <Button variant="light" color="red" disabled={controlsBusy} onClick={() => void deleteView()}>
          Delete View
        </Button>
      )}
    </section>
  );
  const resultControls = selectedResource && session.result && (
    <section className={classes.resultControls} aria-label="Result Controls">
      <label className={classes.control}>
        <span>View</span>
        <NativeSelect
          aria-label="Result View"
          value={session.resultView}
          disabled={controlsBusy}
          onChange={(event) => setResultView(event.currentTarget.value as "table" | "json")}
        >
          <option value="table">Table</option>
          <option value="json">JSON</option>
        </NativeSelect>
      </label>
      <label className={classes.control}>
        <span>Export</span>
        <NativeSelect
          aria-label="Export Query Result"
          value=""
          disabled={exportFlow.exporting || controlsBusy}
          onChange={(event) => void exportFlow.prepare(event.currentTarget.value as ExportFormat)}
        >
          <option value="" disabled>
            {exportFlow.exporting ? "Exporting…" : "Export Query Result"}
          </option>
          {EXPORT_FORMATS.map(({ value, label }) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </NativeSelect>
      </label>
    </section>
  );
  const sourceControls = (
    <div className={classes.controls}>
      <div className={classes.control}>
        <ControlSelect
          aria-label="Database Source"
          label="Source"
          classNames={{ label: classes.controlLabel }}
          placeholder="Choose Source"
          value={selectedId || null}
          data={[
            { value: "", label: "Choose Source" },
            ...(resources?.map(({ id, label }) => ({ value: id, label })) ?? []),
          ]}
          disabled={controlsBusy || !resources || sessionExpired}
          onChange={(value) => {
            if (value === null) return;
            setExplorerSnapshot(null);
            selectResource(value);
          }}
        />
      </div>
      <div className={classes.control}>
        <ControlSelect
          aria-label="Theme"
          label="Theme"
          classNames={{ label: classes.controlLabel }}
          value={mode}
          data={[
            { value: "dark", label: "Dark" },
            { value: "light", label: "Light" },
          ]}
          onChange={(value) => {
            if (value === "dark" || value === "light") setMode(value);
          }}
        />
      </div>
    </div>
  );
  const exportStatus = (
    <>
      {exportFlow.error && (
        <p className="viewer__error" role="alert">
          {exportFlow.error}
        </p>
      )}
      {exportFlow.prepared && (
        <ExportStatus
          prepared={exportFlow.prepared}
          copied={exportFlow.copied}
          copying={exportFlow.copying}
          linkInputRef={exportFlow.linkInputRef}
          onCopy={() => void exportFlow.copyLink()}
        />
      )}
    </>
  );
  const viewFeedback = selectedResource && (
    <>
      {!session.views && !session.viewsError && <p role="status">Loading saved views…</p>}
      {session.viewsError && (
        <p className="viewer__error" role="alert">
          {session.viewsError}{" "}
          <Button size="xs" variant="subtle" disabled={controlsBusy} onClick={retryViews}>
            Retry Saved Views
          </Button>
        </p>
      )}
      {session.notice && (
        <p className="viewer__error" role="alert">
          {session.notice}{" "}
          {initialViewFailed && !launchError && (
            <Button size="xs" variant="subtle" loading={launchLoading} disabled={controlsBusy} onClick={retryLaunch}>
              Retry Saved View
            </Button>
          )}
        </p>
      )}
    </>
  );

  const browseButton = isNarrow && selectedResource && (
    <Button
      ref={browseButtonRef}
      className={classes.paneToggle}
      variant="light"
      aria-controls="database-schema-pane"
      aria-expanded={drawerOpen}
      aria-haspopup="dialog"
      onClick={() => setDrawerOpen(true)}
    >
      Browse DB
    </Button>
  );

  return (
    <MantineProvider theme={mantineTheme} forceColorScheme={mode}>
      <main
        ref={mainRef}
        className={`viewer viewer--${mode}${compact ? " viewer--compact" : ""} ag-theme-mode ${classes.page}`}
        data-ag-theme-mode={mode}
        onScroll={observePage}
        onPointerDownCapture={noteInput}
        onPointerMoveCapture={(event) => {
          if (event.buttons !== 0) noteInput(event);
        }}
        onTouchMoveCapture={noteInput}
        onWheelCapture={noteInput}
        onKeyDownCapture={noteInput}
      >
        <header className={`viewer__header ${compact ? classes.compactHeader : classes.header}`}>
          {compact ? (
            <>
              {selectedResource ? (
                browseButton
              ) : (
                <div className="viewer__heading">
                  <h1>Choose a Source</h1>
                </div>
              )}
              <div className="viewer__controls">
                <Button
                  variant="light"
                  aria-haspopup="dialog"
                  aria-expanded={controlsOpen}
                  onClick={() => setControlsOpen(true)}
                >
                  Controls
                </Button>
              </div>
            </>
          ) : (
            <>
              <h1 className={classes.screenReaderTitle}>{selectedEngine?.readerTitle ?? "Database Reader"}</h1>
              {savedControls}
              {resultControls}
              {sourceControls}
            </>
          )}
        </header>
        <Drawer
          opened={controlsVisible}
          onClose={() => setControlsOpen(false)}
          title="Controls"
          closeButtonProps={{ "aria-label": "Close Controls", className: "viewer__touch-close" }}
          position="right"
          size="min(26rem, 92vw)"
        >
          <div className={`viewer__mobile-controls ${classes.mobileControls}`}>
            {sourceControls}
            {savedControls}
            {controlsVisible && viewFeedback}
            {resultControls}
            {controlsVisible && exportStatus}
          </div>
        </Drawer>
        {!resources && !resourcesError && <p role="status">Loading sources…</p>}
        {resourcesError && (
          <p className="viewer__error" role="alert">
            {resourcesError}{" "}
            <Button variant="subtle" onClick={retryResources}>
              Retry Sources
            </Button>
          </p>
        )}
        {sessionExpired && (
          <p className="viewer__error" role="alert">
            The database session expired. Reopen the Rowside card in Slack.
          </p>
        )}
        {!sessionExpired && resources?.length === 0 && <p>No database resources are available for this account.</p>}
        {!sessionExpired && sourceUnavailable && (
          <p className="viewer__error" role="alert">
            The previous database source is unavailable. Choose a source to continue.
          </p>
        )}
        {!sessionExpired && launchError && (
          <p className="viewer__error" role="alert">
            {launchError}{" "}
            <Button variant="subtle" loading={launchLoading} disabled={controlsBusy} onClick={retryLaunch}>
              Retry Launch
            </Button>
          </p>
        )}
        {selectedResource && (
          <div
            className={`${classes.workspace} ${isNarrow ? "" : desktopPaneOpen ? classes.workspaceWithPane : classes.workspaceWithCollapsedPane}`}
          >
            {isNarrow ? (
              <Drawer
                opened={drawerOpen}
                onClose={() => setDrawerOpen(false)}
                returnFocus={false}
                onExitTransitionEnd={() => browseButtonRef.current?.focus({ preventScroll: true })}
                title="Database Explorer"
                closeButtonProps={{ "aria-label": "Close Database Explorer", className: "viewer__touch-close" }}
                size="min(24rem, 90vw)"
                keepMounted
              >
                <div id="database-schema-pane">{catalogPane}</div>
              </Drawer>
            ) : (
              <aside id="database-schema-pane" className={classes.catalogColumn}>
                {catalogPane}
              </aside>
            )}
            <div className={classes.queryWorkspace} ref={contentRef}>
              {!compact && browseButton}
              {!controlsVisible && viewFeedback}
              {compact && <h1 className={classes.sourceTitle}>{selectedResource.label}</h1>}
              <_SavedViewStage pending={pendingView}>
                <SqlEditor
                  key={selectedId}
                  mode={mode}
                  sqlDraft={session.draft}
                  viewName={
                    compact && session.activeView
                      ? `${session.activeView.name} · ${session.activeView.kind === "shared" ? "Shared" : "Private"}`
                      : null
                  }
                  defaultSql=""
                  sqlConfig={sqlConfig}
                  onSqlDraftChange={setDraft}
                  onRun={runQuery}
                  disabled={controlsBusy}
                />
                {resumeAvailable && (
                  <div className={classes.resume}>
                    <Button
                      variant="light"
                      loading={resuming}
                      disabled={controlsBusy}
                      onClick={() => void resumeResult()}
                    >
                      Resume Result
                    </Button>
                    <p>Rerun the previous query against current data.</p>
                  </div>
                )}
                {showResultStatus && (
                  <ResultArea
                    feedback={
                      running ? (
                        <p role="status">Running query…</p>
                      ) : resuming ? (
                        <p role="status">Resuming result…</p>
                      ) : checkingResult ? (
                        <p role="status">Checking saved result…</p>
                      ) : null
                    }
                  >
                    {!controlsVisible && (exportFlow.error || exportFlow.prepared) && exportStatus}
                  </ResultArea>
                )}
                {session.result && !checkingResult && (
                  <>
                    <div className={resultPaneClass} hidden={session.resultView !== "table"}>
                      <QueryGrid
                        resultId={session.result.result_id}
                        firstBlock={session.result.block}
                        theme={viewerTheme}
                        fetchRows={api.fetchRows}
                        fetchValues={api.fetchValues}
                        initialGridState={session.grid}
                        firstBlockState={session.firstBlockState}
                        columnLayout={session.columns}
                        onColumnLayoutChange={observeColumns}
                        onResultViewStateChange={observeGrid}
                        initialPosition={session.readingPosition.tablePosition}
                        onPositionChange={positionTracking && session.resultView === "table" ? observeTable : undefined}
                        onViewportReady={positionTracking && session.resultView === "table" ? restorePage : undefined}
                      />
                    </div>
                    {session.resultView === "json" && (
                      <div className={resultPaneClass}>
                        <JsonResultView
                          resultId={session.result.result_id}
                          gridState={session.grid}
                          visible
                          fetchJson={api.fetchJson}
                          initialPosition={session.readingPosition.jsonPosition}
                          onPositionChange={positionTracking ? observeJson : undefined}
                          onViewportReady={positionTracking ? restorePage : undefined}
                        />
                      </div>
                    )}
                  </>
                )}
              </_SavedViewStage>
            </div>
          </div>
        )}
      </main>
    </MantineProvider>
  );
}

function _SavedViewStage({ pending, children }: { pending: PendingDatabaseView | null; children: ReactNode }) {
  if (pending?.first)
    return (
      <div className={classes.initialView} aria-busy="true">
        <_OpeningMessage name={pending.name} />
        <Skeleton className={classes.mutedSkeleton} height="8rem" radius="sm" />
        <Skeleton className={`${classes.mutedSkeleton} ${classes.resultSkeleton}`} radius="sm" />
      </div>
    );
  return (
    <div className={classes.queryStage} aria-busy={pending ? "true" : undefined}>
      <div className={classes.queryStageContent} inert={Boolean(pending)}>
        {children}
      </div>
      {pending && (
        <LoadingOverlay
          visible
          overlayProps={{ backgroundOpacity: 0.5 }}
          loaderProps={{
            children: <_OpeningMessage name={pending.name} />,
          }}
        />
      )}
    </div>
  );
}

function _OpeningMessage({ name }: { name: string }) {
  return (
    <div className={classes.openingMessage} role="status">
      <Loader size="sm" /> <span>Opening {name}…</span>
    </div>
  );
}

export { DatabaseReader };
