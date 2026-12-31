export type JsonRecord = Record<string, unknown>;

export interface DocumentType {
  id: string;
  name: string;
  required: boolean;
  multiple?: boolean;
  description?: string;
}

export interface SubmissionMetadata {
  declaration_source?: "vendor_form" | "manual";
  legal_name_declared?: string;
  contact_email?: string;
  state_declared?: string;
  declared_msme?: boolean;
  parent_submission_id?: string;
}

export interface GeminiHealth { ok: boolean; model: string; message: string; error_code?: string; http_status?: number; }

export type OverrideDecision = "APPROVED" | "REJECTED" | "PENDING_RESUBMIT";

export interface OverridePayload {
  decision: OverrideDecision;
  reviewer_name: string;
  reason: string;
  save_alias_to_aop: boolean;
  alias_legal_name?: string;
  alias_bank_holder?: string;
}

export interface ReviewFeedback {
  reason: string;
  check_code: string | null;
  decision: string | null;
  reviewer_name: string;
  created_at: string;
  proposal_id: string | null;
  proposal_status: string | null;
  analysis: {source: string; root_cause: string | null; explanation: string; recommended_improvement: string};
}

export interface CheckResult {
  id: string;
  name: string;
  status: string;
  severity?: string;
  confidence?: number;
  message?: string;
  details?: string;
  document?: string;
  evidence?: JsonRecord;
}

export interface SubmissionDocument {
  id: string;
  name: string;
  filename?: string;
  content_type?: string;
  status?: string;
  url?: string;
  preview_url?: string;
  [key: string]: unknown;
}

export interface AuditEntry {
  id?: string;
  action?: string;
  actor?: string;
  timestamp?: string;
  details?: string;
  [key: string]: unknown;
}

export interface BulkSuggestion {
  index: number;
  input_index: number;
  start_page?: number;
  end_page?: number;
  page_count?: number;
  pdf_base64?: string;
  filename: string;
  suggested_slot: string;
  assigned: boolean;
  source?: string;
  reason?: string;
}
export interface BulkResult {
  suggestions: BulkSuggestion[];
  missing_slots: string[];
}
export interface RunEvent {
  id: number;
  stage: string;
  status: string;
  message: string;
  started_at: string;
  completed_at?: string;
  duration_ms?: number;
}
export interface VendorMessage {
  id: string;
  kind: string;
  recipient: string;
  subject: string;
  body: string;
  status: string;
  created_at: string;
}
export interface ExceptionReport {
  source: string;
  human_review_required: boolean;
  requested_slots: string[];
  issues: Array<{ title?: string; slots?: string[]; expected?: unknown; actual?: unknown; action?: string;
    severity?: string; review_reason?: string; sources?: {id:string;page?:number}[]; check_code: string; status: string; message: string; cause: string; human_review: boolean;
    ai_suggestion?: { cause: string; explanation: string; recommended_action: string } }>;
}

export interface Submission {
  workflow_status?: string;
  exception_summary?: string;
  correction_requested?: boolean;
  id: string;
  vendor_name?: string;
  company_name?: string;
  vendor_email?: string;
  email?: string;
  status?: string;
  created_at?: string;
  updated_at?: string;
  checks?: CheckResult[];
  feedback?: ReviewFeedback[];
  documents?: SubmissionDocument[];
  audit_trail?: AuditEntry[];
  audit?: AuditEntry[];
  parent_submission_id?: string;
  case_id?: string;
  latest_submission_id?: string;
  latest_status?: string;
  is_latest?: boolean;
  reused?: boolean;
  processing_status?: string;
  technical_failures?: {document_id:string; slot:string; error_code:string; category:string; message:string; attempt_count:number}[];
  pending_document_count?: number;
  saved_document_count?: number;
  duplicate_candidates?: {case_id: string; submission_id: string; status: string; reasons: string[]}[];
  child_submission_ids?: string[];
  children?: Array<string | { id?: string; submission_id?: string; status?: string }>;
  active_resubmit_link?: ResubmitLink | null;
  aop_proposal_id?: string | null;
  run_events?: RunEvent[];
  vendor_messages?: VendorMessage[];
  exception_report?: ExceptionReport | null;
  [key: string]: unknown;
}

export interface ResubmitLink {
  token: string;
  url: string;
  expires_at: string;
  required_slots: string[];
  slot_reasons: Record<string, string[]>;
}

export interface ResubmitInfo {
  submission_id: string;
  legal_name: string;
  expires_at: string;
  required_slots: string[];
  slot_reasons: Record<string, string[]>;
  accepted_docs: Array<{ doc_slot: string; original_filename: string }>;
}

export interface ResubmitResult {
  child_submission_id: string;
  parent_submission_id: string;
  status: string;
  docs_inherited_count: number;
  docs_reprocessed_count: number;
  message: string;
}

export interface SubmissionDiff {
  parent_id: string;
  child_id: string;
  parent_status: string;
  child_status: string;
  parent_aop_version: string | number | null;
  child_aop_version: string | number | null;
  docs_inherited_count: number;
  docs_reprocessed_count: number;
  doc_changes: Array<{
    doc_slot: string;
    change_type: string;
    old_filename: string | null;
    new_filename: string | null;
    ai_reprocessed: boolean;
  }>;
  check_changes: Array<{
    category: string;
    rule_code: string;
    doc_slot: string | null;
    change_type: string;
    before_status: string | null;
    after_status: string | null;
    before_value: unknown;
    after_value: unknown;
    after_detail: string | null;
  }>;
}

