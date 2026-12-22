import { useState } from "react";
import { plainText } from "../format";
import type { ChatItem } from "../types";
import { Blocks, MarkdownText, type BlockActions } from "./Blocks";

interface Props {
  item: ChatItem;
  actions: BlockActions;
  onRate?: (rating: 1 | -1) => void;
  onDetails?: () => void;
  /** User messages: load the question into the box to change and send again. */
  onEdit?: () => void;
}

export function Message({ item, actions, onRate, onDetails, onEdit }: Props) {
  const [copied, setCopied] = useState(false);
  if (item.role === "user") {
    return (
      <div className="row user">
        <div className="user-col">
          <div className="bubble user-bubble">{item.text}</div>
          {onEdit && (
            <button className="link edit" onClick={onEdit} title="Put this question in the box to change it">Edit</button>
          )}
        </div>
      </div>
    );
  }
  const copy = async () => {
    await navigator.clipboard?.writeText(plainText(item));
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  };
  const blocks = item.payload?.blocks;
  return (
    <div className="row assistant">
      <div className="avatar" role="img" aria-label="AI agent">
        <img src="/agent.svg" alt="" /><span>AI</span>
      </div>
      <div className="assistant-body">
        {item.running && (
          <div className="progress" role="status">
            <strong>Thinking<span className="thinking-dots" aria-hidden="true"><i /><i /><i /></span></strong>
            {item.progress?.at(-1) && <span>{item.progress.at(-1)}</span>}
            {item.progress && item.progress.length > 1 && (
              <span className="muted small">step {item.progress.length}</span>
            )}
          </div>
        )}
        {!item.running && item.progress && item.progress.length > 0 && (
          <details className="steps">
            <summary>{item.progress.length} steps</summary>
            <ol>{item.progress.map((p, i) => <li key={i}>{p}</li>)}</ol>
          </details>
        )}
        {blocks?.length ? <Blocks blocks={blocks} actions={actions} /> : item.text ? <MarkdownText text={item.text} /> : null}
        {!item.running && (
          <div className="msg-actions">
            <button className="link" onClick={copy}>{copied ? "Copied" : "Copy"}</button>
            {onRate && item.requestId && (
              <>
                <button className={"link" + (item.rating === 1 ? " on" : "")} onClick={() => onRate(1)}>Helpful</button>
                <button className={"link" + (item.rating === -1 ? " on" : "")} onClick={() => onRate(-1)}>Not helpful</button>
              </>
            )}
            {typeof item.payload?.confidence_score === "number" && (
              <span className={`confidence ${item.payload.confidence_level}`}
                title="Validation points. Open Details to see what was checked.">
                Confidence {item.payload.confidence_score}% · {item.payload.confidence_level}
              </span>
            )}
            {onDetails && item.payload?.grounding_trace && (
              <button className="link" onClick={onDetails}>Details</button>
            )}
            {item.requestId && <span className="req-tag" title={item.requestId}>req {item.requestId.slice(0, 8)}</span>}
          </div>
        )}
      </div>
    </div>
  );
}
