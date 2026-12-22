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

interface UploadResult {
  id: number;
  status: "updated" | "cleanup_pending";
  version: string;
  documents: number;
}

export interface OntologyRevision {
  id: number;
  filename: string;
  version: string | null;
  uploaded_by: string;
  created_at: string;
  status: string;
  active: boolean;
}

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
  private owner = "";
  get sessionOwner() { return this.owner; }
  private mode?: "single" | "dev" | "entra";
  private pendingToken?: Promise<string | null>;
  get singleUser() { return this.mode === "single"; }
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
    if (this.mode === "entra") return null;
    if (this.token && Date.now() < this.expiresAt) return this.token;
    this.pendingToken ??= this.acquireToken().finally(() => { this.pendingToken = undefined; });
    return this.pendingToken;
  }

  async unlock(key: string, userId: string) {
    const r = await this.fetcher("/api/v1/admin/token", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ user_id: userId, secret: key }),
    });
    if (!r.ok) return this.fail(r);
    this.mode = "single";
    await this.cacheToken(r);
    this.owner = userId;
  }

  private async acquireToken(): Promise<string | null> {
    if (!this.mode || this.singleUser) {
      const response = await this.fetcher("/api/v1/admin/token", {
        method: "POST",
        ...(this.owner ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify({ user_id: this.owner }) } : {}),
      });
      if (response.ok) {
        this.mode = "single";
        if (!this.owner) throw new ApiError(0, "user_id_required", "Enter your user ID.");
        return this.cacheToken(response);
      }
      if (response.status === 401) this.mode = "single";
      if (this.singleUser || ![404, 405].includes(response.status)) return this.fail(response);
    }
    const r = await this.fetcher("/auth/dev-token", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ user_id: this.user }),
    });
    if (!r.ok) {
      if (![404, 405].includes(r.status)) return this.fail(r);
      this.mode = "entra";
      return null;
    }
    this.mode = "dev";
    return this.cacheToken(r);
  }

  private async cacheToken(r: Response): Promise<string> {
    const body = (await r.json()) as { access_token: string; expires_in: number };
    this.token = body.access_token;
    this.expiresAt = Date.now() + body.expires_in * 1000 - Math.min(30000, body.expires_in * 100);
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
    if (r.status === 401) {
      this.token = null;
      if (this.singleUser) throw new ApiError(401, "admin_key_required", "Enter a valid API key to continue.");
    }
    throw new ApiError(r.status, code, message);
  }

  private async adminHeaders(key: string, local: boolean) {
    if (this.singleUser) return this.headers(true);
    const headers: Record<string, string> = { "Content-Type": "application/json", "X-Admin-API-Key": key };
    if (local) {
      const token = await this.fetcher("/auth/dev-token", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ user_id: this.user, roles: ["Admin"] }),
      });
      if (!token.ok) return this.fail(token);
      headers.Authorization = "Bearer " + (await token.json()).access_token;
    }
    return headers;
  }

  async ontologyVersions(key: string, local: boolean): Promise<OntologyRevision[]> {
    const response = await this.fetcher("/admin/ontology/versions", { headers: await this.adminHeaders(key, local) });
    if (!response.ok) return this.fail(response);
    return response.json();
  }

  async downloadOntology(id: number, key: string, local: boolean) {
    const response = await this.fetcher("/admin/ontology/versions/" + id, { headers: await this.adminHeaders(key, local) });
    if (!response.ok) return this.fail(response);
    await this.saveFile(response, "ontology-" + id + ".md");
  }

  async uploadOntology(file: File, key: string, local: boolean, onStage: (stage: string) => void): Promise<UploadResult> {
    let markdown: string;
    try {
      markdown = new TextDecoder("utf-8", { fatal: true }).decode(await file.arrayBuffer());
    } catch {
      throw new Error("Choose a readable UTF-8 file.");
    }
    const headers = await this.adminHeaders(key, local);
    headers.Accept = "text/event-stream";
    const response = await this.fetcher("/admin/ontology/upload", {
      method: "POST", headers, body: JSON.stringify({ filename: file.name, markdown }),
    });
    if (response.status === 503) {
      const body = await response.json();
      throw new Error(body.error?.code === "upload_disabled" ? "Ontology uploads are disabled on this server."
        : "Update unconfirmed. Check the MCP server and active ontology before retrying.");
    }
    if (!response.ok) return this.fail(response);
    if (!response.headers.get("content-type")?.includes("text/event-stream")) return response.json();
    const reader = response.body?.getReader();
    const interrupted = "Progress stream interrupted. Check revision history before retrying.";
    if (!reader) throw new Error(interrupted);
    const decoder = new TextDecoder();
    let result: UploadResult | undefined;
    let failure: string | undefined;
    const parser = createSseParser(({ event, data }) => {
      if (event === "progress" && typeof data.stage === "string") onStage(data.stage);
      if (event === "complete") result = data as unknown as UploadResult;
      if (event === "error") failure = String(data.message ?? interrupted);
    });
    try {
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        parser.feed(decoder.decode(value, { stream: true }));
      }
      parser.feed(decoder.decode());
      parser.end();
    } catch {
      throw new Error(interrupted);
    } finally {
      reader.releaseLock();
    }
    if (failure || !result) throw new Error(failure || interrupted);
    return result;
  }

  async request<T>(method: string, path: string, body?: unknown): Promise<T> {
    let r: Response;
    try {
      r = await this.fetcher(path, {
        method,
        headers: await this.headers(body !== undefined),
        body: body === undefined ? undefined : JSON.stringify(body),
      });
    } catch (e) {
      if (e instanceof ApiError) throw e;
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
    } catch (e) {
      if (e instanceof ApiError) throw e;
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
    } catch (e) {
      if (e instanceof ApiError) throw e;
      throw new ApiError(0, "unreachable", "The service is not reachable right now. Please try again in a moment.");
    }
    if (!r.ok) return this.fail(r);
    await this.saveFile(r, fallbackName);
  }

  private async saveFile(r: Response, fallbackName: string) {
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
