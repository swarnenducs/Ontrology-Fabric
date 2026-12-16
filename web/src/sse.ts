import type { StreamEvent } from "./types";

/**
 * Incremental parser for the API's server-sent events. Feed it text chunks as they arrive; it calls
 * `onEvent` for every complete event (a blank line ends one). Handles CRLF, multi-line `data:` and
 * comment lines; an event whose data is not JSON is reported with `{ raw }`.
 */
export function createSseParser(onEvent: (e: StreamEvent) => void) {
  let buffer = "";
  let name = "message";
  let data: string[] = [];

  const dispatch = () => {
    if (data.length) {
      const text = data.join("\n");
      let parsed: Record<string, unknown>;
      try {
        parsed = JSON.parse(text) as Record<string, unknown>;
      } catch {
        parsed = { raw: text };
      }
      onEvent({ event: name, data: parsed });
    }
    name = "message";
    data = [];
  };

  const line = (raw: string) => {
    if (raw === "") return dispatch();
    if (raw.startsWith(":")) return;
    const colon = raw.indexOf(":");
    const field = colon === -1 ? raw : raw.slice(0, colon);
    let value = colon === -1 ? "" : raw.slice(colon + 1);
    if (value.startsWith(" ")) value = value.slice(1);
    if (field === "event") name = value || "message";
    else if (field === "data") data.push(value);
  };

  return {
    feed(chunk: string) {
      buffer += chunk;
      let at: number;
      while ((at = buffer.search(/\r\n|\n|\r/)) !== -1) {
        const sep = buffer.startsWith("\r\n", at) ? 2 : 1;
        line(buffer.slice(0, at));
        buffer = buffer.slice(at + sep);
      }
    },
    end() {
      if (buffer) line(buffer);
      buffer = "";
      dispatch();
    },
  };
}
