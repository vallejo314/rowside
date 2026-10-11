export type StringFilterModel =
  | { kind: "text"; operator: "contains" | "equals"; value: string }
  | { kind: "values"; values: Array<string | null> };

export type ValueOptionsResult =
  | { kind: "values"; values: Array<string | null> }
  | { kind: "too_many" }
  | { kind: "too_long" };
