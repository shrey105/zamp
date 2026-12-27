import { useCallback, useEffect, useMemo, useState, type FormEvent, type ReactNode } from "react";
import {
  Activity, ArrowDownUp, ArrowLeft, ArrowRight, BadgeCheck, Building2, Check,
  CheckCircle2, ChevronDown, CircleHelp, Clock3, FileCheck2, FileText, Filter,
  History, LayoutDashboard, LoaderCircle, Menu, Plus, RefreshCw, Search, Shield,
  ShieldAlert, SlidersHorizontal, Upload, X,
} from "lucide-react";
import { Link, NavLink, Route, Routes, useNavigate, useParams, useSearchParams } from "react-router-dom";
import {
  api, defaultDocumentTypes, humanize, statusTone, type AuditEntry,
  type AopResponse, type CheckResult, type DocumentType, type Submission, type SubmissionDocument, type SubmissionMetadata,
} from "./api";

function getId(value: Submission): string {
  return String(value.id ?? value.submission_id ?? "");
}

function getName(value: Submission): string {
  return String(value.vendor_name ?? value.company_name ?? value.vendor_email ?? value.email ?? "Unnamed vendor");
}

function getChecks(value: Submission): CheckResult[] {
  const checks = value.checks ?? value.results ?? value.verification_results;
  return Array.isArray(checks) ? checks as CheckResult[] : [];
}

function getDocuments(value: Submission): SubmissionDocument[] {
  const docs = value.documents ?? value.files ?? value.document_metadata;
  if (Array.isArray(docs)) return docs.map((item, index) => {
    const doc = item as Record<string, unknown>;
    return {
      ...doc,
      id: String(doc.id ?? doc.doc_id ?? doc.document_id ?? index),
      name: String(doc.name ?? doc.doc_type ?? doc.slot ?? doc.filename ?? `Document ${index + 1}`),
    } as SubmissionDocument;
  });
  if (docs && typeof docs === "object") {
    return Object.entries(docs).flatMap(([key, item]) => {
      const items = Array.isArray(item) ? item : [item];
      return items.map((doc, index) => typeof doc === "string"
        ? { id: `${key}-${index}`, name: key, filename: doc }
        : { id: `${key}-${index}`, name: key, ...(doc as object) } as SubmissionDocument);
    });
  }
  return [];
}

function hasDocument(documents: SubmissionDocument[], type: DocumentType): boolean {
  return documents.some((document) => {
    const metadata = document as Record<string, unknown>;
    const keys = [document.id, document.name, metadata.document_type, metadata.document_type_id, metadata.type, metadata.key];
    return keys.some((value) => {
      const normalized = String(value ?? "").toLowerCase();
      return normalized === type.id.toLowerCase() || normalized === type.name.toLowerCase();
    });
  });
}

function getAudit(value: Submission): AuditEntry[] {
  const rows = value.audit_trail ?? value.audit ?? value.events;
  return Array.isArray(rows) ? rows as AuditEntry[] : [];
}

function dateLabel(value?: string): string {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.valueOf()) ? value : date.toLocaleString(undefined, {
    month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit",
  });
}

function Badge({ value }: { value?: string }) {
  const tone = statusTone(value);
  return <span className={`badge badge-${tone}`}><span className="badge-dot" />{humanize(value)}</span>;
}

function Loading({ label = "Loading…" }: { label?: string }) {
  return <div className="loading"><LoaderCircle className="spin" size={19} />{label}</div>;
}

function ErrorNotice({ message, retry }: { message: string; retry?: () => void }) {
  return <div className="notice notice-error" role="alert"><ShieldAlert size={18} /><span>{message}</span>{retry && <button className="text-button" onClick={retry}>Retry</button>}</div>;
}

function Empty({ title, body, action }: { title: string; body: string; action?: ReactNode }) {
  return <div className="empty-state"><span className="empty-icon"><FileCheck2 size={21} /></span><h3>{title}</h3><p>{body}</p>{action}</div>;
}

