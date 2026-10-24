import _ from "lodash";
import { useId, useState } from "react";
import { Button, Checkbox, NativeSelect, TextInput } from "@mantine/core";
import { type StringFilterModel, type ValueOptionsResult } from "../api/contracts";

type StringFilterProps = {
  columnLabel: string;
  model: StringFilterModel | null;
  onModelChange: (model: StringFilterModel | null) => void;
  loadValues: () => Promise<ValueOptionsResult>;
};

/** Render text conditions and an on-demand value picker for a string column. */
function StringFilter({ columnLabel, model, onModelChange, loadValues }: StringFilterProps) {
  const inputId = useId();
  const pickerId = useId();
  const [operator, setOperator] = useState<"contains" | "equals">(model?.kind === "text" ? model.operator : "contains");
  const [pickerOpen, setPickerOpen] = useState(false);
  const [valueResult, setValueResult] = useState<ValueOptionsResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [showLoading, setShowLoading] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const options = valueResult?.kind === "values" ? valueResult.values : null;
  const selected = model?.kind === "values" ? model.values : options;
  const title = `Filter ${columnLabel.charAt(0).toLocaleUpperCase()}${columnLabel.slice(1)}`;

  /** Fetch value choices once and show a loading message only for slower requests. */
  async function _loadOptions() {
    setLoading(true);
    setShowLoading(false);
    setMessage(null);
    const loadingTimer = setTimeout(() => setShowLoading(true), 200);
    try {
      const result = await loadValues();
      setValueResult(result);
      if (result.kind !== "values") {
        setMessage(
          result.kind === "too_many"
            ? "Too many distinct values to list. Use the text filter."
            : "Some values are too long to list. Use the text filter.",
        );
      }
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Could not load values. Try the text filter.");
    } finally {
      clearTimeout(loadingTimer);
      setLoading(false);
      setShowLoading(false);
    }
  }

  return (
    <div className="string-filter">
      <label className="string-filter__title" htmlFor={inputId}>
        {title}
      </label>
      <div className="string-filter__text-controls">
        <NativeSelect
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
        </NativeSelect>
        <TextInput
          id={inputId}
          type="text"
          value={model?.kind === "text" ? model.value : ""}
          onChange={(event) => {
            const value = event.target.value;
            onModelChange(value.length > 0 ? { kind: "text", operator, value } : null);
          }}
        />
      </div>
      <Button
        className="string-filter__load"
        type="button"
        variant="light"
        size="xs"
        aria-expanded={pickerOpen}
        aria-controls={pickerId}
        onClick={() => {
          setPickerOpen(!pickerOpen);
          if (!pickerOpen && !loading && valueResult === null) void _loadOptions();
        }}
      >
        Choose Values
      </Button>
      <div id={pickerId} hidden={!pickerOpen}>
        {showLoading && loading && (
          <p className="string-filter__message" role="status">
            Loading values…
          </p>
        )}
        {message && (
          <p className="string-filter__message" role="status">
            {message}
          </p>
        )}
        {options && (
          <div className="string-filter__values" role="group" aria-label={`${columnLabel} values`}>
            <p>Values in the full query result</p>
            {model?.kind === "text" && <p>Choosing a value replaces the text condition.</p>}
            <div className="string-filter__actions">
              <Button type="button" variant="subtle" size="xs" onClick={() => onModelChange(null)}>
                All
              </Button>
              <Button
                type="button"
                variant="subtle"
                size="xs"
                onClick={() => onModelChange({ kind: "values", values: [] })}
              >
                None
              </Button>
            </div>
            {options.map((value) => {
              const valueLabel =
                value === null ? "Null (no value)" : value === "" ? "Empty string" : JSON.stringify(value);
              return (
                <div className="string-filter__option" key={value === null ? "null" : `string:${value}`}>
                  <Checkbox
                    label={valueLabel}
                    checked={selected?.includes(value) ?? true}
                    onChange={() => {
                      const values = selected?.includes(value)
                        ? _.without(selected, value)
                        : [...(selected ?? []), value];
                      onModelChange(values.length === options.length ? null : { kind: "values", values });
                    }}
                  />
                  <Button
                    type="button"
                    variant="subtle"
                    size="xs"
                    aria-label={`Show only ${valueLabel} in ${columnLabel}`}
                    onClick={() => onModelChange({ kind: "values", values: [value] })}
                  >
                    Only
                  </Button>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}

export { StringFilter };
