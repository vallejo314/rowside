import { jsonLanguage } from "@codemirror/lang-json";
import { classHighlighter, highlightCode } from "@lezer/highlight";

export type JsonToken = { text: string; className: string };

/** Tokenize one server-formatted JSON object without parsing numbers into JavaScript values. */
export function highlightJsonLines(record: string): JsonToken[][] {
  const lines: JsonToken[][] = [[]];
  highlightCode(
    record,
    jsonLanguage.parser.parse(record),
    classHighlighter,
    (text, className) => {
      if (text) lines[lines.length - 1].push({ text, className });
    },
    () => lines.push([]),
  );
  return lines;
}
