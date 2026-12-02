import ts from "typescript";
import { expect, it } from "vitest";
import { findTypeDeclarationOrderViolations } from "./check-type-declaration-order";

it("accepts a directive followed by imports, types, then constants", () => {
  const source = ts.createSourceFile(
    "Component.tsx",
    `"use client";
import type { ReactNode } from "react";
type Props = { children: ReactNode };
interface Options { enabled: boolean }
const mode = "grid";
function read() { type Local = string; return mode; }`,
    ts.ScriptTarget.Latest,
  );
  expect(findTypeDeclarationOrderViolations(source)).toEqual([]);
});

it("reports type names before imports or after runtime code", () => {
  const source = ts.createSourceFile(
    "invalid.ts",
    `type Early = string;
import { test } from "vitest";
const mode = "grid";
interface Late { enabled: boolean }`,
    ts.ScriptTarget.Latest,
  );
  expect(findTypeDeclarationOrderViolations(source)).toEqual([
    { line: 1, column: 6, name: "Early" },
    { line: 4, column: 11, name: "Late" },
  ]);
});
