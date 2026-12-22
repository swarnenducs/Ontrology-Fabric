import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiClient } from "../api";
import App from "../App";

afterEach(cleanup);

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
const frame = (e: string, d: unknown) => new TextEncoder().encode(`event: ${e}\ndata: ${JSON.stringify(d)}\n\n`);

/** A streamed answer that shows one step and then hangs until the request is aborted. */
function hanging(signal?: AbortSignal | null) {
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      controller.enqueue(frame("progress", { step: "ground_question", label: "Finding the documented data" }));
      signal?.addEventListener("abort", () => controller.error(new DOMException("Aborted", "AbortError")));
    },
  });
  return new Response(body, { headers: { "content-type": "text/event-stream" } });
}

function answered(text: string) {
  const events = [
    ["answer", { request_id: "r9", status: "answered", answer: `Answer to: ${text}`,
      payload: { payload_version: "1.0", status: "answer", request_id: "r9", blocks: [{ type: "text", markdown: `Answer to: ${text}` }] } }],
    ["done", { request_id: "r9", status: "answered", context_tokens: 10 }],
  ];
  return new Response(events.map(([e, d]) => `event: ${e}\ndata: ${JSON.stringify(d)}\n\n`).join(""),
    { headers: { "content-type": "text/event-stream" } });
}

function fakeApi({ hang = true, stopDelay }: { hang?: boolean; stopDelay?: Promise<void> } = {}) {
  const posts: string[] = [];
  let first = true;
  const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input);
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    if (method === "POST") posts.push(path);
    if (path === "/auth/dev-token") return json({ access_token: "tok", expires_in: 3600 });
    if (path === "/v1/me") return json({ user_id: "u", roles: [], environment: "local", features: {} });
    if (path.startsWith("/v1/sessions?")) return json({ items: [], page: 1, page_size: 30, has_more: false });
    if (path === "/v1/sessions" && method === "POST")
      return json({ session_id: "s1", title: null, created_at: "", last_activity_at: "", turns: 0, summary_label: "none", summary_text: null }, 201);
    if (path.endsWith("/context")) return json({ context_tokens: 10, budget_tokens: 16000, compact_at_tokens: 12000, compaction_count: 0 });
    if (path === "/v1/sessions/s1/stop") {
      await stopDelay;
      posts.push("stop-finished");
      return json({ stopped: true });
    }
    if (path === "/v1/sessions/s1/messages") {
      const hangNow = hang && first;
      first = false;
      return hangNow ? hanging(init?.signal) : answered(body.text);
    }
    return json({ error: { code: "not_found", message: "Not found." } }, 404);
  });
  return { fetcher, posts };
}

const box = () => screen.getByLabelText("Message") as HTMLTextAreaElement;
const ask = (text: string) => {
  fireEvent.change(box(), { target: { value: text } });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
};

describe("Stop and edit", () => {
  it("Stop ends the answer, tells the server, and puts the question back in the box to edit", async () => {
    const { fetcher, posts } = fakeApi();
    render(<App api={new ApiClient("u", fetcher as unknown as typeof fetch)} />);
    ask("top 5 agreements by business impact");
    await screen.findByText("Finding the documented data");
    expect(screen.getByText("Thinking")).toBeTruthy();
    expect(screen.getByRole("img", { name: "AI agent" }).textContent).toBe("AI");
    expect(screen.queryByRole("button", { name: "Send" })).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Stop the answer" }));

    await waitFor(() => expect(posts).toContain("/v1/sessions/s1/stop"));
    expect(box().value).toBe("top 5 agreements by business impact");
    expect(screen.getByRole("status").textContent).toContain("Stopped. Edit your question and send it again.");
    expect(screen.queryByText("Thinking")).toBeNull();
    expect(screen.queryByText("Finding the documented data")).toBeNull(); // the half answer is gone
    await screen.findByRole("button", { name: "Send" });
    expect(screen.queryByRole("alert")).toBeNull(); // a stop is not an error
  });

  it("a question sent right after Stop waits until the server has stopped the old one", async () => {
    let finishStop: () => void = () => undefined;
    const stopDelay = new Promise<void>((resolve) => (finishStop = resolve));
    const { fetcher, posts } = fakeApi({ stopDelay });
    render(<App api={new ApiClient("u", fetcher as unknown as typeof fetch)} />);
    ask("first try");
    await screen.findByText("Finding the documented data");
    fireEvent.click(screen.getByRole("button", { name: "Stop the answer" }));
    await screen.findByRole("button", { name: "Send" });

    ask("second try");
    await new Promise((r) => setTimeout(r, 20));
    expect(posts.filter((p) => p.endsWith("/messages"))).toHaveLength(1); // held back
    finishStop();
    await screen.findByText("Answer to: second try");
    const order = posts.filter((p) => p === "stop-finished" || p.endsWith("/messages"));
    expect(order).toEqual(["/v1/sessions/s1/messages", "stop-finished", "/v1/sessions/s1/messages"]);
  });

  it("Edit on a sent question loads it into the box", async () => {
    const { fetcher } = fakeApi({ hang: false });
    render(<App api={new ApiClient("u", fetcher as unknown as typeof fetch)} />);
    ask("price of product 12345");
    await screen.findByText("Answer to: price of product 12345");
    expect(box().value).toBe("");
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    expect(box().value).toBe("price of product 12345");
  });
});
