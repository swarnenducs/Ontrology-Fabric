import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Blocks } from "../components/Blocks";
import type { Block } from "../types";

afterEach(cleanup);

const table: Block = {
  type: "table",
  columns: [
    { label: "Product", semantic_type: "identifier" },
    { label: "Price per each", semantic_type: "currency" },
  ],
  rows: [[{ v: "0000012345", d: "0000012345" }, { v: "278.82", d: "278.82" }]],
  row_count_shown: 1,
  total_rows: 250,
  download_urls: { csv: "/v1/sessions/s/results/r/download?format=csv", xlsx: "/v1/sessions/s/results/r/download?format=xlsx" },
};

describe("Blocks", () => {
  it("puts the business text first, then the table with numbers right-aligned", () => {
    const { container } = render(
      <Blocks blocks={[{ type: "text", markdown: "**Prices** are steady." }, table]} actions={{ download: vi.fn() }} />,
    );
    const kids = container.querySelector(".blocks")!.children;
    expect(kids[0].textContent).toBe("Prices are steady.");
    expect(kids[1].classList.contains("table-block")).toBe(true);
    expect(screen.getByText("0000012345").className).toBe("");
    expect(screen.getByText("278.82").className).toBe("num");
    expect(screen.getByText("Showing 1 of 250 rows")).toBeTruthy();
  });

  it("downloads the Excel file through the API", () => {
    const download = vi.fn();
    render(<Blocks blocks={[table]} actions={{ download }} />);
    fireEvent.click(screen.getByText("Excel"));
    expect(download).toHaveBeenCalledWith("/v1/sessions/s/results/r/download?format=xlsx", "results.xlsx");
  });

  it("shows a result file with its row count and a Download button", () => {
    const download = vi.fn();
    render(
      <Blocks
        blocks={[{ type: "file", file_id: "r", format: "xlsx", file_name: "results-r.xlsx", source: "result", row_count: 250,
                   download_url: "/v1/sessions/s/results/r/download?format=xlsx" }]}
        actions={{ download }}
      />,
    );
    expect(screen.getByText("Excel file")).toBeTruthy();
    expect(screen.getByText(/250 rows/)).toBeTruthy();
    fireEvent.click(screen.getByText("Download"));
    expect(download).toHaveBeenCalledWith("/v1/sessions/s/results/r/download?format=xlsx", "results-r.xlsx");
  });

  it("renders a drafted email with copy and mail-app actions", () => {
    render(
      <Blocks blocks={[{ type: "email", subject: "Agreement prices", to: "Sales team", body_text: "Hi team,\n\nPrices are below.\n\n[Your name]" }]}
              actions={{ download: vi.fn() }} />,
    );
    expect(screen.getByText("Agreement prices")).toBeTruthy();
    expect(screen.getByText("Copy email")).toBeTruthy();
    expect(screen.getByText("Open in mail app").getAttribute("href")).toMatch(/^mailto:\?subject=Agreement%20prices/);
  });

  it("never renders HTML from the model and keeps unknown blocks readable", () => {
    const { container } = render(
      <Blocks blocks={[{ type: "text", markdown: "<script>alert(1)</script><b>bold</b>" }, { type: "sparkle", x: 1 }]}
              actions={{ download: vi.fn() }} />,
    );
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("b")).toBeNull();
    expect(screen.getByText("Unrecognised response type")).toBeTruthy();
  });

  it("shows notices as a titled callout", () => {
    render(<Blocks blocks={[{ type: "notice", level: "warning", code: "EMPTY", title: "No rows", message: "Nothing matched." }]}
                   actions={{ download: vi.fn() }} />);
    expect(screen.getByText("No rows").parentElement!.className).toBe("notice notice-warning");
  });
});
