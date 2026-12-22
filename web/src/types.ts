// Shapes from the REST API (see docs/typed_answer_payload_contract.md and GET /openapi.json).

export interface Cell {
  v?: unknown;
  d?: string;
}

export interface Column {
  key?: string;
  label?: string;
  value_type?: string;
  semantic_type?: string;
  currency?: string | null;
  code_meaning?: Record<string, string>;
}

export type Block =
  | { type: "text"; markdown: string }
  | { type: "scalar"; label?: string; value?: Cell; as_of?: string | null }
  | { type: "record"; title?: string | null; fields?: { key?: string; label?: string; value?: Cell }[] }
  | { type: "list"; label?: string; items?: Cell[]; total_items?: number }
  | {
      type: "table";
      title?: string | null;
      columns?: Column[];
      rows?: Cell[][];
      row_count_shown?: number;
      total_rows?: number;
      truncated?: boolean;
      download_urls?: { csv?: string; xlsx?: string } | null;
    }
  | { type: "chart"; title?: string; chart_type?: string }
  | {
      type: "file";
      file_id: string;
      format?: string;
      file_name?: string | null;
      download_url?: string;
      size_bytes?: number | null;
      source?: string;
      request_id?: string;
      row_count?: number;
    }
  | { type: "notice"; level?: string; code?: string; title?: string; message?: string }
  | { type: "clarification"; question?: string; options?: string[] }
  | { type: "email"; subject: string; to?: string | null; body_text: string; markdown?: string }
  | { type: string; [key: string]: unknown };

export interface GroundingTrace {
  objects?: string[];
  metrics?: string[];
  formulas?: string[];
  filters?: string[];
  joins?: string[];
  as_of?: string | null;
  row_count?: number | null;
  truncated?: boolean;
  data_mode?: string | null;
  sql?: string | null;
  caveats?: string[];
}

export interface Payload {
  confidence_score?: number | null;
  confidence_level?: "high" | "moderate" | "low" | null;
  confidence_breakdown?: Record<string, number> | null;
  confidence_notes?: string[] | null;
  payload_version?: string;
  status?: string;
  request_id?: string;
  as_of?: string | null;
  blocks: Block[];
  grounding_trace?: GroundingTrace | null;
  files?: FileOut[];
}

export interface FileOut {
  file_id: string;
  format: string;
  file_name?: string | null;
  size_bytes?: number | null;
  download_url?: string;
}

export interface SessionOut {
  session_id: string;
  title: string | null;
  created_at: string;
  last_activity_at: string;
  turns: number;
  summary_label: "final" | "provisional" | "pending" | "none";
  summary_text: string | null;
}

export interface SessionPage {
  items: SessionOut[];
  page: number;
  page_size: number;
  has_more: boolean;
}

export interface PendingQuestion {
  kind?: string | null;
  question?: string | null;
  options?: string[];
  request_id?: string;
}

export interface MessageOut {
  id: string | null;
  role: "user" | "assistant";
  text: string;
  request_id: string | null;
  payload?: Payload | null;
}

export interface MessagesOut {
  messages: MessageOut[];
  running_summary: string | null;
  pending: PendingQuestion | null;
}

export interface MeOut {
  user_id: string;
  roles: string[];
  environment: "local" | "azure";
  features: { ontology_upload?: boolean; data_mode?: string; exports?: string[] };
}

export interface ContextOut {
  context_tokens: number;
  budget_tokens: number;
  compact_at_tokens: number;
  compaction_count: number;
}

export interface CallEntry {
  seq?: number;
  kind?: string;
  name?: string;
  duration_ms?: number | null;
  status?: string;
}

/** One `event:` / `data:` pair from POST .../messages or .../resume. */
export interface StreamEvent {
  event: string;
  data: Record<string, unknown>;
}

/** What the chat shows: one bubble. */
export interface ChatItem {
  key: string;
  role: "user" | "assistant";
  text: string;
  requestId?: string | null;
  payload?: Payload | null;
  progress?: string[];
  running?: boolean;
  calls?: CallEntry[];
  rating?: 1 | -1;
}