export interface AopProposal {
  id: string;
  base_version: string | number;
  source_submission_id: string | null;
  reviewer_name: string;
  override_note: string;
  proposed_patch: unknown;
  proposed_config: unknown;
  diff_summary: unknown;
  ai_rationale: string | null;
  unsupported_reason: string | null;
  dry_run_report: unknown;
  status: string;
  merged_version: string | number | null;
  created_at: string;
  decided_at: string | null;
}

export interface ProposeAopPayload {
  override_note: string;
  reviewer_name: string;
  source_submission_id?: string;
}

export interface MergeProposalPayload {
  reviewer_name: string;
  acknowledge_regressions?: boolean;
}

export interface DiscardProposalPayload {
  reviewer_name: string;
  reason?: string;
}

export interface AopRule {
  id?: string;
  name?: string;
  check?: string;
  description?: string;
  category?: string;
  enabled?: boolean;
  severity?: string;
  [key: string]: unknown;
}

export interface AopVersion {
  id?: string;
  version?: string;
  name?: string;
  effective_at?: string;
  created_at?: string;
  active?: boolean;
  created_by?: string;
  change_reason?: string;
  is_active?: boolean;
  aliases?: {
    legal_names?: string[];
    bank_holders?: string[];
  };
  rules: AopRule[];
  [key: string]: unknown;
}

export interface AopResponse {
  active: AopVersion;
  history: AopVersion[];
}

export interface DemoSeedResult {
  created: number;
  count: number;
  submissions: Submission[];
}

export class ContactEmailError extends Error {}

export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const publicRoute = path.startsWith("/vendor/") || path.startsWith("/resubmit/");
  let response: Response;
  try {
    response = await fetch(`/api${path}`, {
      ...init,
      headers: init?.body instanceof FormData
        ? init.headers
        : { "Content-Type": "application/json", ...init?.headers },
    });
  } catch {
    throw new ApiError("Connection lost. Check your connection and try again.", 0);
  }
  if (!response.ok) {
    const body = await response.text();
    let detail = body;
    try {
      const parsed = JSON.parse(body) as { detail?: unknown; message?: unknown };
      if (response.status === 422 && typeof parsed.detail === "object" && parsed.detail !== null &&
          "field" in parsed.detail && parsed.detail.field === "contact_email" &&
          "message" in parsed.detail && typeof parsed.detail.message === "string") {
        throw new ContactEmailError(parsed.detail.message);
      }
      detail = String(parsed.detail ?? parsed.message ?? body);
    } catch (error) {
      if (error instanceof ContactEmailError) throw error;
      // Keep the response text when it is not JSON.
    }
    if (response.status === 401 && !path.startsWith("/auth/") && !path.startsWith("/resubmit/") && !path.startsWith("/vendor/")) {
      window.dispatchEvent(new Event("zamp-auth-required"));
    }
    if (publicRoute) {
      const messages: Record<number,string> = {
        400:"Check that each file is a readable PDF, JPG or PNG without a password.",
        401:"Refresh the page to reopen your vendor session.",
        403:"This update is managed by the onboarding team.",
        404:"This application or request is unavailable in this browser.",
        409:"This application has changed. Reopen the latest version in My submissions.",
        410:detail.includes("expired")?"This link has expired.":"This link has been used or replaced.",
        413:"The upload is too large. Choose smaller files.",
        422:"Check the form details and attach the requested documents before continuing.",
      };
      throw new ApiError(messages[response.status] ?? "We couldn’t complete that request. Please try again.", response.status);
    }
    throw new ApiError(detail || `Request failed (${response.status})`, response.status);
  }
  if (response.status === 204) return undefined as T;
  try {
    return await response.json() as T;
  } catch {
    throw new ApiError("The API returned an invalid or empty JSON response.", response.status);
  }
}

function unwrapList<T>(value: unknown, keys: string[]): T[] {
  if (Array.isArray(value)) return value as T[];
  if (value && typeof value === "object") {
    const object = value as JsonRecord;
    for (const key of [...keys, "data"]) if (Array.isArray(object[key])) return object[key] as T[];
    if (object.data && object.data !== value && typeof object.data === "object") {
      return unwrapList<T>(object.data, keys);
    }
  }
  throw new ApiError(`Unexpected API response. Expected an array or an object containing ${keys.join(", ")}.`, -1);
}

const documentSlotAliases: Record<string, string[]> = {
  coi: ["coi", "certificate_of_incorporation", "incorporation_certificate", "incorporation"],
  company_pan: ["company_pan", "company_pan_card", "pan", "pan_card"],
  gst_cert: ["gst_cert", "gst", "gst_certificate", "gst_registration_certificate", "gst_registration_certificates"],
  udyam_cert: ["udyam_cert", "udyam", "udyam_certificate", "msme_certificate", "udyam_msme_certificate"],
  msmed_declaration: ["msmed_declaration", "msmed", "msmed_declaration_letter"],
  cbre_vendor_form: ["cbre_vendor_form", "cbre_form", "vendor_form", "vendor_onboarding_form", "vendor_setup_onboarding_form", "cbre_vendor_setup_vendor_onboarding_form"],
  signed_agreement: ["signed_agreement", "agreement"],
  cancelled_cheque: ["cancelled_cheque", "canceled_cheque", "cheque"],
  bank_certificate: ["bank_certificate", "bank_letter", "beneficiary_bank_letter", "bank_certificate_beneficiary_bank_letter"],
};

