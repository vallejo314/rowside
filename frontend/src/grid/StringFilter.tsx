/**
 * Custom AG Grid filter component for `VARCHAR` columns with case-insensitive
 * text matching and an on-demand distinct-value picker.
 */

import _ from "lodash";
import { useEffect, useId, useRef, useState } from "react";
import { Button, Checkbox, Select, TextInput } from "@mantine/core";
import { MAX_DISTINCT_VALUES, type StringFilterModel, type ValueOptionsResult } from "../api/types";

type StringFilterProps = {
  resultId: string;
  columnLabel: string;
  model: StringFilterModel | null;
  onModelChange: (model: StringFilterModel | null) => void;
  loadValues: (signal?: AbortSignal) => Promise<ValueOptionsResult>;
};
type ChoiceRequest = { controller: AbortController; timer: ReturnType<typeof setTimeout> };
const INVALID_CHOICES_MESSAGE = "Could not load value choices. Try again or use the text filter.";

/**
 * Render text filter controls and a lazy value picker, remounting when `resultId` or `columnLabel` changes.
 *
 * Fetches and caches distinct choices when `Choose Values` opens (retrying on
 * reopen after an error, and showing a loading status only after 200 ms).
 * Aborts in-flight lookups on unmount and shifts the AG Grid popup upward via
 * `ResizeObserver` if late choices overflow the viewport.
 */
function StringFilter(props: StringFilterProps) {
  return <StringFilterControls key={JSON.stringify([props.resultId, props.columnLabel])} {...props} />;
}

