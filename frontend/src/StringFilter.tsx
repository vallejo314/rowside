import { useId, useState } from "react";
import type { StringFilterModel, ValueOptionsResult } from "./filterTypes";

type StringFilterProps = {
  columnLabel: string;
  model: StringFilterModel | null;
  onModelChange: (model: StringFilterModel | null) => void;
  loadValues: () => Promise<ValueOptionsResult>;
};

/** Render text conditions and an on-demand value picker for a string column. */
export function StringFilter({ columnLabel, model, onModelChange, loadValues }: StringFilterProps) {
  const inputId = useId();
  const [operator, setOperator] = useState<"contains" | "equals">(
    model?.kind === "text" ? model.operator : "contains",
  );
  const [options, setOptions] = useState<Array<string | null> | null>(null);
  const [loading, setLoading] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const selected = model?.kind === "values" ? model.values : options;

  /** Request complete value choices only when the user opens the picker. */
  async function _loadOptions() {
    setLoading(true);
    setMessage(null);
    try {
      const result = await loadValues();
      if (result.kind !== "values") {
        setOptions(null);
        setMessage(result.kind === "too_many"
          ? "Too many distinct values to list. Use the text filter."
          : "Some values are too long to list. Use the text filter.");
        return;
      }
      setOptions(result.values);
    } catch {
      setMessage("Could not load values. Try the text filter.");
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="string-filter">
      <label className="string-filter__title" htmlFor={inputId}>
        Filter {columnLabel}
      </label>
      <div className="string-filter__text-controls">
        <select
          aria-label={`${columnLabel} text condition`}
          value={operator}
          onChange={(event) => {
            const nextOperator = event.target.value as "contains" | "equals";
            setOperator(nextOperator);
            if (model?.kind === "text") {
              onModelChange({ ...model, operator: nextOperator });
            }
          }}
        >
          <option value="contains">Contains</option>
          <option value="equals">Equals</option>
        </select>
        <input
          id={inputId}
          type="text"
          value={model?.kind === "text" ? model.value : ""}
          onChange={(event) => {
            const value = event.target.value;
            setOptions(null);
            onModelChange(value.length > 0 ? { kind: "text", operator, value } : null);
          }}
        />
      </div>
      <button className="string-filter__load" type="button" onClick={() => void _loadOptions()} disabled={loading}>
        {loading ? "Loading values…" : "Choose values"}
      </button>
      {message && <p className="string-filter__message" role="status">{message}</p>}
      {options && (
        <div className="string-filter__values" role="group" aria-label={`${columnLabel} values`}>
          <p>Values in the full query result</p>
          {model?.kind === "text" && <p>Choosing a value replaces the text condition.</p>}
          <div className="string-filter__actions">
            <button type="button" onClick={() => onModelChange(null)}>All</button>
            <button type="button" onClick={() => onModelChange({ kind: "values", values: [] })}>None</button>
          </div>
          {options.map((value) => {
            const valueLabel = value ?? "(Blank)";
            return (
              <div className="string-filter__option" key={value === null ? "null" : `string:${value}`}>
                <label>
                  <input
                    type="checkbox"
                    checked={selected?.includes(value) ?? true}
                    onChange={() => {
                      const values = selected?.includes(value)
                        ? selected.filter((selectedValue) => selectedValue !== value)
                        : [...(selected ?? []), value];
                      onModelChange(values.length === options.length ? null : { kind: "values", values });
                    }}
                  />
                  {valueLabel}
                </label>
                <button
                  type="button"
                  aria-label={`Show only ${valueLabel} in ${columnLabel}`}
                  onClick={() => onModelChange({ kind: "values", values: [value] })}
                >
                  Only
                </button>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
