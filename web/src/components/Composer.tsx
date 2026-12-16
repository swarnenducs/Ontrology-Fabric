import { useEffect, useRef, type KeyboardEvent } from "react";

interface Props {
  /** An answer is running: the button becomes Stop and chips are off. */
  running: boolean;
  /** Something else is busy (an export or ending the session): nothing can be sent. */
  disabled: boolean;
  value: string;
  onChange: (text: string) => void;
  chips: { label: string; text: string }[];
  onSend: (text: string) => void;
  onStop: () => void;
  /** Bumped by the app to move the cursor into the box (after Stop or Edit). */
  focusKey?: number;
}

export function Composer({ running, disabled, value, onChange, chips, onSend, onStop, focusKey }: Props) {
  const box = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    if (focusKey) {
      box.current?.focus();
    }
  }, [focusKey]);
  const blocked = running || disabled;
  const send = (text = value) => {
    const v = text.trim();
    if (!v || blocked) return;
    onSend(v);
  };
  const onKey = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      send();
    }
  };
  return (
    <div className="composer-wrap">
      {chips.length > 0 && (
        <div className="chips">
          {chips.map((c) => (
            <button key={c.label} className="chip" disabled={blocked} onClick={() => send(c.text)}>{c.label}</button>
          ))}
        </div>
      )}
      <div className="composer">
        <textarea
          ref={box}
          rows={1}
          value={value}
          placeholder={'Ask a pricing question, or: "explain that", "key points", "draft an email to my manager"'}
          onChange={(e) => onChange(e.target.value)}
          onKeyDown={onKey}
          aria-label="Message"
        />
        {running ? (
          <button className="btn stop" onClick={onStop} aria-label="Stop the answer">Stop</button>
        ) : (
          <button className="btn primary" disabled={disabled || !value.trim()} onClick={() => send()}>Send</button>
        )}
      </div>
      <div className="muted small center">Answers come only from the documented pricing data. Check important numbers before you act on them.</div>
    </div>
  );
}
