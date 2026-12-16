import { useState } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { cellText, isNumeric, mailtoHref } from "../format";
import type { Block, Cell, Column } from "../types";

export interface BlockActions {
  /** Download an API file (result CSV / Excel, report) with the user's token. */
  download: (url: string, name: string) => void;
  /** Answer a clarification option. */
  choose?: (option: string) => void;
}

type Of<T extends string> = Extract<Block, { type: T }>;

export function Blocks({ blocks, actions }: { blocks: Block[]; actions: BlockActions }) {
  return (
    <div className="blocks">
      {blocks.map((b, i) => (
        <BlockView key={i} block={b} actions={actions} />
      ))}
    </div>
  );
}

function BlockView({ block, actions }: { block: Block; actions: BlockActions }) {
  switch (block.type) {
    case "text":
      return <MarkdownText text={(block as Of<"text">).markdown} />;
    case "scalar":
      return <Scalar block={block as Of<"scalar">} />;
    case "record":
      return <Record block={block as Of<"record">} />;
    case "list":
      return <ListBlock block={block as Of<"list">} />;
    case "table":
      return <Table block={block as Of<"table">} actions={actions} />;
    case "notice":
      return <Notice block={block as Of<"notice">} />;
    case "clarification":
      return <Clarification block={block as Of<"clarification">} actions={actions} />;
    case "file":
      return <FileBlock block={block as Of<"file">} actions={actions} />;
    case "email":
      return <Email block={block as Of<"email">} />;
    case "chart":
      return <p className="muted">Chart: {(block as Of<"chart">).title ?? "chart"} (see the table)</p>;
    default:
      return (
        <details className="unknown">
          <summary>Unrecognised response type</summary>
          <pre>{JSON.stringify(block, null, 2)}</pre>
        </details>
      );
  }
}

export function MarkdownText({ text }: { text: string }) {
  // Raw HTML in the model's text is never rendered (react-markdown escapes it by default).
  return (
    <div className="md">
      <Markdown remarkPlugins={[remarkGfm]}>{text}</Markdown>
    </div>
  );
}

function Scalar({ block }: { block: Of<"scalar"> }) {
  return (
    <div className="scalar">
      <div className="scalar-label">{block.label ?? "Value"}</div>
      <div className="scalar-value">{cellText(block.value)}</div>
      {block.as_of && <div className="muted small">as of {block.as_of}</div>}
    </div>
  );
}

function Record({ block }: { block: Of<"record"> }) {
  return (
    <div className="record">
      {block.title && <div className="block-title">{block.title}</div>}
      <dl>
        {(block.fields ?? []).map((f, i) => (
          <div key={f.key ?? i}>
            <dt>{f.label ?? f.key}</dt>
            <dd>{cellText(f.value)}</dd>
          </div>
        ))}
      </dl>
    </div>
  );
}

function ListBlock({ block }: { block: Of<"list"> }) {
  const items = block.items ?? [];
  const more = (block.total_items ?? items.length) - items.length;
  return (
    <div>
      {block.label && <div className="block-title">{block.label}</div>}
      <ul className="value-list">
        {items.map((c, i) => (
          <li key={i}>{cellText(c)}</li>
        ))}
      </ul>
      {more > 0 && <div className="table-foot">and {more.toLocaleString("en-US")} more</div>}
    </div>
  );
}

function Table({ block, actions }: { block: Of<"table">; actions: BlockActions }) {
  const cols: Column[] = block.columns ?? [];
  const rows: Cell[][] = block.rows ?? [];
  const total = block.total_rows ?? rows.length;
  const shown = block.row_count_shown ?? rows.length;
  const urls = block.download_urls ?? {};
  return (
    <div className="table-block">
      {block.title && <div className="block-title">{block.title}</div>}
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              {cols.map((c, i) => (
                <th key={i} className={isNumeric(c.semantic_type) ? "num" : undefined}>
                  {c.label ?? c.key}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((r, i) => (
              <tr key={i}>
                {cols.map((c, j) => (
                  <td key={j} className={isNumeric(c.semantic_type) ? "num" : undefined}
                      title={c.code_meaning?.[String(r[j]?.v ?? "")]}>
                    {cellText(r[j])}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="table-foot">
        <span>{total > shown ? `Showing ${shown.toLocaleString("en-US")} of ${total.toLocaleString("en-US")} rows` : `${total.toLocaleString("en-US")} rows`}</span>
        {urls.csv && (
          <button className="link" onClick={() => actions.download(urls.csv!, "results.csv")}>CSV</button>
        )}
        {urls.xlsx && (
          <button className="link" onClick={() => actions.download(urls.xlsx!, "results.xlsx")}>Excel</button>
        )}
      </div>
    </div>
  );
}

function Notice({ block }: { block: Of<"notice"> }) {
  const level = ["info", "warning", "error"].includes(block.level ?? "") ? block.level : "info";
  return (
    <div className={`notice notice-${level}`}>
      {block.title && <span className="notice-title">{block.title}</span>}
      <span>{block.message}</span>
    </div>
  );
}

function Clarification({ block, actions }: { block: Of<"clarification">; actions: BlockActions }) {
  return (
    <div className="clarification">
      {block.question && <MarkdownText text={block.question} />}
      <div className="chips">
        {(block.options ?? []).map((o) => (
          <button key={o} className="chip" disabled={!actions.choose} onClick={() => actions.choose?.(o)}>
            {o}
          </button>
        ))}
      </div>
    </div>
  );
}

function FileBlock({ block, actions }: { block: Of<"file">; actions: BlockActions }) {
  const name = block.file_name ?? `${block.file_id}.${block.format ?? "bin"}`;
  const url = block.download_url ?? `/v1/exports/${block.file_id}`;
  const kind = block.format === "xlsx" ? "Excel file" : block.format === "pdf" ? "PDF report" : block.format === "pptx" ? "PowerPoint deck" : "File";
  return (
    <div className="file-card">
      <div>
        <div className="file-kind">{kind}</div>
        <div className="file-name">
          {name}
          {typeof block.row_count === "number" && <span className="muted"> · {block.row_count.toLocaleString("en-US")} rows</span>}
        </div>
      </div>
      <button className="btn primary" onClick={() => actions.download(url, name)}>Download</button>
    </div>
  );
}

function Email({ block }: { block: Of<"email"> }) {
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    await navigator.clipboard?.writeText(`Subject: ${block.subject}\n\n${block.body_text}`);
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  };
  return (
    <div className="email-card">
      <div className="email-head">
        <div><span className="muted">Subject</span> <b>{block.subject}</b></div>
        {block.to && <div><span className="muted">To</span> {block.to}</div>}
      </div>
      <div className="email-body">{block.body_text}</div>
      <div className="email-actions">
        <button className="btn" onClick={copy}>{copied ? "Copied" : "Copy email"}</button>
        <a className="btn" href={mailtoHref(block.subject, block.body_text, block.to)}>Open in mail app</a>
      </div>
    </div>
  );
}