function canonicalDocumentSlot(values: unknown[]): string | undefined {
  const normalized = values
    .filter((value): value is string => typeof value === "string")
    .map((value) => value.toLowerCase().replace(/[^a-z0-9]/g, ""));
  for (const [slot, aliases] of Object.entries(documentSlotAliases)) {
    const aliasKeys = [slot, ...aliases].map((alias) => alias.replace(/[^a-z0-9]/g, ""));
    if (normalized.some((value) => aliasKeys.includes(value))) return slot;
  }
  return undefined;
}

function normalizeDocumentTypes(value: unknown): DocumentType[] {
  const types = unwrapList<unknown>(value, ["doc_types", "document_types", "documents", "items"]);
  if (!types.length) throw new ApiError("The doc-types API returned no document slots.", -1);
  const normalized = types.map((entry, index) => {
    if (!entry || typeof entry !== "object" || Array.isArray(entry)) {
      throw new ApiError(`Invalid document type at index ${index}.`, -1);
    }
    const item = entry as JsonRecord;
    const keys = [item.slot, item.field_name, item.doc_type, item.code, item.key, item.id, item.type, item.name, item.label, item.title, item.display_name];
    const id = canonicalDocumentSlot(keys);
    if (!id) throw new ApiError(`Unknown document slot returned by the API at index ${index}.`, -1);
    return {
      id,
      name: String(item.name ?? item.label ?? item.title ?? item.display_name ?? item.description ?? id),
      required: Boolean(item.required ?? item.is_required),
      multiple: id === "gst_cert" || Boolean(item.multiple ?? item.allow_multiple),
      description: typeof item.description === "string" ? item.description : undefined,
    };
  });
  if (new Set(normalized.map((item) => item.id)).size !== normalized.length) {
    throw new ApiError("The doc-types API returned duplicate document slots.", -1);
  }
  const missing = Object.keys(documentSlotAliases).filter((slot) => !normalized.some((item) => item.id === slot));
  if (missing.length) throw new ApiError(`The doc-types API is missing expected slots: ${missing.join(", ")}.`, -1);
  return normalized;
}

function normalizeDocuments(value: unknown): SubmissionDocument[] {
  if (value === undefined) return [];
  if (value === null) throw new ApiError("Submission documents must be an array or slot map.", -1);
  if (Array.isArray(value)) return value.map((entry, index) => {
    if (!entry || typeof entry !== "object" || Array.isArray(entry)) {
      throw new ApiError(`Invalid document metadata at index ${index}.`, -1);
    }
    const doc = entry as JsonRecord;
    const id = doc.id ?? doc.doc_id ?? doc.document_id;
    if (id === undefined || id === null) throw new ApiError(`Document metadata at index ${index} has no document ID.`, -1);
    return {
      ...doc,
      id: String(id),
      name: String(doc.name ?? doc.doc_type ?? doc.slot ?? doc.filename ?? `Document ${index + 1}`),
      filename: typeof (doc.filename ?? doc.original_filename) === "string" ? String(doc.filename ?? doc.original_filename) : undefined,
      content_type: typeof (doc.content_type ?? doc.media_type) === "string" ? String(doc.content_type ?? doc.media_type) : undefined,
    } as SubmissionDocument;
  });
  if (typeof value === "object") {
    return Object.entries(value as JsonRecord).flatMap(([slot, entry]) => {
      const items = Array.isArray(entry) ? entry : [entry];
      return items.map((item, index) => {
        if (!item || typeof item !== "object" || Array.isArray(item)) {
          throw new ApiError(`Invalid document metadata for slot ${slot}.`, -1);
        }
        const doc = item as JsonRecord;
        const id = doc.id ?? doc.doc_id ?? doc.document_id;
        if (id === undefined || id === null) throw new ApiError(`Document metadata for slot ${slot} has no document ID.`, -1);
        return {
          ...doc,
          id: String(id),
          name: String(doc.name ?? doc.doc_type ?? doc.slot ?? slot),
          filename: typeof (doc.filename ?? doc.original_filename) === "string" ? String(doc.filename ?? doc.original_filename) : undefined,
          content_type: typeof (doc.content_type ?? doc.media_type) === "string" ? String(doc.content_type ?? doc.media_type) : undefined,
        } as SubmissionDocument;
      });
    });
  }
  throw new ApiError("Unexpected document metadata in the submission response.", -1);
}

function normalizeChecks(value: unknown): CheckResult[] {
  if (value === undefined) return [];
  if (value === null) throw new ApiError("Submission checks must be an array or check map.", -1);
  const entries: Array<[string, unknown]> = Array.isArray(value)
    ? value.map((entry, index) => [String(index), entry])
    : typeof value === "object"
      ? Object.entries(value as JsonRecord)
      : [];
  if (!Array.isArray(value) && typeof value !== "object") {
    throw new ApiError("Unexpected checks shape in the submission response.", -1);
  }
  return entries.map(([key, entry]) => {
    if (!entry || typeof entry !== "object" || Array.isArray(entry)) {
      throw new ApiError(`Invalid verification check ${key}.`, -1);
    }
    const check = entry as JsonRecord;
    const passed = check.passed;
    const status = check.status ?? check.result ?? (typeof passed === "boolean" ? (passed ? "PASSED" : "FAILED") : "Unknown");
    return {
      ...check,
      id: String(check.id ?? check.check_id ?? check.code ?? key),
      name: String(check.name ?? check.label ?? check.title ?? check.check ?? check.code ?? key),
      status: String(status),
      severity: typeof check.severity === "string" ? check.severity : undefined,
      message: typeof (check.message ?? check.notes ?? check.detail) === "string"
        ? String(check.message ?? check.notes ?? check.detail)
        : undefined,
      details: typeof check.details === "string" ? check.details : undefined,
      evidence: check.evidence && typeof check.evidence === "object" && !Array.isArray(check.evidence)
        ? check.evidence as JsonRecord
        : undefined,
    } as CheckResult;
  });
}