function App() {
  const [mobileOpen, setMobileOpen] = useState(false);
  return <div className="app-shell">
    <aside className={`sidebar ${mobileOpen ? "sidebar-open" : ""}`}>
      <Link to="/" className="brand" onClick={() => setMobileOpen(false)}>
        <span className="brand-symbol"><Shield size={19} /></span>
        <span><strong>Zamp</strong><small>VENDOR OPERATIONS</small></span>
      </Link>
      <div className="nav-caption">WORKSPACE</div>
      <nav className="main-nav">
        <NavLink end to="/" onClick={() => setMobileOpen(false)}><LayoutDashboard size={17} />Overview</NavLink>
        <NavLink to="/history" onClick={() => setMobileOpen(false)}><History size={17} />Submissions</NavLink>
        <NavLink to="/aop" onClick={() => setMobileOpen(false)}><SlidersHorizontal size={17} />AOP rules</NavLink>
      </nav>
      <div className="sidebar-bottom">
        <div className="support-card"><span className="support-icon"><CircleHelp size={15} /></span><div><b>Need a hand?</b><small>Contact operations support</small></div><ArrowRight size={14} /></div>
        <div className="user-chip"><span className="avatar">ZO</span><span><b>Zamp Operations</b><small>Verification team</small></span><ChevronDown size={15} /></div>
      </div>
    </aside>
    {mobileOpen && <button className="mobile-scrim" aria-label="Close navigation" onClick={() => setMobileOpen(false)} />}
    <div className="main-column">
      <header className="topbar">
        <button className="mobile-menu" aria-label="Open navigation" onClick={() => setMobileOpen(!mobileOpen)}><Menu size={19} /></button>
        <div className="breadcrumb"><span>Vendor operations</span><span className="crumb-slash">/</span><strong>Verification pipeline</strong></div>
        <div className="topbar-right"><span className="environment"><span />SYSTEM OPERATIONAL</span><span className="topbar-divider" /><span className="top-date">{new Date().toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" })}</span></div>
      </header>
      <main className="content">
        <Routes>
          <Route path="/" element={<Overview />} />
          <Route path="/submit" element={<SubmissionForm />} />
          <Route path="/submit/:id" element={<SubmissionForm />} />
          <Route path="/submissions/:id" element={<RunView />} />
          <Route path="/history" element={<HistoryPage />} />
          <Route path="/aop" element={<AopPage />} />
          <Route path="*" element={<Overview />} />
        </Routes>
      </main>
      <footer className="footer"><span>Zamp · Vendor Onboarding Verification</span><span>Secure verification workspace <Shield size={13} /></span></footer>
    </div>
  </div>;
}

function PageHeading({ eyebrow, title, description, action }: { eyebrow: string; title: string; description: string; action?: ReactNode }) {
  return <div className="page-heading"><div><div className="eyebrow">{eyebrow}</div><h1>{title}</h1><p>{description}</p></div>{action && <div className="heading-action">{action}</div>}</div>;
}

function Overview() {
  const [submissions, setSubmissions] = useState<Submission[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const load = useCallback(async () => {
    setLoading(true); setError("");
    try { setSubmissions(await api.submissions()); } catch (err) { setError((err as Error).message); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => { void load(); }, [load]);
  const stats = useMemo(() => ({
    total: submissions.length,
    active: submissions.filter((s) => /running|pending|process|review/i.test(String(s.status))).length,
    passed: submissions.filter((s) => /approved|complete|pass|verified/i.test(String(s.status))).length,
    attention: submissions.filter((s) => /fail|reject|manual|review/i.test(String(s.status))).length,
  }), [submissions]);
  return <>
    <PageHeading eyebrow="OVERVIEW · VENDOR VERIFICATION" title="Verification pipeline" description="Review vendor submissions, monitor checks, and keep onboarding moving." action={<Link className="button button-primary" to="/submit"><Plus size={17} />New submission</Link>} />
    {error && <ErrorNotice message={error} retry={() => void load()} />}
    <div className="stat-grid">
      <StatCard label="Total submissions" value={stats.total} icon={<FileText size={18} />} detail="All-time in workspace" />
      <StatCard label="In progress" value={stats.active} icon={<Activity size={18} />} detail="Currently being verified" tone="blue" />
      <StatCard label="Verified" value={stats.passed} icon={<BadgeCheck size={18} />} detail="Completed successfully" tone="green" />
      <StatCard label="Needs attention" value={stats.attention} icon={<ShieldAlert size={18} />} detail="Review or action required" tone="amber" />
    </div>
    <section className="panel">
      <div className="panel-heading"><div><h2>Recent submissions</h2><p>Latest activity across your vendor queue</p></div><Link className="quiet-link" to="/history">View all <ArrowRight size={14} /></Link></div>
      {loading ? <Loading label="Loading recent submissions…" /> : submissions.length ? <SubmissionTable rows={submissions.slice(0, 6)} /> :
        !error && <Empty title="Your queue is clear" body="Submit a vendor's documents to start a verification run." action={<Link to="/submit" className="button button-secondary"><Plus size={15} />Start a submission</Link>} />}
    </section>
    <div className="overview-bottom">
      <section className="panel pipeline-panel"><div className="panel-heading"><div><h2>Verification flow</h2><p>A consistent path from upload to decision</p></div><span className="soft-icon"><Activity size={17} /></span></div>
        <div className="flow-row">{[["01", "Collect", "Documents & details"], ["02", "Verify", "Automated check matrix"], ["03", "Resolve", "Review exceptions"], ["04", "Decide", "Audit-ready outcome"]].map(([num, label, sub], i) => <div className="flow-step" key={num}><span className="flow-num">{num}</span><strong>{label}</strong><small>{sub}</small>{i < 3 && <span className="flow-arrow"><ArrowRight size={14} /></span>}</div>)}</div>
      </section>
      <section className="panel compliance-card"><span className="compliance-icon"><Shield size={19} /></span><div><h3>Built for traceability</h3><p>Each verification run keeps its checks, evidence, overrides, and activity in one place.</p><Link to="/aop" className="quiet-link">View AOP rules <ArrowRight size={14} /></Link></div></section>
    </div>
  </>;
}

function StatCard({ label, value, icon, detail, tone = "violet" }: { label: string; value: number; icon: ReactNode; detail: string; tone?: string }) {
  return <div className="stat-card"><div className="stat-top"><span>{label}</span><span className={`stat-icon ${tone}`}>{icon}</span></div><strong>{value}</strong><small>{detail}</small></div>;
}

function SubmissionTable({ rows }: { rows: Submission[] }) {
  return <div className="table-wrap"><table><thead><tr><th>VENDOR</th><th>SUBMISSION ID</th><th>STATUS</th><th>SUBMITTED</th><th><span className="sr-only">Open</span></th></tr></thead><tbody>{rows.map((row, index) => {
    const id = getId(row) || String(index);
    return <tr key={id}><td><span className="vendor-cell"><span className="vendor-avatar"><Building2 size={16} /></span><span><b>{getName(row)}</b><small>{String(row.vendor_email ?? row.email ?? "Vendor submission")}</small></span></span></td><td className="mono">{id}</td><td><Badge value={row.status} /></td><td>{dateLabel(String(row.created_at ?? row.updated_at ?? ""))}</td><td><Link className="row-open" to={`/submissions/${encodeURIComponent(id)}`} aria-label={`Open ${getName(row)}`}><ArrowRight size={16} /></Link></td></tr>;
  })}</tbody></table></div>;
}

function HistoryPage() {
  const [submissions, setSubmissions] = useState<Submission[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState("all");
  const [availableStatuses, setAvailableStatuses] = useState<string[]>([]);
  const [seeding, setSeeding] = useState(false);
  const [seedMessage, setSeedMessage] = useState("");
  const [refresh, setRefresh] = useState(0);
  const load = useCallback(async () => {
    setLoading(true); setError("");
    try {
      const rows = await api.submissions({ status: status === "all" ? undefined : status, search: search.trim() || undefined });
      setSubmissions(rows);
      setAvailableStatuses((previous) => Array.from(new Set([...previous, ...rows.flatMap((row) => row.status ? [row.status] : [])])));
    } catch (err) { setSubmissions([]); setError((err as Error).message); }
    finally { setLoading(false); }
  }, [search, status]);
  useEffect(() => { void load(); }, [load, refresh]);
  const statuses = useMemo(() => Array.from(new Set([
    ...availableStatuses,
    ...(status === "all" ? [] : [status]),
  ])), [availableStatuses, status]);
  const filtered = submissions;
  const seed = async () => {
    setSeeding(true); setSeedMessage(""); setError("");
    try { await api.seedDemo(); setSeedMessage("Demo submissions added."); setRefresh((n) => n + 1); }
    catch (err) { setError((err as Error).message); }
    finally { setSeeding(false); }
  };
  return <>
    <PageHeading eyebrow="WORKSPACE · SUBMISSIONS" title="Submission history" description="Search, filter, and review every vendor verification run." action={<button className="button button-secondary" onClick={() => void seed()} disabled={seeding}>{seeding ? <LoaderCircle className="spin" size={16} /> : <RefreshCw size={15} />}{seeding ? "Seeding…" : "Seed demo data"}</button>} />
    {error && <ErrorNotice message={error} retry={() => setRefresh((n) => n + 1)} />}
    {seedMessage && <div className="notice notice-success"><CheckCircle2 size={17} />{seedMessage}</div>}
    <section className="panel">
      <div className="filter-bar"><label className="search-box"><Search size={17} /><input aria-label="Search submissions" placeholder="Search vendor or submission ID…" value={search} onChange={(e) => setSearch(e.target.value)} /><kbd>⌘ K</kbd></label><label className="select-box"><Filter size={15} /><select aria-label="Filter by status" value={status} onChange={(e) => setStatus(e.target.value)}><option value="all">All statuses</option>{statuses.map((s) => <option key={s} value={s}>{humanize(s)}</option>)}</select><ChevronDown size={14} /></label><button className="icon-button" title="Refresh" onClick={() => setRefresh((n) => n + 1)}><RefreshCw size={16} /></button><span className="result-count">{filtered.length} results</span></div>
      {error ? null : loading ? <Loading label="Loading submission history…" /> : filtered.length ? <SubmissionTable rows={filtered} /> : <Empty title={submissions.length ? "No matching submissions" : "No submissions yet"} body={submissions.length ? "Try a different search or status filter." : "Create a submission to see it appear here."} action={!submissions.length && <Link to="/submit" className="button button-primary"><Plus size={15} />New submission</Link>} />}
    </section>
  </>;
}

function SubmissionForm() {
  const { id } = useParams();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const resubmitId = id ?? searchParams.get("resubmit") ?? undefined;
  const [types, setTypes] = useState<DocumentType[]>(defaultDocumentTypes);
  const [typesError, setTypesError] = useState("");
  const [vendorName, setVendorName] = useState("");
  const [email, setEmail] = useState("");
  const [stateDeclared, setStateDeclared] = useState("");
  const [declaredMsme, setDeclaredMsme] = useState(false);
  const [files, setFiles] = useState<Record<string, File[]>>({});
  const [existing, setExisting] = useState<SubmissionDocument[]>([]);
  const [loading, setLoading] = useState(Boolean(resubmitId));
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");
  const [typeWarning, setTypeWarning] = useState(false);
  useEffect(() => {
    let alive = true;
    void api.documentTypes().then((result) => {
      if (!alive) return;
      if (result.length) { setTypes(result); setTypeWarning(false); }
      else { setTypeWarning(true); setTypesError("Using the standard document list because the API returned no document requirements."); }
    }).catch(() => { if (alive) { setTypeWarning(true); setTypesError("Using the standard document list because document requirements could not be loaded."); } });
    if (resubmitId) void api.submission(resubmitId).then((result) => {
      if (!alive) return;
      const metadataValue = result.metadata_json ?? result.metadata;
      let metadata: Record<string, unknown> | undefined;
      if (metadataValue && typeof metadataValue === "object") metadata = metadataValue as Record<string, unknown>;
      else if (typeof metadataValue === "string") {
        try { metadata = JSON.parse(metadataValue) as Record<string, unknown>; } catch { metadata = undefined; }
      }
      setVendorName(String(result.legal_name_declared ?? metadata?.legal_name_declared ?? result.vendor_name ?? result.company_name ?? ""));
      setEmail(String(result.contact_email ?? metadata?.contact_email ?? result.vendor_email ?? result.email ?? ""));
      setStateDeclared(String(result.state_declared ?? metadata?.state_declared ?? ""));
      setDeclaredMsme(Boolean(result.declared_msme ?? metadata?.declared_msme));
      setExisting(getDocuments(result));
    }).catch((err) => alive && setError((err as Error).message)).finally(() => alive && setLoading(false));
    return () => { alive = false; };
  }, [resubmitId]);
  const msmeTypes = types.filter((type) => type.id === "udyam_cert" || type.id === "msmed_declaration");
  const msmeDocsTouched = msmeTypes.some((type) => (files[type.id]?.length ?? 0) > 0 || hasDocument(existing, type));
  const requireMsmeDocuments = declaredMsme || msmeDocsTouched;
  const isRequired = (type: DocumentType) => type.required || (requireMsmeDocuments && (type.id === "udyam_cert" || type.id === "msmed_declaration"));
  const requiredCount = types.filter(isRequired).length;
  const completeCount = types.filter((type) => isRequired(type) && ((files[type.id]?.length ?? 0) > 0 || hasDocument(existing, type))).length;
  const submit = async (event: FormEvent) => {
    event.preventDefault(); setError("");
    const missing = types.filter((type) => isRequired(type) && !(files[type.id]?.length) && !hasDocument(existing, type));
    if (missing.length) { setError(`Please attach required documents: ${missing.map((d) => d.name).join(", ")}.`); return; }
    const data = new FormData();
    const metadata: SubmissionMetadata = {
      legal_name_declared: vendorName.trim(),
      contact_email: email.trim(),
      state_declared: stateDeclared,
      declared_msme: declaredMsme,
      ...(resubmitId ? { parent_submission_id: resubmitId } : {}),
    };
    data.append("metadata_json", JSON.stringify(metadata));
    for (const [typeId, selected] of Object.entries(files)) for (const file of selected) {
      data.append(typeId, file);
    }
    setSubmitting(true);
    try {
      const result = await api.createSubmission(data);
      const resultId = getId(result) || resubmitId;
      if (resultId) navigate(`/submissions/${encodeURIComponent(resultId)}`);
      else navigate("/history");
    } catch (err) { setError((err as Error).message); }
    finally { setSubmitting(false); }
  };
  if (loading) return <Loading label="Loading submission details…" />;
  return <>
    <div className="back-row"><button className="back-button" onClick={() => navigate(-1)}><ArrowLeft size={16} />Back</button></div>
    <PageHeading eyebrow={resubmitId ? "SUBMISSION · RESUBMIT" : "NEW VENDOR · SUBMISSION"} title={resubmitId ? "Update vendor documents" : "Start a verification run"} description={resubmitId ? "Replace or add requested files, then send the submission back for checks." : "Add vendor details and the required documents to begin onboarding verification."} />
    {error && <ErrorNotice message={error} />}
    {typeWarning && <div className="notice notice-warn"><CircleHelp size={17} />{typesError}</div>}
    <form className="form-layout" onSubmit={(e) => void submit(e)}>
      <div className="form-main">
        <section className="panel form-panel"><div className="form-section-heading"><span className="section-icon"><Building2 size={17} /></span><div><h2>Vendor details</h2><p>Use the registered company name and contact email.</p></div></div>
          <div className="input-grid"><label className="field"><span>Legal name declared <i>*</i></span><input required value={vendorName} onChange={(e) => setVendorName(e.target.value)} placeholder="e.g. Acme Services Pvt Ltd" /></label><label className="field"><span>Contact email <i>*</i></span><input type="email" required value={email} onChange={(e) => setEmail(e.target.value)} placeholder="name@company.com" /></label><label className="field"><span>State declared <i>*</i></span><input required value={stateDeclared} onChange={(e) => setStateDeclared(e.target.value)} placeholder="e.g. Maharashtra" /></label><label className="field field-check"><input type="checkbox" checked={declaredMsme} onChange={(e) => setDeclaredMsme(e.target.checked)} /><span>Vendor declares MSME registration</span></label></div>
        </section>
        <section className="panel form-panel"><div className="form-section-heading"><span className="section-icon"><Upload size={17} /></span><div><h2>Documents</h2><p>PDF, JPG or PNG · You can upload multiple files where specified.</p></div><span className="form-count">{completeCount}/{requiredCount} required</span></div>
          <div className="upload-list">{types.map((type) => <UploadRow key={type.id} type={type} required={isRequired(type)} files={files[type.id] ?? []} existing={existing.filter((doc) => hasDocument([doc], type))} onFiles={(next) => setFiles((old) => ({ ...old, [type.id]: next }))} />)}</div>
        </section>
        <div className="form-submit-row"><span><Shield size={14} />Files are sent securely to the verification service.</span><button className="button button-primary" disabled={submitting}>{submitting ? <LoaderCircle className="spin" size={16} /> : <ArrowRight size={16} />}{submitting ? "Submitting…" : resubmitId ? "Resubmit documents" : "Submit for verification"}</button></div>
      </div>
      <aside className="panel form-aside"><span className="aside-shield"><Shield size={20} /></span><h3>Before you submit</h3><p>Clear, current documents help the verification run finish faster. Company details should match across all submitted files.</p><div className="aside-rule" /><div className="aside-key"><span className="required-dot" /><span><b>Required document</b><small>Needed to start verification</small></span></div><div className="aside-key"><span className="optional-dot" /><span><b>Optional document</b><small>Include if it applies to your business</small></span></div><div className="secure-note"><Shield size={14} />Access-controlled verification</div></aside>
    </form>
  </>;
}

function UploadRow({ type, required, files, existing, onFiles }: { type: DocumentType; required: boolean; files: File[]; existing: SubmissionDocument[]; onFiles: (files: File[]) => void }) {
  const [dragging, setDragging] = useState(false);
  const [uploadError, setUploadError] = useState("");
  const inputId = `upload-${type.id}`;
  const selectFiles = (incoming: FileList | null) => {
    if (!incoming) return;
    const selected = Array.from(incoming);
    const accepted = selected.filter((file) => /\.(pdf|jpe?g|png)$/i.test(file.name));
    setUploadError(accepted.length !== selected.length ? "Only PDF, JPG, and PNG files are accepted." : "");
    if (accepted.length) onFiles(type.multiple ? [...files, ...accepted] : accepted.slice(-1));
  };
  return <div className={`upload-row ${dragging ? "upload-dragging" : ""}`} onDragOver={(e) => { e.preventDefault(); setDragging(true); }} onDragLeave={() => setDragging(false)} onDrop={(e) => { e.preventDefault(); setDragging(false); selectFiles(e.dataTransfer.files); }}>
    <span className="upload-doc-icon"><FileText size={17} /></span><div className="upload-info"><b>{type.name}</b><span>{type.description ?? (type.multiple ? "One or more files" : "One file")}</span>
      {existing.map((file) => <small key={file.id} className="existing-file"><Check size={12} />Current: {file.filename ?? file.name}</small>)}
      {files.map((file, i) => <small className="selected-file" key={`${file.name}-${i}`}><Check size={12} />{file.name}<button type="button" aria-label={`Remove ${file.name}`} onClick={() => onFiles(files.filter((_, index) => index !== i))}><X size={12} /></button></small>)}
      {uploadError && <small className="upload-error">{uploadError}</small>}
    </div><span className={`requirement ${required ? "requirement-required" : ""}`}>{required ? "REQUIRED" : "OPTIONAL"}</span><label htmlFor={inputId} className="upload-choose">{files.length ? "Replace" : existing.length ? "Add new" : "Choose file"}<input id={inputId} type="file" accept=".pdf,.jpg,.jpeg,.png" multiple={type.multiple} onChange={(e) => { selectFiles(e.target.files); e.currentTarget.value = ""; }} /></label>
  </div>;
}

function RunView() {
  const { id = "" } = useParams();
  const [submission, setSubmission] = useState<Submission | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [selectedDoc, setSelectedDoc] = useState<SubmissionDocument | null>(null);
  const [overrideOpen, setOverrideOpen] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [refreshKey, setRefreshKey] = useState(0);
  const load = useCallback(async (quiet = false) => {
    if (!quiet) setLoading(true);
    setError("");
    try { setSubmission(await api.submission(id)); }
    catch (err) { setError((err as Error).message); }
    finally { setLoading(false); setRefreshing(false); }
  }, [id]);
  useEffect(() => { void load(); }, [load, refreshKey]);
  useEffect(() => {
    const timer = window.setInterval(() => { void load(true); }, 12000);
    return () => window.clearInterval(timer);
  }, [load]);
  if (loading) return <Loading label="Loading verification run…" />;
  const docs = submission ? getDocuments(submission) : [];
  const checks = submission ? getChecks(submission) : [];
  const audit = submission ? getAudit(submission) : [];
  const refresh = () => { setRefreshing(true); setRefreshKey((n) => n + 1); };
  return <>
    <div className="back-row"><Link to="/history" className="back-button"><ArrowLeft size={16} />Submission history</Link><button className="icon-button" title="Refresh run" onClick={refresh}>{refreshing ? <LoaderCircle className="spin" size={16} /> : <RefreshCw size={16} />}</button></div>
    {error && <ErrorNotice message={error} retry={refresh} />}
    {!submission ? <Empty title="Submission unavailable" body="The requested verification run could not be loaded." action={<Link to="/history" className="button button-secondary">Back to history</Link>} /> : <>
      <div className="run-heading"><div><div className="eyebrow">LIVE VERIFICATION RUN</div><h1>{getName(submission)}</h1><p><span className="mono">#{getId(submission) || id}</span><span className="dot-separator">·</span>Started {dateLabel(String(submission.created_at ?? ""))}</p></div><div className="run-heading-actions"><Badge value={submission.status} /><button className="button button-secondary" onClick={() => setOverrideOpen(true)}><ArrowDownUp size={15} />Reviewer decision</button><Link className="button button-secondary" to={`/submit/${encodeURIComponent(id)}`}><RefreshCw size={15} />Resubmit</Link></div></div>
      <div className="run-progress"><div className="run-progress-top"><span><Activity size={16} />Verification checks</span><b>{checks.filter((check) => /pass|complete|success|verified|fail|reject/i.test(check.status)).length} <small>of {checks.length} completed</small></b></div><div className="progress-track"><span style={{ width: `${checks.length ? Math.round(checks.filter((c) => /pass|complete|success|verified|fail|reject/i.test(c.status)).length / checks.length * 100) : 0}%` }} /></div></div>
      <div className="run-grid"><section className="panel check-panel"><div className="panel-heading"><div><h2>Verification check matrix</h2><p>Evidence-based checks for this vendor</p></div><span className="live-pill"><i />LIVE</span></div>
          {checks.length ? <div className="check-list">{checks.map((check, index) => <div className="check-row" key={check.id ?? `${check.name}-${index}`}><span className={`check-status ${statusTone(check.status)}`}>{/pass|approved|complete|success|verified/i.test(check.status) ? <Check size={15} /> : /fail|reject/i.test(check.status) ? <X size={15} /> : <Clock3 size={15} />}</span><div className="check-main"><b>{check.name ?? humanize(check.id)}</b><span>{check.message ?? check.details ?? "Check result available for review."}</span>{check.severity && <small className="check-severity">Severity: {humanize(check.severity)}</small>}{check.evidence && <details className="check-evidence"><summary>Evidence</summary><pre>{JSON.stringify(check.evidence, null, 2)}</pre></details>}</div>{check.confidence !== undefined && <span className="confidence">{Math.round(Number(check.confidence) <= 1 ? Number(check.confidence) * 100 : Number(check.confidence))}% <small>confidence</small></span>}<Badge value={check.status} /></div>)}</div> : <Empty title="Checks are starting" body="Check results will appear here as the run progresses." />}
        </section>
        <section className="panel documents-panel"><div className="panel-heading"><div><h2>Submitted documents</h2><p>Select a document to preview</p></div><span className="count-pill">{docs.length}</span></div>{docs.length ? <div className="run-doc-list">{docs.map((doc, index) => <button className={`run-doc ${selectedDoc?.id === doc.id ? "run-doc-active" : ""}`} key={doc.id ?? index} onClick={() => setSelectedDoc(doc)}><span className="run-doc-icon"><FileText size={16} /></span><span><b>{doc.filename ?? doc.name}</b><small>{doc.content_type ?? "Submitted document"}</small></span><ArrowRight size={14} /></button>)}</div> : <p className="muted-copy">No document metadata returned for this run.</p>}</section>
      </div>
      <div className="run-lower"><section className="panel preview-panel"><div className="panel-heading"><div><h2>Document preview</h2><p>{selectedDoc ? selectedDoc.filename ?? selectedDoc.name : "Select a document above to inspect its evidence"}</p></div>{selectedDoc && <a className="quiet-link" href={api.documentFileUrl(selectedDoc.id)} target="_blank" rel="noreferrer">Open file <ArrowRight size={14} /></a>}</div><DocumentPreview doc={selectedDoc} /></section>
        <section className="panel audit-panel"><div className="panel-heading"><div><h2>Audit trail</h2><p>Activity recorded for this submission</p></div><History size={17} className="heading-muted-icon" /></div>{audit.length ? <div className="audit-list">{audit.map((entry, index) => <div className="audit-entry" key={entry.id ?? index}><span className="audit-dot" /><div><b>{entry.action ?? "Submission event"}</b><p>{entry.details ?? entry.actor ?? "Verification pipeline activity"}</p><small>{entry.actor ? `${entry.actor} · ` : ""}{dateLabel(String(entry.timestamp ?? entry.created_at ?? ""))}</small></div></div>)}</div> : <p className="muted-copy">Audit events will appear as the submission progresses.</p>}</section></div>
      {overrideOpen && <OverrideDialog submissionId={id} onClose={() => setOverrideOpen(false)} onUpdated={(next) => { setSubmission(next); setOverrideOpen(false); }} />}
    </>}
  </>;
}

function DocumentPreview({ doc }: { doc: SubmissionDocument | null }) {
  if (!doc) return <div className="preview-empty"><FileText size={26} /><span>Choose a submitted document to preview it here.</span></div>;
  const url = api.documentFileUrl(doc.id);
  const isImage = /image\/|\.png|\.jpe?g/i.test(`${doc.content_type ?? ""} ${doc.filename ?? ""}`);
  return isImage ? <div className="image-preview"><img src={url} alt={doc.filename ?? doc.name} /></div> : <iframe className="document-frame" src={url} title={`Preview of ${doc.filename ?? doc.name}`} />;
}

function OverrideDialog({ submissionId, onClose, onUpdated }: { submissionId: string; onClose: () => void; onUpdated: (submission: Submission) => void }) {
  const [decision, setDecision] = useState<"APPROVED" | "REJECTED" | "PENDING_RESUBMIT">("APPROVED");
  const [reviewerName, setReviewerName] = useState("Zamp Operations");
  const [reason, setReason] = useState("");
  const [saveAlias, setSaveAlias] = useState(false);
  const [aliasLegalName, setAliasLegalName] = useState("");
  const [aliasBankHolder, setAliasBankHolder] = useState("");
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const save = async (e: FormEvent) => {
    e.preventDefault();
    if (!reviewerName.trim()) { setError("Enter the reviewer name."); return; }
    if (!reason.trim()) { setError("Add a reason to preserve the audit trail."); return; }
    if (saveAlias && !aliasLegalName.trim() && !aliasBankHolder.trim()) {
      setError("Enter at least one alias to save to AOP.");
      return;
    }
    setSaving(true); setError("");
    try {
      onUpdated(await api.override(submissionId, {
        decision,
        reviewer_name: reviewerName.trim(),
        reason: reason.trim(),
        save_alias_to_aop: saveAlias,
        ...(saveAlias && aliasLegalName.trim() ? { alias_legal_name: aliasLegalName.trim() } : {}),
        ...(saveAlias && aliasBankHolder.trim() ? { alias_bank_holder: aliasBankHolder.trim() } : {}),
      }));
    }
    catch (err) { setError((err as Error).message); }
    finally { setSaving(false); }
  };
  return <div className="modal-backdrop" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}><form className="modal" onSubmit={(e) => void save(e)}><div className="modal-title"><span className="section-icon"><ArrowDownUp size={17} /></span><div><h2>Record reviewer decision</h2><p>Submission #{submissionId}</p></div><button type="button" className="icon-button" aria-label="Close" onClick={onClose}><X size={17} /></button></div><div className="notice notice-warn"><ShieldAlert size={17} />This decision applies to the submission and will be recorded in its audit trail.</div><label className="field"><span>Decision</span><select value={decision} onChange={(e) => setDecision(e.target.value as typeof decision)}><option value="APPROVED">Approved</option><option value="REJECTED">Rejected</option><option value="PENDING_RESUBMIT">Pending resubmission</option></select></label><label className="field"><span>Reviewer name <i>*</i></span><input required value={reviewerName} onChange={(e) => setReviewerName(e.target.value)} /></label><label className="field"><span>Reason <i>*</i></span><textarea rows={3} required value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Explain why this reviewer decision is needed…" /></label><label className="field field-check"><input type="checkbox" checked={saveAlias} onChange={(e) => setSaveAlias(e.target.checked)} /><span>Save verified aliases to AOP</span></label>{saveAlias && <><label className="field"><span>Alias legal name</span><input value={aliasLegalName} onChange={(e) => setAliasLegalName(e.target.value)} /></label><label className="field"><span>Alias bank holder</span><input value={aliasBankHolder} onChange={(e) => setAliasBankHolder(e.target.value)} /></label></>}{error && <ErrorNotice message={error} />}<div className="modal-actions"><button type="button" className="button button-secondary" onClick={onClose}>Cancel</button><button className="button button-primary" disabled={saving}>{saving ? <LoaderCircle className="spin" size={15} /> : <Check size={15} />}{saving ? "Saving…" : "Record decision"}</button></div></form></div>;
}

function AopPage() {
  const [policy, setPolicy] = useState<AopResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const load = useCallback(async () => {
    setLoading(true); setError("");
    try { setPolicy(await api.aop()); } catch (err) { setPolicy(null); setError((err as Error).message); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => { void load(); }, [load]);
  const active = policy?.active;
  const rules = active?.rules ?? [];
  const aliasGroups = [
    { name: "Legal-name aliases", values: active?.aliases?.legal_names ?? [] },
    { name: "Bank-holder aliases", values: active?.aliases?.bank_holders ?? [] },
  ];
  return <>
    <PageHeading eyebrow="POLICY · VERIFICATION CONFIGURATION" title="AOP viewer" description="Review the active alias policy and its version history." action={<button className="button button-secondary" onClick={() => void load()}><RefreshCw size={15} />Refresh policy</button>} />
    {error && <ErrorNotice message={error} retry={() => void load()} />}
    {active && <div className="aop-banner"><span className="aop-banner-icon"><Shield size={20} /></span><div><b>{String(active.name ?? active.title ?? "Active operating policy")}</b><p>Version {String(active.version ?? active.id ?? "current")}{active.effective_at || active.created_at ? ` · Effective ${dateLabel(String(active.effective_at ?? active.created_at))}` : ""}{active.created_by ? ` · Updated by ${String(active.created_by)}` : ""}{active.change_reason ? ` · ${active.change_reason}` : ""}</p></div><span className="policy-readonly"><span />ACTIVE</span></div>}
    <section className="panel aop-panel"><div className="panel-heading"><div><h2>Active AOP aliases</h2><p>Approved names used during vendor identity matching</p></div><span className="soft-icon"><SlidersHorizontal size={17} /></span></div>
      {loading ? <Loading label="Loading AOP policy…" /> : error ? null : <div className="aop-alias-grid">{aliasGroups.map((group) => <section className="aop-alias-group" key={group.name}><div className="aop-alias-heading"><b>{group.name}</b><span>{group.values.length}</span></div>{group.values.length ? <ul>{group.values.map((alias) => <li key={alias}>{alias}</li>)}</ul> : <p>No aliases configured.</p>}</section>)}</div>}
    </section>
    {!loading && !error && rules.length > 0 && <section className="panel aop-history-panel"><div className="panel-heading"><div><h2>Policy rules</h2><p>{rules.length} {rules.length === 1 ? "rule" : "rules"} configured</p></div></div><div className="aop-list">{rules.map((rule, index) => <article className="aop-row" key={rule.id ?? index}><span className="aop-index">{String(index + 1).padStart(2, "0")}</span><div className="aop-rule"><b>{rule.name ?? rule.check ?? humanize(rule.id)}</b><p>{rule.description ?? "Rule provided by the active policy."}</p></div></article>)}</div></section>}
    {!loading && !error && policy && <section className="panel aop-history-panel"><div className="panel-heading"><div><h2>AOP version history</h2><p>{policy.history.length} previous {policy.history.length === 1 ? "version" : "versions"}</p></div><History size={17} className="heading-muted-icon" /></div>
      {policy.history.length ? <div className="aop-list">{policy.history.map((version, index) => <article className="aop-row" key={version.id ?? version.version ?? index}><span className="aop-index">{String(index + 1).padStart(2, "0")}</span><div className="aop-rule"><b>{String(version.name ?? `AOP version ${version.version ?? version.id ?? "—"}`)}</b><p>Version {String(version.version ?? version.id ?? "—")}{version.created_at || version.effective_at ? ` · ${dateLabel(String(version.created_at ?? version.effective_at))}` : ""}{version.created_by ? ` · ${String(version.created_by)}` : ""}</p>{version.change_reason && <p>{String(version.change_reason)}</p>}{version.aliases && <details className="aop-version-details"><summary>View alias snapshot</summary><span>Legal: {version.aliases.legal_names?.join(", ") || "None"}</span><span>Bank holders: {version.aliases.bank_holders?.join(", ") || "None"}</span></details>}</div><span className="count-pill">{(version.aliases?.legal_names?.length ?? 0) + (version.aliases?.bank_holders?.length ?? 0)} aliases</span></article>)}</div> : <Empty title="No previous versions" body="The API returned no earlier AOP versions." />}
    </section>}
    <div className="aop-footnote"><CircleHelp size={16} /><span>Policy updates are managed in the verification service. This viewer displays the current API response.</span></div>
  </>;
}

export default App;
