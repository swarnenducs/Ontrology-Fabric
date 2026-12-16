import { describe, expect, it } from "vitest";
import { createSseParser } from "../sse";
import type { StreamEvent } from "../types";

const collect = (chunks: string[]) => {
  const out: StreamEvent[] = [];
  const p = createSseParser((e) => out.push(e));
  chunks.forEach((c) => p.feed(c));
  p.end();
  return out;
};

describe("createSseParser", () => {
  it("parses events split across chunks", () => {
    const out = collect(['event: progress\ndata: {"step":"a",', '"label":"Reading"}\n', "\nevent: done\ndata: {}\n\n"]);
    expect(out).toEqual([
      { event: "progress", data: { step: "a", label: "Reading" } },
      { event: "done", data: {} },
    ]);
  });

  it("handles CRLF, comments and multi-line data", () => {
    const out = collect([": keep-alive\r\nevent: answer\r\ndata: {\"a\":\r\ndata: 1}\r\n\r\n"]);
    expect(out).toEqual([{ event: "answer", data: { a: 1 } }]);
  });

  it("reports non-JSON data as raw and flushes the last event at the end", () => {
    expect(collect(["data: hello"])).toEqual([{ event: "message", data: { raw: "hello" } }]);
  });
});