function normalizeAudit(value: unknown): AuditEntry[] {
  if (value === undefined) return [];
  if (value === null) throw new ApiError("Submission audit trail must be an array.", -1);
  if (!Array.isArray(value)) throw new ApiError("Unexpected audit trail shape in the submission response.", -1);
  return value.map((entry, index) => {
    if (!entry || typeof entry !== "object" || Array.isArray(entry)) {
      throw new ApiError(`Invalid audit trail entry at index ${index}.`, -1);
    }
    const event = entry as JsonRecord;
    const payload = event.details ?? event.payload;
    return {
      ...event,
      id: typeof event.id === "string" ? event.id : undefined,
      action: String(event.action ?? event.event_type ?? event.type ?? "Submission event"),
      actor: typeof event.actor === "string" ? event.actor : undefined,
      timestamp: String(event.timestamp ?? event.created_at ?? ""),
      details: typeof payload === "string" ? payload : payload === undefined ? undefined : JSON.stringify(payload),
    } as AuditEntry;
  });
}

function asRecord(value: unknown): JsonRecord | undefined {
  return value && typeof value === "object" && !Array.isArray(value) ? value as JsonRecord : undefined;
}

function normalizeSlotReasons(value: unknown): Record<string, string[]> {
  const reasons = asRecord(value) ?? {};
  return Object.fromEntries(Object.entries(reasons).map(([slot, entries]) => [
    slot,
    Array.isArray(entries) ? entries.map(String) : typeof entries === "string" ? [entries] : [],
  ]));
}

function normalizeResubmitLink(value: unknown): ResubmitLink | null {
  const link = asRecord(value);
  if (!link || typeof link.token !== "string" || typeof link.url !== "string") return null;
  return {
    token: link.token,
    url: link.url,
    expires_at: String(link.expires_at ?? link.expiry ?? link.expires ?? ""),
    required_slots: Array.isArray(link.required_slots) ? link.required_slots.map(String) : [],
    slot_reasons: normalizeSlotReasons(link.slot_reasons ?? link.reasons),
  };
}

function normalizeSubmission(value: unknown, fallbackId?: string, requireDetails = false): Submission {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new ApiError("Unexpected submission response shape.", -1);
  }
  let row = value as JsonRecord;
  if (row.data && typeof row.data === "object" && !Array.isArray(row.data)) {
    row = { ...row, ...(row.data as JsonRecord) };
  }
  const verificationValue = row.latest_verification ?? row.verification ?? row.run;
  if (verificationValue && typeof verificationValue === "object" && !Array.isArray(verificationValue)) {
    row = { ...(verificationValue as JsonRecord), ...row };
  }
  if (row.submission && typeof row.submission === "object" && !Array.isArray(row.submission)) {
    row = { ...row, ...(row.submission as JsonRecord) };
  }
  const id = row.id ?? row.submission_id ?? fallbackId;
  if (id === undefined || id === null || String(id).length === 0) {
    throw new ApiError("Submission response does not include a submission ID.", -1);
  }
  const detailFields = ["status", "overall_status", "verification_status", "metadata", "metadata_json", "documents", "document_metadata", "files", "checks", "rule_matrix", "stage2_summary", "audit", "audit_log", "audit_trail", "created_at"];
  if (!detailFields.some((field) => field in row)) {
    throw new ApiError("Submission response contains an ID but no submission details.", -1);
  }
  if (requireDetails) {
    const hasMetadata = "metadata" in row || "metadata_json" in row;
    const hasDocuments = "documents" in row || "document_metadata" in row || "files" in row;
    const hasChecks = "checks" in row || "verification_checks" in row || "verification_results" in row || "rule_matrix" in row;
    const hasAudit = "audit" in row || "audit_log" in row || "audit_trail" in row || "events" in row;
    if (!hasMetadata || !hasDocuments || !hasChecks || !hasAudit) {
      throw new ApiError("Submission detail is missing metadata, documents, checks, or audit trail.", -1);
    }
  }
  const metadataValue = row.metadata_json ?? row.metadata;
  let metadata: JsonRecord = {};
  if (requireDetails && metadataValue === undefined) {
    throw new ApiError("Submission detail is missing metadata.", -1);
  }
  if (requireDetails && metadataValue === null) {
    throw new ApiError("Submission detail contains null metadata.", -1);
  }
  if (metadataValue && typeof metadataValue === "object" && !Array.isArray(metadataValue)) metadata = metadataValue as JsonRecord;
  else if (typeof metadataValue === "string") {
    let parsed: unknown;
    try {
      parsed = JSON.parse(metadataValue);
    } catch {
      throw new ApiError("Submission metadata_json contains invalid JSON.", -1);
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      throw new ApiError("Submission metadata must be a JSON object.", -1);
    }
    metadata = parsed as JsonRecord;
  } else if (metadataValue !== undefined && metadataValue !== null) {
    throw new ApiError("Submission metadata must be an object or JSON object string.", -1);
  }
  const docs = row.documents !== undefined ? row.documents : row.document_metadata ?? row.files;
  const checks = row.checks !== undefined ? row.checks : row.verification_checks ?? row.verification_results ?? row.rule_matrix;
  const audit = row.audit_trail !== undefined ? row.audit_trail : row.audit_log ?? row.audit ?? row.events;
  const status = row.status ?? row.overall_status ?? row.verification_status;
  return {
    ...row,
    id: String(id),
    vendor_name: String(row.legal_name_declared ?? metadata.legal_name_declared ?? metadata.legal_name ?? row.legal_name ?? row.vendor_name ?? row.company_name ?? ""),
    vendor_email: String(row.contact_email ?? metadata.contact_email ?? row.vendor_email ?? row.email ?? ""),
    status: status === undefined || status === null ? undefined : String(status),
    documents: normalizeDocuments(docs),
    checks: normalizeChecks(checks),
    audit_trail: normalizeAudit(audit),
    parent_submission_id: row.parent_submission_id == null && row.parent_id == null
      ? undefined
      : String(row.parent_submission_id ?? row.parent_id),
    child_submission_ids: Array.isArray(row.child_submission_ids) ? row.child_submission_ids.map(String) : undefined,
    children: Array.isArray(row.children) ? row.children as Submission["children"] : undefined,
    active_resubmit_link: normalizeResubmitLink(row.active_resubmit_link),
    metadata,
  } as Submission;
}

