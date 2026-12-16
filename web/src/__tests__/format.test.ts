import { describe, expect, it } from "vitest";
import { cellText, mailtoHref, quickReplies, sessionLabel } from "../format";
import type { Block, SessionOut } from "../types";

describe("format helpers", () => {
  it("prefers the display string and keeps leading zeros", () => {
    expect(cellText({ v: "0000012345", d: "0000012345" })).toBe("0000012345");
    expect(cellText({ v: null })).toBe("—");
    expect(cellText(undefined)).toBe("—");
  });

  it("offers one click for every row in Excel only after the offer", () => {
    const offer: Block[] = [
      { type: "table", total_rows: 250, rows: [], columns: [] },
      { type: "notice", code: "MORE_ROWS", message: "Would you like all 250 rows in Excel?" },
    ];
    expect(quickReplies(offer)).toEqual([{ label: "Yes, all 250 rows in Excel", text: "yes" }]);
    expect(quickReplies([{ type: "table", total_rows: 3 }])).toEqual([]);
    expect(quickReplies(undefined)).toEqual([]);
  });

  it("builds a mailto link and drops a recipient that is not an address", () => {
    const href = mailtoHref("Q1 prices", "Hi team,\n\nPrices are up.", "Sales team");
    expect(href.startsWith("mailto:?subject=Q1%20prices&body=Hi%20team%2C%0A%0APrices")).toBe(true);
    expect(mailtoHref("s", "b", "a@b.com").startsWith("mailto:a%40b.com?")).toBe(true);
    expect(decodeURIComponent(mailtoHref("s", "x".repeat(5000)))).toContain("[Draft shortened");
  });

  it("labels sessions by age", () => {
    const s = { title: "Expiring contracts", last_activity_at: "2026-12-10T10:00:00Z" } as SessionOut;
    expect(sessionLabel(s, new Date("2026-12-16T10:00:00Z"))).toBe("6 days ago · Expiring contracts");
    expect(sessionLabel({ ...s, title: null }, new Date("2026-12-10T12:00:00Z"))).toBe("Today · Untitled conversation");
  });
});
