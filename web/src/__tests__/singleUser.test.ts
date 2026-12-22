import { expect, it, vi } from "vitest";
import { ApiClient } from "../api";

it("exchanges a key once and sends only the JWT for chat and admin calls", async () => {
  const fetcher = vi.fn(async (path: RequestInfo | URL, init?: RequestInit) => {
    const headers = new Headers(init?.headers);
    if (path === "/api/v1/admin/token") {
      if (!init?.body) return Response.json({}, {status: 401});
      expect(JSON.parse(String(init.body))).toEqual({ user_id: "EMP001", secret: "test-key" });
      expect(headers.has("X-Admin-Api-Key")).toBe(false);
      return Response.json({ access_token: "admin", expires_in: 28800 });
    }
    expect(headers.get("Authorization")).toBe("Bearer admin");
    expect(headers.has("X-Admin-Api-Key")).toBe(false);
    return Response.json({});
  });
  const api = new ApiClient("ignored", fetcher);
  await expect(api.me()).rejects.toMatchObject({ code: "admin_key_required" });
  await api.unlock("test-key", "EMP001");
  await api.me();
  await api.ontologyVersions("", false);
  expect(fetcher).toHaveBeenCalledTimes(4);
});