function normalizeResubmitInfo(value: unknown): ResubmitInfo {
  const row = asRecord(value);
  if (!row || row.submission_id == null || !Array.isArray(row.required_slots)) {
    throw new ApiError("The resubmission link response is incomplete or unavailable.", -1);
  }
  const accepted = Array.isArray(row.accepted_docs) ? row.accepted_docs : [];
  return {
    submission_id: String(row.submission_id),
    legal_name: String(row.legal_name ?? "Vendor"),
    expires_at: String(row.expires_at ?? row.expiry ?? ""),
    required_slots: row.required_slots.map(String),
    slot_reasons: normalizeSlotReasons(row.slot_reasons ?? row.reasons),
    accepted_docs: accepted.flatMap((entry) => {
      const doc = asRecord(entry);
      return doc && typeof doc.doc_slot === "string"
        ? [{ doc_slot: doc.doc_slot, original_filename: String(doc.original_filename ?? "") }]
        : [];
    }),
  };
}

function normalizeResubmitResult(value: unknown): ResubmitResult {
  const row = asRecord(value);
  if (!row || row.child_submission_id == null || row.parent_submission_id == null) {
    throw new ApiError("The resubmission response is missing its submission IDs.", -1);
  }
  return {
    child_submission_id: String(row.child_submission_id),
    parent_submission_id: String(row.parent_submission_id),
    status: String(row.status ?? "Submitted"),
    docs_inherited_count: Number(row.docs_inherited_count ?? 0),
    docs_reprocessed_count: Number(row.docs_reprocessed_count ?? 0),
    message: String(row.message ?? "Your updated documents were submitted."),
  };
}

function normalizeSubmissionDiff(value: unknown): SubmissionDiff {
  const row = asRecord(value);
  if (!row || row.parent_id == null || row.child_id == null) {
    throw new ApiError("The submission comparison response is incomplete.", -1);
  }
  const docChanges = Array.isArray(row.doc_changes) ? row.doc_changes : [];
  const checkChanges = Array.isArray(row.check_changes) ? row.check_changes : [];
  return {
    parent_id: String(row.parent_id),
    child_id: String(row.child_id),
    parent_status: String(row.parent_status ?? "Unknown"),
    child_status: String(row.child_status ?? "Unknown"),
    parent_aop_version: typeof row.parent_aop_version === "string" || typeof row.parent_aop_version === "number" ? row.parent_aop_version : null,
    child_aop_version: typeof row.child_aop_version === "string" || typeof row.child_aop_version === "number" ? row.child_aop_version : null,
    docs_inherited_count: Number(row.docs_inherited_count ?? 0),
    docs_reprocessed_count: Number(row.docs_reprocessed_count ?? 0),
    doc_changes: docChanges.flatMap((entry) => {
      const change = asRecord(entry);
      return change ? [{
        doc_slot: String(change.doc_slot ?? "Document"),
        change_type: String(change.change_type ?? "changed"),
        old_filename: change.old_filename == null ? null : String(change.old_filename),
        new_filename: change.new_filename == null ? null : String(change.new_filename),
        ai_reprocessed: Boolean(change.ai_reprocessed),
      }] : [];
    }),
    check_changes: checkChanges.flatMap((entry) => {
      const change = asRecord(entry);
      return change ? [{
        category: String(change.category ?? "Check"),
        rule_code: String(change.rule_code ?? ""),
        doc_slot: change.doc_slot == null ? null : String(change.doc_slot),
        change_type: String(change.change_type ?? "changed"),
        before_status: change.before_status == null ? null : String(change.before_status),
        after_status: change.after_status == null ? null : String(change.after_status),
        before_value: change.before_value ?? change.before,
        after_value: change.after_value ?? change.after,
        after_detail: change.after_detail == null ? null : String(change.after_detail),
      }] : [];
    }),
  };
}

