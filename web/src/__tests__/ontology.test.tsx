import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ApiClient } from "../api";
import { OntologyUpload } from "../components/OntologyUpload";

afterEach(cleanup);

it.each(["md", "yml", "YAML"])("rejects unsupported files and uploads %s with an admin token", async ext => {
  let stream!: ReadableStreamDefaultController<Uint8Array>;
  const events = new ReadableStream<Uint8Array>({ start(controller) { stream = controller; } });
  const send = (event: string, data: unknown) => stream.enqueue(
    new TextEncoder().encode(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`));
  const fetcher = vi.fn(async (path: RequestInfo | URL, init?: RequestInit) => {
    if (path === "/auth/dev-token") {
      expect(JSON.parse(String(init?.body)).roles).toEqual(["Admin"]);
      return Response.json({ access_token: "admin" });
    }
    expect(path).toBe("/admin/ontology/upload");
    expect(init?.headers).toMatchObject({ Authorization: "Bearer admin", "X-Admin-API-Key": "test" });
    expect(JSON.parse(String(init?.body))).toEqual({ filename: `sample.${ext}`, markdown: "# Test" });
    expect(init?.headers).toMatchObject({ Accept: "text/event-stream" });
    return new Response(events, { headers: { "Content-Type": "text/event-stream" } });
  });
  render(<OntologyUpload local api={new ApiClient("user", fetcher)} disabled={false} />);
  const dialog = document.querySelector("dialog")!;
  dialog.showModal = () => dialog.setAttribute("open", "");
  fireEvent.click(screen.getByText("Upload ontology"));
  const picker = screen.getByLabelText(/Ontology file/);
  fireEvent.change(picker, { target: { files: [new File(["text"], "bad.txt")] } });
  expect(screen.getByRole("alert").textContent).toContain(".md");
  expect(fetcher).not.toHaveBeenCalled();
  const file = new File(["# Test"], `sample.${ext}`);
  file.arrayBuffer = async () => new TextEncoder().encode("# Test").buffer;
  fireEvent.change(picker, { target: { files: [file] } });
  fireEvent.change(screen.getByLabelText("Admin API key"), { target: { value: "test" } });
  fireEvent.submit(dialog.querySelector("form")!);
  send("progress", { stage: "validation" });
  const validating = await screen.findByText("Validate ontology");
  await vi.waitFor(() => expect(validating.parentElement?.dataset.state).toBe("In progress"));
  send("progress", { stage: "document" });
  await vi.waitFor(() => expect(screen.getByText("Prepare ontology").parentElement?.dataset.state).toBe("In progress"));
  expect(validating.parentElement?.dataset.state).toBe("Done");
  send("complete", { id: 3, status: "updated", version: "2.0", documents: 120 });
  stream.close();
  expect(await screen.findByText(/120 indexed documents/)).toBeTruthy();
  expect(screen.getAllByText("Done")).toHaveLength(9);
  expect(fetcher).toHaveBeenCalledTimes(2);
});

it("shows SQL revisions and identifies the active one even with identical version labels", async () => {
  const api = new ApiClient();
  const row = { filename: "model.md", version: "1.0", uploaded_by: "admin", created_at: "2026-12-01", status: "indexed" };
  vi.spyOn(api, "ontologyVersions").mockResolvedValue([
    { ...row, id: 2, active: true }, { ...row, id: 1, active: false },
  ]);
  const download = vi.spyOn(api, "downloadOntology").mockResolvedValue(undefined);
  render(<OntologyUpload local api={api} disabled={false} />);
  document.querySelector("dialog")!.setAttribute("open", "");
  fireEvent.change(screen.getByLabelText("Admin API key"), { target: { value: "test" } });
  fireEvent.click(screen.getByText("View revision history"));
  expect(await screen.findByText("#2 · v1.0 · Active")).toBeTruthy();
  fireEvent.click(screen.getByText("Download revision #1"));
  expect(download).toHaveBeenCalledWith(1, "test", true);
});
