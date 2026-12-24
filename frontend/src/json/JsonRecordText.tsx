/** Syntax-highlighted JSON record and array bracket components for `JsonResultView`. */

import { useMemo } from "react";
import { JsonFeedRecord } from "./jsonResultFeed";
import { highlightJsonLines, type JsonToken } from "./jsonSyntax";

type JsonDisplayContext = { endOfResult: boolean; nextLine: number };

/** Render one SQL result object as highlighted JSON with continuous line numbers. */
function JsonRecordText({ record, last }: { record: JsonFeedRecord; last: boolean }) {
  const lines = useMemo(() => highlightJsonLines(record.text), [record.text]);
  return (
    <div className="viewer__json-record" data-json-row={record.row - 1}>
      {lines.map((tokens, index) => (
        <JsonLine
          key={index}
          number={record.firstLine + index}
          tokens={tokens}
          suffix={index === lines.length - 1 && !last ? "," : ""}
        />
      ))}
    </div>
  );
}

/** Place the opening bracket inside the scrolling document. */
function JsonDocumentHeader() {
  return <JsonLine number={1} tokens={[{ text: "[", className: "" }]} />;
}

/** Close the JSON array after the final server page arrives. */
function JsonDocumentFooter({ context }: { context: JsonDisplayContext }) {
  if (!context.endOfResult) return null;
  return <JsonLine number={context.nextLine} tokens={[{ text: "]", className: "" }]} />;
}

/** Keep the gutter and syntax-colored text aligned when a line wraps. */
function JsonLine({ number, tokens, suffix = "" }: { number: number; tokens: JsonToken[]; suffix?: string }) {
  return (
    <div className="viewer__json-line">
      <span className="viewer__json-line-number" aria-hidden="true">
        {number}
      </span>
      <code className="viewer__json-line-text">
        {tokens.map(({ text, className }, index) => (
          <span key={index} className={className}>
            {text}
          </span>
        ))}
        {suffix}
      </code>
    </div>
  );
}

export { type JsonDisplayContext, JsonRecordText, JsonDocumentHeader, JsonDocumentFooter };