function normalizeProposal(value: unknown, fallback?: AopProposal): AopProposal {
  const outer = asRecord(value);
  const row = asRecord(outer?.proposal) ?? asRecord(outer?.merge_result) ?? outer;
  if (!row || (row.id == null && !fallback) || (row.status == null && row.merged_version == null && !fallback)) {
    throw new ApiError("The AOP proposal response is incomplete.", -1);
  }
  const merged = { ...fallback, ...row };
  return {
    id: String(merged.id),
    base_version: typeof merged.base_version === "number" ? merged.base_version : String(merged.base_version ?? ""),
    source_submission_id: merged.source_submission_id == null ? null : String(merged.source_submission_id),
    reviewer_name: String(merged.reviewer_name ?? ""),
    override_note: String(merged.override_note ?? ""),
    proposed_patch: merged.proposed_patch,
    proposed_config: merged.proposed_config,
    diff_summary: merged.diff_summary,
    ai_rationale: merged.ai_rationale == null ? null : String(merged.ai_rationale),
    unsupported_reason: merged.unsupported_reason == null ? null : String(merged.unsupported_reason),
    dry_run_report: merged.dry_run_report,
    status: String(row.status ?? (row.merged_version != null ? "MERGED" : fallback?.status ?? "")),
    merged_version: typeof merged.merged_version === "number" || typeof merged.merged_version === "string" ? merged.merged_version : null,
    created_at: String(merged.created_at ?? ""),
    decided_at: merged.decided_at == null ? null : String(merged.decided_at),
  };
}

function normalizeAopVersion(value: unknown, requireRules: boolean): AopVersion {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new ApiError("Unexpected AOP version shape.", -1);
  }
  const version = value as JsonRecord;
  const rawRules = version.rules ?? version.checks ?? version.verification_rules;
  const rawAliases = version.aliases ?? version.aliases_json;
  let aliases: AopVersion["aliases"];
  if (typeof rawAliases === "string") {
    try {
      const parsed: unknown = JSON.parse(rawAliases);
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error();
      aliases = parsed as AopVersion["aliases"];
    } catch {
      throw new ApiError("AOP alias data contains invalid JSON.", -1);
    }
  } else if (rawAliases && typeof rawAliases === "object" && !Array.isArray(rawAliases)) {
    aliases = rawAliases as AopVersion["aliases"];
  } else if (version.legal_names !== undefined || version.bank_holders !== undefined) {
    aliases = {
      legal_names: version.legal_names as string[] | undefined,
      bank_holders: version.bank_holders as string[] | undefined,
    };
  }
  if (aliases) {
    if (aliases.legal_names === undefined && aliases.bank_holders === undefined) {
      throw new ApiError("AOP alias data is missing its legal_names and bank_holders lists.", -1);
    }
    for (const key of ["legal_names", "bank_holders"] as const) {
      if (aliases[key] !== undefined && (!Array.isArray(aliases[key]) || aliases[key].some((item) => typeof item !== "string"))) {
        throw new ApiError(`AOP ${key} must be an array of strings.`, -1);
      }
    }
  }
  if (rawRules === undefined && !aliases && requireRules) {
    throw new ApiError("The active AOP response contains neither rules nor alias data.", -1);
  }
  const rules = rawRules === undefined ? [] : unwrapList<unknown>(rawRules, ["rules", "checks", "items"]).map((item, index) => {
    if (!item || typeof item !== "object" || Array.isArray(item)) {
      throw new ApiError(`Invalid rule in AOP version at index ${index}.`, -1);
    }
    return item as AopRule;
  });
  return {
    ...version,
    change_reason: String(version.change_reason ?? version.reason ?? ""),
    aliases,
    rules,
  } as AopVersion;
}

function normalizeAop(value: unknown): AopResponse {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new ApiError("Unexpected AOP response. Expected the active policy and version history.", -1);
  }
  const original = value as JsonRecord;
  const response = original.data && typeof original.data === "object" && !Array.isArray(original.data)
    ? { ...original, ...(original.data as JsonRecord) }
    : original;
  const container = response.aop && typeof response.aop === "object" && !Array.isArray(response.aop)
    ? { ...(response.aop as JsonRecord), ...response }
    : response;
  const activeValue = container.active_aop ?? container.active_version ?? container.active ?? container.current_aop ?? container.current;
  const versionHistory = container.version_history ?? container.versions ?? container.history;
  const active = activeValue ?? (
    container.rules !== undefined
    || container.checks !== undefined
    || container.aliases !== undefined
    || container.aliases_json !== undefined
      ? container
      : undefined
  );
  if (!active) throw new ApiError("AOP response is missing its active policy.", -1);
  if (versionHistory === undefined) {
    throw new ApiError("AOP response is missing its version history.", -1);
  }
  if (!Array.isArray(versionHistory)) {
    throw new ApiError("AOP version history must be an array.", -1);
  }
  const normalizedActive = normalizeAopVersion(active, true);
  const versions = (versionHistory ?? []).map((item) => normalizeAopVersion(item, false));
  const history = versions.filter((version) => {
    const isActive = version.active === true || version.is_active === true;
    const sameVersion = version.version !== undefined && normalizedActive.version !== undefined
      && String(version.version) === String(normalizedActive.version);
    return !isActive && !sameVersion;
  });
  return { active: normalizedActive, history };
}

