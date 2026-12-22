import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiClient } from "../api";
import App from "../App";

afterEach(cleanup);

const sse = (events: [string, unknown][]) =>
  new Response(events.map(([e, d]) => `event: ${e}\ndata: ${JSON.stringify(d)}\n\n`).join(""), {
    headers: { "content-type": "text/event-stream" },
  });
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

const longAnswer = {
  request_id: "r1",
  status: "answered",
  answer: "There are 120 products on file.",
  payload: {
    payload_version: "1.0",
    status: "answer",
    request_id: "r1",
    blocks: [
      { type: "text", markdown: "There are 120 products on file. Prices range from 4.82 to 445.61." },
      { type: "table", columns: [{ label: "Product" }, { label: "Price", semantic_type: "currency" }],
        rows: [[{ d: "0000012345" }, { d: "278.82" }]], row_count_shown: 1, total_rows: 120 },
      { type: "notice", level: "info", code: "MORE_ROWS", title: "More rows available",
        message: "This result has 120 rows and the chat shows the first 10. Would you like all 120 rows in Excel?" },
    ],
    confidence_score: 94, confidence_level: "high",
    confidence_breakdown: { ontology_mapping: 30, intent_understanding: 14, sql_validation: 20,
      business_rules: 15, result_validation: 15 },
    grounding_trace: { sql: "SELECT TOP (500) ...", objects: ["dbo.fact_agreement_item"], data_mode: "local_mirror", as_of: "2026-10-19" },
  },
  calls: [{ seq: 1, kind: "llm", name: "INTENT_ROUTER_PROMPT", duration_ms: 12, status: "ok" }],
};

function fakeApi() {
  const posts: { path: string; body: unknown; auth: string | null }[] = [];
  const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input);
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    const auth = new Headers(init?.headers).get("Authorization");
    if (method === "POST") posts.push({ path, body, auth });
    if (path === "/auth/dev-token") return json({ access_token: "tok", expires_in: 3600 });
    if (path === "/v1/me") return json({ user_id: "u", roles: [], environment: "local", features: {} });
    if (path.startsWith("/v1/sessions?")) return json({ items: [], page: 1, page_size: 30, has_more: false });
    if (path === "/v1/sessions" && method === "POST")
      return json({ session_id: "s1", title: null, created_at: "", last_activity_at: "", turns: 0, summary_label: "none", summary_text: null }, 201);
    if (path.endsWith("/context")) return json({ context_tokens: 400, budget_tokens: 16000, compact_at_tokens: 12000, compaction_count: 0 });
    if (path === "/v1/sessions/s1/messages" && body?.text === "yes")
      return sse([
        ["progress", { step: "full_results", label: "Preparing the Excel file" }],
        ["answer", { request_id: "r2", status: "answered", answer: "Here are all 120 rows as an Excel file.", payload: {
          payload_version: "1.0", status: "answer", request_id: "r2", blocks: [
            { type: "text", markdown: "Here are all 120 rows as an Excel file." },
            { type: "file", file_id: "r1", source: "result", request_id: "r1", format: "xlsx", file_name: "results-r1.xlsx",
              row_count: 120, download_url: "/v1/sessions/s1/results/r1/download?format=xlsx" }] } }],
        ["done", { request_id: "r2", status: "answered", context_tokens: 500 }],
      ]);
    if (path === "/v1/sessions/s1/messages")
      return sse([
        ["progress", { step: "ground_question", label: "Finding the documented data" }],
        ["answer", longAnswer],
        ["done", { request_id: "r1", status: "answered", context_tokens: 400 }],
      ]);
    if (path.includes("/download")) return new Response(new Blob(["PK"]), { headers: { "content-disposition": 'attachment; filename="r1.xlsx"' } });
    return json({ error: { code: "not_found", message: "Not found." } }, 404);
  });
  return { fetcher, posts };
}

describe("App", () => {
  it("asks, shows words then a short table, offers Excel, and a click on yes downloads every row", async () => {
    const { fetcher, posts } = fakeApi();
    URL.createObjectURL = vi.fn(() => "blob:x");
    URL.revokeObjectURL = vi.fn();
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    render(<App api={new ApiClient("u", fetcher as unknown as typeof fetch)} />);

    fireEvent.click(await screen.findByText("Agreement prices"));
    await screen.findByText(/Prices range from 4.82 to 445.61/);
    expect(screen.getByText("278.82").className).toBe("num");
    const offer = await screen.findByText("Yes, all 120 rows in Excel");
    const ask = posts.find((p) => p.path === "/v1/sessions/s1/messages")!;
    expect(ask.auth).toBe("Bearer tok");

    fireEvent.click(offer);
    await screen.findByText("Excel file");
    expect(posts.at(-1)).toMatchObject({ path: "/v1/sessions/s1/messages", body: { text: "yes" } });
    expect(screen.queryByText("Yes, all 120 rows in Excel")).toBeNull();

    fireEvent.click(screen.getByText("Download"));
    await waitFor(() => expect(click).toHaveBeenCalled());
    expect(fetcher.mock.calls.some(([u]) => String(u) === "/v1/sessions/s1/results/r1/download?format=xlsx")).toBe(true);
  });

  it("opens the data team's details with the SQL", async () => {
    const { fetcher } = fakeApi();
    render(<App api={new ApiClient("u", fetcher as unknown as typeof fetch)} />);
    fireEvent.click(await screen.findByText("Agreement prices"));
    await screen.findByText(/Prices range/);
    expect(screen.getByText("Confidence 94% · high")).toBeTruthy();
    fireEvent.click(screen.getByText("Details"));
    expect(screen.getByText("14 / 20")).toBeTruthy();
    expect(screen.getByText("SELECT TOP (500) ...")).toBeTruthy();
    expect(screen.getByText("Test data (local copy) · as of 2026-10-19")).toBeTruthy();
  });

  it("shows a plain problem line when the service is down", async () => {
    const fetcher = vi.fn(async () => {
      throw new TypeError("fetch failed");
    });
    render(<App api={new ApiClient("u", fetcher as unknown as typeof fetch)} />);
    expect(await screen.findByRole("alert")).toHaveProperty(
      "textContent",
      "Problem: The service is not reachable right now. Please try again in a moment.Dismiss",
    );
  });
});

it("unlocks the combined UI with an API key and reuses the JWT for uploads", async () => {
  const api = new ApiClient("ignored", async (path, init) => {
    const headers = new Headers(init?.headers);
    if (path === "/api/v1/admin/token") return JSON.parse(String(init?.body ?? "{}")).secret === "sample"
      ? json({ access_token: "signed", expires_in: 28800 })
      : json({ error: { code: "admin_key_required" } }, 401);
    expect(headers.get("Authorization")).toBe("Bearer signed");
    return path === "/v1/me"
      ? json({ user_id: "08846e81b3a87fd9cc39d4023a75dcff47a6588055793a5f065212e668c94fe6", roles: ["Admin"], environment: "local", features: { ontology_upload: true } })
      : json({ items: [] });
  });
  render(<App api={api} />);
  expect(await screen.findByRole("dialog", { name: "Start your session" })).toBeTruthy();
  fireEvent.change(screen.getByLabelText("User ID"), { target: { value: "local-dev" } });
  fireEvent.change(await screen.findByLabelText("API key"), { target: { value: "sample" } });
  fireEvent.click(screen.getByText("Continue"));
  expect(await screen.findByText("Upload ontology")).toBeTruthy();
  expect(screen.getByText("local-dev · Switch user")).toBeTruthy();
  expect(screen.queryByLabelText("Admin API key")).toBeNull();
});
