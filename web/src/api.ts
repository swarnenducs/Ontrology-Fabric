import { createSseParser } from "./sse";
import type {
  ContextOut,
  FileOut,
  MeOut,
  MessagesOut,
  SessionOut,
  SessionPage,
  StreamEvent,
} from "./types";

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
  ) {
    super(message);
  }
}

const FRIENDLY: Record<number, string> = {
  401: "Your sign-in has expired. Please reload the page.",
  403: "You do not have access to this.",
  404: "That conversation or file no longer exists.",
  409: "An answer is still being prepared in this conversation. Please wait a moment.",
  429: "Too many questions in a short time. Please wait a moment and try again.",
};

/**
 * Talks to the REST API over HTTP only (same origin: the Vite dev server forwards /v1 and /auth).
 * Local API: a dev token from POST /auth/dev-token. Azure: the App Service sign-in (Easy Auth) adds the
 * identity, so no token is sent from the browser.
 */
export class ApiClient {
  private token: string | null = null;
  private expiresAt = 0;

  constructor(
    private user: string = (import.meta.env.VITE_DEV_USER as string | undefined) ?? "local-dev",
    private fetcher: typeof fetch = (...args) => fetch(...args),
  ) {}

  private async headers(json = false): Promise<Record<string, string>> {
    const h: Record<string, string> = {};
    if (json) h["Content-Type"] = "application/json";
    const token = await this.ensureToken();
    if (token) h["Authorization"] = `Bearer ${token}`;
    return h;
  }

  private async ensureToken(): Promise<string | null> {
    if (this.token && Date.now() < this.expiresAt - 60_000) return this.token;
    const r = await this.fetcher("/auth/dev-token", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ user_id: this.user }),
    });
    if (!r.ok) return null; // not a local API: Easy Auth signs the requests
    const body = (await r.json()) as { access_token: string; expires_in: number };
    this.token = body.access_token;
    this.expiresAt = Date.now() + body.expires_in * 1000;
    return this.token;
  }

  private async fail(r: Response): Promise<never> {
    let code = "http_" + r.status;
    let message = FRIENDLY[r.status] ?? "Something went wrong. Please try again.";
    try {
      const body = (await r.json()) as { error?: { code?: string; message?: string }; detail?: unknown };
      if (body.error?.code) code = body.error.code;
      if (body.error?.message && r.status < 500) message = body.error.message;
    } catch {
      /* not JSON */
    }
    if (r.status === 401) this.token = null;
    throw new ApiError(r.status, code, message);
  }

  async request<T>(method: string, path: string, body?: unknown): Promise<T> {
    let r: Response;
    try {
      r = await this.fetcher(path, {
        method,
        headers: await this.headers(body !== undefined),
        body: body === undefined ? undefined : JSON.stringify(body),
      });
    } catch {
      throw new ApiError(0, "unreachable", "The service is not reachable right now. Please try again in a moment.");
    }
    if (!r.ok) return this.fail(r);
    if (r.status === 204) return undefined as T;
    return (await r.json()) as T;
  }

  me = () => this.request<MeOut>("GET", "/v1/me");
  sessions = (q = "", page = 1) =>
    this.request<SessionPage>("GET", `/v1/sessions?page_size=30&page=${page}${q ? `&q=${encodeURIComponent(q)}` : ""}`);
  createSession = () => this.request<SessionOut>("POST", "/v1/sessions", {});
  messages = (sid: string) => this.request<MessagesOut>("GET", `/v1/sessions/${sid}/messages`);
  context = (sid: string) => this.request<ContextOut>("GET", `/v1/sessions/${sid}/context`);
  feedback = (sid: string, requestId: string, rating: 1 | -1) =>
    this.request("POST", `/v1/sessions/${sid}/feedback`, { request_id: requestId, rating });
  exportReport = (sid: string, format: "pdf" | "pptx") =>
    this.request<{ message: string; files: FileOut[] }>("POST", `/v1/sessions/${sid}/exports`, { format });
  endSession = (sid: string) =>
    this.request<{ status: string; summary_text: string | null }>("POST", `/v1/sessions/${sid}/end`);

  /** POST .../messages or .../resume and call `onEvent` for each streamed event. */
  async stream(path: string, body: unknown, onEvent: (e: StreamEvent) => void, signal?: AbortSignal) {
    let r: Response;
    try {
      r = await this.fetcher(path, {
        method: "POST",
        headers: { ...(await this.headers(true)), Accept: "text/event-stream" },
        body: JSON.stringify(body),
        signal,
      });
    } catch {
      throw new ApiError(0, "unreachable", "The service is not reachable right now. Please try again in a moment.");
    }
    if (!r.ok || !r.body) return this.fail(r);
    const parser = createSseParser(onEvent);
    const reader = r.body.getReader();
    const decoder = new TextDecoder();
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      parser.feed(decoder.decode(value, { stream: true }));
    }
    parser.feed(decoder.decode());
    parser.end();
  }

  ask = (sid: string, text: string, onEvent: (e: StreamEvent) => void, signal?: AbortSignal) =>
    this.stream(`/v1/sessions/${sid}/messages`, { text }, onEvent, signal);
  resume = (sid: string, answer: string, onEvent: (e: StreamEvent) => void, signal?: AbortSignal) =>
    this.stream(`/v1/sessions/${sid}/resume`, { answer }, onEvent, signal);
  /** Stop the running answer; resolves once the session accepts a new message. */
  stop = (sid: string) => this.request<{ stopped: boolean }>("POST", `/v1/sessions/${sid}/stop`);

  /** Fetch an API file (with the token) and hand it to the browser as a download. */
  async download(url: string, fallbackName: string) {
    let r: Response;
    try {
      r = await this.fetcher(url, { headers: await this.headers() });
    } catch {
      throw new ApiError(0, "unreachable", "The service is not reachable right now. Please try again in a moment.");
    }
    if (!r.ok) return this.fail(r);
    const blob = await r.blob();
    const match = /filename="?([^";]+)"?/i.exec(r.headers.get("content-disposition") ?? "");
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = match?.[1] ?? fallbackName;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 10_000);
  }
}
