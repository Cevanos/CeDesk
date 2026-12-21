/** Import redesign (uploads, credential lifecycle, field plan, rules). Shapes follow the handoff. */

export type UploadState = "receiving" | "checking" | "complete" | "abandoned" | (string & {});

export interface UploadFile {
  name: string;
  size: number;
  /** What the server found in the file, once checked. */
  kind: string | null;
  parts: number;
  /** Always read from the server, never hard-coded. */
  part_size: number;
  /** Part numbers already stored. */
  received: number[];
}

export interface UploadProblem {
  file: string;
  reason: string;
  line: number | null;
  /** The file inside a ZIP. */
  member: string | null;
  /** Opaque: send it back in `accept` when `acceptable` is true. */
  code: string | null;
  /** The Admin may choose to continue past this problem. */
  acceptable: boolean;
}

export interface UploadReport {
  counts: Record<string, number>;
  statuses: string[];
  priorities: string[];
  channels: string[];
  first_created_at: string | null;
  last_created_at: string | null;
  account: string | null;
  attention: Record<string, number>;
  incomplete: { comments_absent: number; ticket_ids: string[] };
  files: unknown[];
  inputs: unknown[];
  warnings: string[];
  /** The server's whole report, for formats (Intercom) whose keys differ from Zendesk's. */
  raw: Record<string, unknown>;
}

export interface Upload {
  id: string;
  source: string;
  format: string;
  state: UploadState;
  files: UploadFile[];
  problems: UploadProblem[];
  warnings: string[];
  counts: Record<string, number>;
  report: UploadReport | null;
  /** The import connection that the finished upload became. */
  connection: { id: string; label: string | null } | null;
}

export type CredentialKind = "service_account" | "agent" | "unknown";

export interface ConnectionPermission {
  area: string;
  readable: boolean;
}

export interface ConnectionInfo {
  id: string;
  source: string;
  label: string | null;
  state: string | null;
  credentials_hint: string | null;
  credentials_stored: boolean | null;
  credentials_until: string | null;
  files_until: string | null;
  sync_warn_at: string | null;
  sync_extensions: number;
  credential_kind: CredentialKind | null;
  credential_admin: boolean;
  permissions: ConnectionPermission[];
  credential_notes: string[];
}

export interface StatusOption {
  code: string;
  label: string;
}
export type StatusTarget = "open" | "pending" | "resolved";

export type FieldChoice = "keep" | "text" | "select" | "tags" | "skip";
export type FieldStatus = "builtin" | "exact" | "needs_choice" | "unsupported" | "over_limit";

export interface FieldOutcome {
  ref: string;
  label: string;
  entity: "contact" | "company" | "ticket" | (string & {});
  source_kind: string;
  target_key: string | null;
  target_kind: string | null;
  reuse: boolean;
  status: FieldStatus;
  note: string | null;
  allowed: FieldChoice[];
}