/** Render text conditions and an on-demand value picker for a string column. */
function StringFilterControls({ columnLabel, model, onModelChange, loadValues }: StringFilterProps) {
  const inputId = useId();
  const pickerId = useId();
  const [operatorDraft, setOperator] = useState<"contains" | "equals">(
    model?.kind === "text" ? model.operator : "contains",
  );
  const operator = model?.kind === "text" ? model.operator : operatorDraft;
  const [pickerOpen, setPickerOpen] = useState(false);
  const [valueResult, setValueResult] = useState<ValueOptionsResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [showLoading, setShowLoading] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const rootRef = useRef<HTMLDivElement | null>(null);
  const requestRef = useRef<ChoiceRequest | null>(null);
  const options = valueResult?.kind === "values" ? valueResult.values : null;
  const selected =
    model?.kind === "values" ? (options?.filter((value) => model.values.includes(value)) ?? model.values) : options;
  const title = `Filter ${columnLabel.charAt(0).toLocaleUpperCase()}${columnLabel.slice(1)}`;

  useEffect(() => {
    const root = rootRef.current;
    if (!root || typeof ResizeObserver === "undefined") return;
    // AG Grid wraps the filter after mount and stops observing size shortly after open; keep late choice expansion inside the viewport.
    const keepInViewport = () => {
      const popup = root.closest<HTMLElement>(".ag-popup-child");
      if (!popup) return;
      const rect = popup.getBoundingClientRect();
      const overflow = Math.ceil(rect.bottom - (window.innerHeight - 8));
      const shift = Math.min(overflow, Math.max(0, Math.floor(rect.top - 8)));
      if (shift <= 0) return;
      const top = Number.parseFloat(popup.style.top || getComputedStyle(popup).top);
      if (Number.isFinite(top)) popup.style.top = `${top - shift}px`;
    };
    const observer = new ResizeObserver(keepInViewport);
    observer.observe(root);
    return () => observer.disconnect();
  }, []);

  useEffect(
    () => () => {
      const request = requestRef.current;
      requestRef.current = null;
      if (request) {
        clearTimeout(request.timer);
        request.controller.abort();
      }
    },
    [],
  );

  function changeModel(next: StringFilterModel | null) {
    setOperator(operator);
    onModelChange(next);
  }

  /** Fetch value choices once and show a loading message only for slower requests. */
  async function _loadOptions() {
    if (requestRef.current) return;
    const controller = new AbortController();
    setLoading(true);
    setShowLoading(false);
    setMessage(null);
    const loadingTimer = setTimeout(() => {
      if (requestRef.current?.controller === controller) setShowLoading(true);
    }, 200);
    requestRef.current = { controller, timer: loadingTimer };
    try {
      const response = await loadValues(controller.signal);
      if (controller.signal.aborted) return;
      const result = _valueOptions(response);
      setValueResult(result);
      if (result.kind !== "values") {
        setMessage(
          result.kind === "too_many"
            ? "Too many distinct values to list. Use the text filter."
            : "Some values are too long to list. Use the text filter.",
        );
      }
    } catch (error) {
      if (!controller.signal.aborted)
        setMessage(
          error instanceof SyntaxError
            ? INVALID_CHOICES_MESSAGE
            : error instanceof Error
              ? error.message
              : INVALID_CHOICES_MESSAGE,
        );
    } finally {
      clearTimeout(loadingTimer);
      if (requestRef.current?.controller === controller) {
        requestRef.current = null;
        setLoading(false);
        setShowLoading(false);
      }
    }
  }

  return (
    <div ref={rootRef} className="string-filter">
      <label className="string-filter__title" htmlFor={inputId}>
        {title}
      </label>
      <div className="string-filter__text-controls">
        {/* Portal with AG Grid's custom-popup marker so options clear .string-filter overflow without closing the filter popup. */}
        <Select
          aria-label={`${columnLabel} text condition`}
          allowDeselect={false}
          comboboxProps={{ withinPortal: true, zIndex: 1000 }}
          classNames={{ dropdown: "ag-custom-component-popup string-filter__dropdown" }}
          data={[
            { value: "contains", label: "Contains" },
            { value: "equals", label: "Equals" },
          ]}
          value={operator}
          onKeyDown={(event) => {
            if (event.key === "Escape" && event.currentTarget.getAttribute("aria-expanded") === "true") {
              event.nativeEvent.stopPropagation();
            }
          }}
          onChange={(nextOperator) => {
            if (nextOperator !== "contains" && nextOperator !== "equals") return;
            setOperator(nextOperator);
            if (model?.kind === "text") {
              onModelChange({ ...model, operator: nextOperator });
            }
          }}
        />
        <TextInput
          id={inputId}
          type="text"
          value={model?.kind === "text" ? model.value : ""}
          onChange={(event) => {
            const value = event.target.value;
            changeModel(value.length > 0 ? { kind: "text", operator, value } : null);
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
              <Button type="button" variant="subtle" size="xs" onClick={() => changeModel(null)}>
                All
              </Button>
              <Button
                type="button"
                variant="subtle"
                size="xs"
                onClick={() => changeModel({ kind: "values", values: [] })}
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
                      changeModel(values.length === options.length ? null : { kind: "values", values });
                    }}
                  />
                  <Button
                    type="button"
                    variant="subtle"
                    size="xs"
                    aria-label={`Show only ${valueLabel} in ${columnLabel}`}
                    onClick={() => changeModel({ kind: "values", values: [value] })}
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

function _valueOptions(value: unknown): ValueOptionsResult {
  if (value === null || typeof value !== "object" || Array.isArray(value)) throw new Error(INVALID_CHOICES_MESSAGE);
  const payload = value as Record<string, unknown>;
  if (payload.kind === "too_many" || payload.kind === "too_long") return { kind: payload.kind };
  if (payload.kind !== "values" || !Array.isArray(payload.values) || payload.values.length > MAX_DISTINCT_VALUES)
    throw new Error(INVALID_CHOICES_MESSAGE);
  const choices: unknown[] = payload.values;
  const values: Array<string | null> = [];
  for (const item of choices) {
    if (item !== null && typeof item !== "string") throw new Error(INVALID_CHOICES_MESSAGE);
    if (!values.includes(item)) values.push(item);
  }
  return { kind: "values", values };
}

export { StringFilter };
