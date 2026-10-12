import { useMemo, useRef, useState } from "react";
import { type ColDef, type GridOptions } from "ag-grid-community";
import { AgGridReact } from "ag-grid-react";
import { StringFilter } from "./StringFilter";
import { fetchQueryValues } from "./apiMetadata";
import { createQueryDatasource, EXPIRED_RESULT_MESSAGE, type QueryRow, type QueryRowBlock } from "./queryDatasource";

type QueryGridProps = {
  resultId: string;
  firstBlock: QueryRowBlock;
  theme: GridOptions<QueryRow>["theme"];
};

/** Display arbitrary SQL result columns with paged reads from the demo worker. */
export function QueryGrid({ resultId, firstBlock, theme }: QueryGridProps) {
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const gridRef = useRef<AgGridReact<QueryRow>>(null);
  const columns = useMemo<ColDef<QueryRow>[]>(() => firstBlock.columns.map((column, index) => ({
    field: `c${index}`,
    colId: column.name,
    headerName: column.name,
    minWidth: 120,
    flex: 1,
    filter: column.data_type === "VARCHAR" ? { component: StringFilter } : false,
    filterParams: column.data_type === "VARCHAR"
      ? { columnLabel: column.name, loadValues: () => fetchQueryValues(resultId, column.name) }
      : undefined,
  })), [firstBlock, resultId]);
  const datasource = useMemo(
    () => createQueryDatasource(resultId, firstBlock, setError, setLoading),
    [resultId, firstBlock],
  );

  return (
    <>
      {error && (
        <p className="viewer__error" role="alert">
          {error}
          {error !== EXPIRED_RESULT_MESSAGE && (
            <button type="button" onClick={() => gridRef.current?.api.refreshInfiniteCache()}>Retry</button>
          )}
        </p>
      )}
      <section className="viewer__grid" aria-label="SQL query result">
        <AgGridReact<QueryRow>
          ref={gridRef}
          theme={theme}
          rowModelType="infinite"
          datasource={datasource}
          loading={loading}
          cacheBlockSize={50}
          maxBlocksInCache={3}
          columnDefs={columns}
          defaultColDef={{ resizable: true, sortable: true, filter: false }}
          enableFilterHandlers
        />
      </section>
    </>
  );
}
