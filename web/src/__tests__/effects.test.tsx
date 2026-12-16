import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ApiClient } from "../api";
import App from "../App";

afterEach(() => {
  cleanup();
  delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView;
});

it("survives browsers where scrollIntoView returns a Promise", async () => {
  // Edge / Chrome return a Promise from scroll methods (jsdom has none). An effect that returned it crashed
  // the whole page with "destroy is not a function" once the chat had messages.
  const scroll = vi.fn(() => Promise.resolve());
  Object.defineProperty(Element.prototype, "scrollIntoView", { value: scroll, configurable: true, writable: true });
  const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input);
    if (path === "/v1/sessions" && init?.method === "POST")
      return new Response(JSON.stringify({ session_id: "s1", title: null, created_at: "", last_activity_at: "", turns: 0,
                                           summary_label: "none", summary_text: null }), { status: 201 });
    if (path === "/v1/sessions/s1/messages")
      return new Response('event: answer\ndata: {"request_id":"r1","status":"answered","answer":"Prices are steady."}\n\n' +
                          'event: done\ndata: {"request_id":"r1","status":"answered"}\n\n');
    if (path.startsWith("/v1/sessions?")) return new Response(JSON.stringify({ items: [], page: 1, page_size: 30, has_more: false }));
    return new Response("{}", { status: 404 });
  });
  const { unmount } = render(<App api={new ApiClient("u", fetcher as unknown as typeof fetch)} />);
  fireEvent.click(await screen.findByText("Agreement prices"));
  expect(await screen.findByText("Prices are steady.")).toBeTruthy();
  expect(scroll).toHaveBeenCalled();
  expect(() => unmount()).not.toThrow();
});
