import type { Block, Cell, ChatItem, SessionOut } from "./types";

export const NULL_DISPLAY = "—";
const NUMERIC = new Set(["currency", "unit_price", "quantity", "count", "measure", "percent"]);

export const isNumeric = (semantic?: string) => !!semantic && NUMERIC.has(semantic);

/** Show the API's display string; the raw value only when there is none. */
export function cellText(cell: Cell | null | undefined): string {
  if (!cell) return NULL_DISPLAY;
  if (cell.d !== undefined && cell.d !== null && cell.d !== "") return cell.d;
  if (cell.v === undefined || cell.v === null) return NULL_DISPLAY;
  return String(cell.v);
}

/** The one-click reply to an offer in the answer ("Would you like all 250 rows in Excel?"). */
export function quickReplies(blocks: Block[] | undefined): { label: string; text: string }[] {
  if (!blocks?.some((b) => b.type === "notice" && (b as { code?: string }).code === "MORE_ROWS")) return [];
  const table = blocks.find((b) => b.type === "table") as { total_rows?: number } | undefined;
  const total = table?.total_rows;
  return [{ label: total ? `Yes, all ${total.toLocaleString("en-US")} rows in Excel` : "Yes, all rows in Excel", text: "yes" }];
}

/** A mailto: link for a drafted email. Mail apps cap the link length, so a long body is cut with a note. */
export function mailtoHref(subject: string, body: string, to?: string | null): string {
  const max = 1800;
  const cut = body.length > max ? body.slice(0, max) + "\n\n[Draft shortened: paste the full text from the app]" : body;
  const recipient = to && /^[^\s@]+@[^\s@]+$/.test(to) ? encodeURIComponent(to) : "";
  return `mailto:${recipient}?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(cut)}`;
}

export function sessionLabel(s: SessionOut, now = new Date()): string {
  const when = new Date(s.last_activity_at);
  const days = Math.floor((now.getTime() - when.getTime()) / 86_400_000);
  const age = days <= 0 ? "Today" : days === 1 ? "Yesterday" : days < 7 ? `${days} days ago` : "Older";
  return `${age} · ${s.title || "Untitled conversation"}`;
}

/** Plain text of an assistant reply, for the Copy button. */
export function plainText(item: ChatItem): string {
  const blocks = item.payload?.blocks;
  if (!blocks?.length) return item.text;
  return blocks
    .map((b) => {
      const x = b as Record<string, unknown>;
      if (b.type === "text") return String(x.markdown ?? "");
      if (b.type === "email") return `Subject: ${x.subject}\n\n${x.body_text}`;
      if (b.type === "notice") return String(x.message ?? "");
      if (b.type === "table") {
        const cols = (x.columns as { label?: string }[] | undefined) ?? [];
        const rows = (x.rows as Cell[][] | undefined) ?? [];
        return [cols.map((c) => c.label ?? "").join("\t"), ...rows.map((r) => r.map(cellText).join("\t"))].join("\n");
      }
      return "";
    })
    .filter(Boolean)
    .join("\n\n");
}