function normalizeDemoSeed(value: unknown): DemoSeedResult {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new ApiError("Unexpected demo seed response shape.", -1);
  }
  const result = value as JsonRecord;
  if (typeof result.created !== "number" || typeof result.count !== "number" || !Array.isArray(result.submissions)) {
    throw new ApiError("Demo seed response is missing created, count, or submissions.", -1);
  }
  return {
    created: result.created,
    count: result.count,
    submissions: result.submissions.map((item) => normalizeSubmission(item)),
  };
}

export const api = {
  session: () => request<{authenticated:boolean;configured:boolean}>("/auth/session"),
  login: (password:string) => request<{authenticated:boolean;configured:boolean}>("/auth/login", {method:"POST",body:JSON.stringify({password})}),
  logout: () => request<{authenticated:boolean}>("/auth/logout", {method:"POST"}),
  async createDraft(): Promise<Submission> { return normalizeSubmission(await request<unknown>("/submissions/drafts",{method:"POST"})); },
  async saveDraft(id:string, data:FormData): Promise<Submission> {
    return normalizeSubmission(await request<unknown>(`/submissions/${encodeURIComponent(id)}/draft`,{method:"PUT",body:data}));
  },
  async reopen(id:string, mode:"replace"|"rerun"|"recover", reason:string): Promise<Submission> {
    return normalizeSubmission(await request<unknown>(`/submissions/${encodeURIComponent(id)}/reopen`,{method:"POST",body:JSON.stringify({mode,reason})}));
  },
  async verifyDraft(id:string): Promise<Submission> {
    return normalizeSubmission(await request<unknown>(`/submissions/${encodeURIComponent(id)}/verify`,{method:"POST"}));
  },
  resubmitReceipt: (token:string) => request<{child_submission_id:string;status:string;workflow_status?:string;processing_status:string;updated_at:string;run_events?:RunEvent[]}>(`/resubmit/${encodeURIComponent(token)}/receipt`),

  async documentTypes(): Promise<DocumentType[]> {
    const value = await request<unknown>("/doc-types");
    return normalizeDocumentTypes(value);
  },
  async submissions(filters: { status?: string; search?: string; latestOnly?: boolean } = {}): Promise<Submission[]> {
    const params = new URLSearchParams({limit:"200"});
    if (filters.status) params.set("status",filters.status);
    if (filters.search) params.set("search",filters.search);
    if (filters.latestOnly) params.set("latest_only","true");
    const rows: Submission[] = [];
    for (let offset=0;;offset+=200) {
      params.set("offset",String(offset));
      const value = await request<{items:unknown[];total:number}>(`/submissions?${params}`);
      rows.push(...value.items.map(row=>normalizeSubmission(row)));
      if (!value.items.length || rows.length>=value.total) break;
    }
    return rows;
  },
  async submission(id: string): Promise<Submission> {
    const value = await request<unknown>(`/submissions/${encodeURIComponent(id)}`);
    return normalizeSubmission(value, id, true);
  },
  async createResubmitLink(id: string, payload: { reviewer_name: string; expires_in_days?: number }): Promise<ResubmitLink> {
    const value = await request<unknown>(`/submissions/${encodeURIComponent(id)}/resubmit-link`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
    const link = normalizeResubmitLink(value);
    if (!link) throw new ApiError("The API returned an invalid resubmission link.", -1);
    return link;
  },
  async resubmitInfo(token: string): Promise<ResubmitInfo> {
    return normalizeResubmitInfo(await request<unknown>(`/resubmit/${encodeURIComponent(token)}`));
  },
  async submitResubmission(token: string, data: FormData): Promise<ResubmitResult> {
    return normalizeResubmitResult(await request<unknown>(`/resubmit/${encodeURIComponent(token)}?live=true`, {
      method: "POST",
      body: data,
    }));
  },
  async submissionDiff(id: string): Promise<SubmissionDiff> {
    return normalizeSubmissionDiff(await request<unknown>(`/submissions/${encodeURIComponent(id)}/diff`));
  },
  async checkGemini(): Promise<GeminiHealth> {
    return request<GeminiHealth>("/health/gemini", { method: "POST" });
  },
  async classifyBulk(data: FormData, msme: boolean): Promise<BulkResult> {
    return request<BulkResult>(`/ingestion/classify?msme=${msme}`, { method: "POST", body: data });
  },
  async createSubmission(data: FormData): Promise<Submission> {
    const value = await request<unknown>("/submissions?live=true", { method: "POST", body: data });
    return normalizeSubmission(value);
  },
  async feedback(id: string, payload: {check_code: string; reason: string; reviewer_name: string}) {
    const result = await request<unknown>(`/submissions/${encodeURIComponent(id)}/feedback`, {
      method: "POST", body: JSON.stringify(payload),
    });
    return normalizeSubmission(result, id, true);
  },
  async override(id: string, payload: OverridePayload): Promise<Submission> {
    const result = await request<unknown>(`/submissions/${encodeURIComponent(id)}/override`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
    if (result !== undefined) {
      if (!result || typeof result !== "object" || Array.isArray(result)) {
        throw new ApiError("Unexpected reviewer decision response shape.", -1);
      }
      const body = result as JsonRecord;
      const responseId = body.submission_id ?? body.id;
      if (responseId === undefined) {
        throw new ApiError("Reviewer decision response is missing the submission ID.", -1);
      }
      if (String(responseId) !== id) {
        throw new ApiError("Reviewer decision response refers to a different submission.", -1);
      }
      if (body.decision === undefined && body.status === undefined && body.overall_status === undefined) {
        throw new ApiError("Reviewer decision response is missing the applied decision.", -1);
      }
    }
    return api.submission(id);
  },
  documentFileUrl(docId: string): string {
    return `/api/documents/${encodeURIComponent(docId)}/file`;
  },
  async seedDemo(): Promise<DemoSeedResult> {
    return normalizeDemoSeed(await request<unknown>("/demo/seed", { method: "POST" }));
  },
  async aop(): Promise<AopResponse> {
    const value = await request<unknown>("/aop");
    return normalizeAop(value);
  },
  async proposeAop(payload: ProposeAopPayload): Promise<AopProposal> {
    return normalizeProposal(await request<unknown>("/aop/propose", {
      method: "POST",
      body: JSON.stringify(payload),
    }));
  },
  async aopProposals(status = "DRAFT"): Promise<AopProposal[]> {
    const value = await request<unknown>(`/aop/proposals?status=${encodeURIComponent(status)}`);
    return unwrapList<unknown>(value, ["proposals", "items", "results"]).map((item) => normalizeProposal(item));
  },
  async dryRunProposal(id: string, fallback?: AopProposal): Promise<AopProposal> {
    return normalizeProposal(await request<unknown>(`/aop/proposals/${encodeURIComponent(id)}/dry-run`, { method: "POST" }), fallback);
  },
  async mergeProposal(id: string, payload: MergeProposalPayload, fallback?: AopProposal): Promise<AopProposal> {
    return normalizeProposal(await request<unknown>(`/aop/proposals/${encodeURIComponent(id)}/merge`, {
      method: "POST",
      body: JSON.stringify(payload),
    }), fallback);
  },
  async discardProposal(id: string, payload: DiscardProposalPayload, fallback?: AopProposal): Promise<AopProposal> {
    return normalizeProposal(await request<unknown>(`/aop/proposals/${encodeURIComponent(id)}/discard`, {
      method: "POST",
      body: JSON.stringify(payload),
    }), fallback);
  },
};

export const defaultDocumentTypes: DocumentType[] = [
  { id: "coi", name: "Certificate of Incorporation", required: true },
  { id: "company_pan", name: "Company PAN Card", required: true },
  { id: "gst_cert", name: "GST Registration Certificate(s)", required: true, multiple: true },
  { id: "udyam_cert", name: "Udyam / MSME Certificate", required: false },
  { id: "msmed_declaration", name: "MSMED Declaration Letter", required: false },
  { id: "cbre_vendor_form", name: "Vendor Setup / Onboarding Form", required: true },
  { id: "signed_agreement", name: "Signed Agreement", required: true },
  { id: "cancelled_cheque", name: "Cancelled Cheque", required: true },
  { id: "bank_certificate", name: "Bank Certificate / Beneficiary Letter", required: true },
];

export function humanize(value?: string): string {
  if (!value) return "Unknown";
  return value.replace(/[_-]+/g, " ").replace(/\b\w/g, (letter) => letter.toUpperCase());
}

export function statusTone(value?: string): string {
  const status = (value ?? "").toLowerCase();
  if (/fail|reject|error|blocked/.test(status)) return "bad";
  if (/incomplete/.test(status)) return "warn";
  if (/pass|approved|complete|success|verified|clear|^sent$/.test(status)) return "good";
  if (/review|manual|override|warning|pending|running|process|incomplete/.test(status)) return "warn";
  return "neutral";
}

export type VendorCorrection = {url:string; review_pending?:boolean; required_slots:string[]; slot_reasons:Record<string,string[]>};
export type VendorSubmission = Submission & {correction?:VendorCorrection; next_step_reasons?:string[]; duplicate_matches?:{id:string;status:string}[]};
export const vendorApi = {
  correction: (id:string) => request<{url:string}>(`/vendor/submissions/${encodeURIComponent(id)}/correction`,{method:"POST"}),
  session: () => request<{ready:boolean}>("/vendor/session", {method:"POST"}),
  async createDraft(): Promise<Submission> {return normalizeSubmission(await request("/vendor/submissions/drafts",{method:"POST"}));},
  async saveDraft(id:string, data:FormData): Promise<Submission> {return normalizeSubmission(await request(`/vendor/submissions/${encodeURIComponent(id)}/draft`,{method:"PUT",body:data}));},
  async verifyDraft(id:string): Promise<Submission> {return normalizeSubmission(await request(`/vendor/submissions/${encodeURIComponent(id)}/verify`,{method:"POST"}));},
  async retry(id:string): Promise<Submission> {return normalizeSubmission(await request(`/vendor/submissions/${encodeURIComponent(id)}/retry`,{method:"POST"}));},
  async submission(id:string): Promise<VendorSubmission> {return normalizeSubmission(await request(`/vendor/submissions/${encodeURIComponent(id)}`)) as VendorSubmission;},
  async submissions(): Promise<Submission[]> {const result=await request<{items:unknown[]}>("/vendor/submissions");return result.items.map(row=>normalizeSubmission(row));},
  async documentTypes(): Promise<DocumentType[]> {return normalizeDocumentTypes(await request("/vendor/doc-types"));},
  classifyBulk(data:FormData, msme:boolean):Promise<BulkResult> {return request(`/vendor/ingestion/classify?msme=${msme}`,{method:"POST",body:data});},
};
