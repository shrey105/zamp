import VendorGuide from "./VendorGuide";
import RiskAssessment from "./RiskAssessment";
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent, type ReactNode } from "react";
import {
  Activity, ArrowDownUp, ArrowLeft, ArrowRight, ArrowUpRight, BadgeCheck, Building2, Check, Copy,
  CheckCircle2, ChevronDown, CircleHelp, Clock3, FileCheck2, FileText, Filter,
  History, LayoutDashboard, LoaderCircle, LockKeyhole, Menu, Plus, RefreshCw, Search, Shield,
  ShieldAlert, SlidersHorizontal, Upload, X,
} from "lucide-react";
import { Link, NavLink, Navigate, Route, Routes, useLocation, useNavigate, useParams, useSearchParams } from "react-router-dom";
import {
  ApiError, ContactEmailError, api, vendorApi, defaultDocumentTypes, humanize, statusTone, type AuditEntry,
  type AopProposal, type AopResponse, type CheckResult, type DocumentType, type ResubmitInfo, type ResubmitLink, type ResubmitResult,
  type Submission, type SubmissionDiff, type SubmissionDocument, type SubmissionMetadata, type BulkSuggestion, type GeminiHealth, type VendorSubmission, type RunEvent,
} from "./api";

function getId(value: Submission): string {
  return String(value.id ?? value.submission_id ?? "");
}

function getName(value: Submission): string {
  return String(value.vendor_name || value.company_name || value.vendor_email || value.email || "Unnamed vendor");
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
    const keys = [document.id, document.name, metadata.document_type, metadata.document_type_id, metadata.type, metadata.key, metadata.slot];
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

function classifyResubmitError(error: unknown): "expired" | "used" | "unavailable" | null {
  const message = (error instanceof Error ? error.message : String(error)).toLowerCase();
  const status = error instanceof ApiError ? error.status : 0;
  if (message.includes("expir")) return "expired";
  if (message.includes("used") || message.includes("revoked")) return "used";
  if (status === 404 || status === 410) return "unavailable";
  return null;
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

const vendorStatus:Record<string,{label:string; description:string; tone:string}> = {
  draft:{label:"Draft",description:"Your documents are saved. Finish your application when ready.",tone:"neutral"},
  processing:{label:"Processing",description:"We are checking the information you provided. You can leave this page and come back later.",tone:"warn"},
  approved:{label:"Approved",description:"Your documents passed verification. No action is needed from you.",tone:"good"},
  rejected:{label:"Not approved",description:"Some information could not be verified. Follow the next steps below.",tone:"bad"},
  correction_submitted:{label:"Correction submitted", description:"This earlier attempt was updated. Open the latest attempt for the current result.",tone:"neutral"},
  pending_resubmit:{label:"Action required",description:"Please provide the requested documents to continue.",tone:"warn"},
  incomplete:{label:"Documents missing",description:"Your application is missing required documents.",tone:"warn"},
  needs_review:{label:"Under review",description:"The onboarding team needs to review your application. We will show any requested corrections here.",tone:"warn"},
  duplicate_candidate:{label:"Under review",description:"These details may already be registered. Continue an existing application if available, or contact the onboarding team.",tone:"warn"},
  processing_failed:{label:"Verification interrupted",description:"Your files are saved. You can retry the check without uploading them again.",tone:"warn"},
};
function vendorState(status?:string, processing?:unknown) {
  if(processing==="technical_failure"||processing==="interrupted") return vendorStatus.processing_failed;
  return vendorStatus[status??""]??{label:humanize(status),description:"Check back for updates.",tone:"neutral"};
}
function VendorBadge({row}:{row:Submission}) {
  const state=vendorState(row.workflow_status??row.status,row.processing_status);
  return <span className={`badge badge-${state.tone}`}><span className="badge-dot"/>{state.label}</span>;
}
type DraftGuard = {current: (() => Promise<boolean>) | null};

function VendorWorkspace() {
  const draftGuard = useRef<DraftGuard["current"]>(null);
  const navigate = useNavigate();
  const leaveDraft = async (event: React.MouseEvent<HTMLAnchorElement>) => {
    if (!draftGuard.current || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    const destination = event.currentTarget.pathname;
    if (await draftGuard.current()) navigate(destination);
  };
  const [ready,setReady]=useState(false),[error,setError]=useState("");
  const pending=useRef<ReturnType<typeof vendorApi.session>|null>(null);
  useEffect(()=>{let active=true;pending.current??=vendorApi.session();void pending.current.then(()=>{if(active)setReady(true);}).catch(e=>{if(active)setError(e.message);});return()=>{active=false;}},[]);
  return <div className="vendor-shell">
     <header className="vendor-nav"><div className="vendor-nav-inner"><Link className="brand" onClick={leaveDraft} to="/vendor"><span className="brand-symbol"><Shield size={21}/></span><span><strong>Zamp</strong><small>VENDOR PORTAL</small></span></Link><nav><NavLink end onClick={leaveDraft} to="/vendor">My submissions</NavLink><NavLink onClick={leaveDraft} to="/vendor/risk">Risk assessment</NavLink><Link to="/reviewer" onClick={leaveDraft} className="reviewer-entry"><LockKeyhole size={15}/>Reviewer sign in</Link></nav></div></header>
     <main className="vendor-content">{error?<ErrorNotice message={error} retry={()=>window.location.reload()}/>:!ready?<Loading label="Opening your portal…"/>:<Routes>
       <Route path="/vendor" element={<VendorHistory/>}/>
       <Route path="/vendor/risk/*" element={<RiskAssessment/>}/>
       <Route path="/vendor/submit" element={<NewDraft vendor/>}/>
       <Route path="/vendor/submit/:id" element={<DraftRoute vendor guard={draftGuard}/>}/>
       <Route path="/vendor/submissions/:id" element={<VendorRunRoute/>}/>
       <Route path="*" element={<Navigate to="/vendor" replace/>}/>
     </Routes>}</main>
     <footer className="vendor-bottom">Zamp · Vendor onboarding <span>Demo portal · Access is saved in this browser</span></footer>
  </div>;
}
function VendorHistory() {
  const [rows,setRows]=useState<Submission[]|null>(null),[error,setError]=useState("");
  const [all,setAll]=useState(false);
  const load=useCallback(async()=>{try{setRows(await vendorApi.submissions());setError("");}catch(e){setError((e as Error).message);}},[]);
  useEffect(()=>{void load();const timer=window.setInterval(load,3000);return()=>window.clearInterval(timer);},[load]);
  const current=(rows??[]).filter(r=>r.is_latest!==false), shown=all?(rows??[]):current;
  const href=(row:Submission)=>`/vendor/${row.status==="draft"&&!row.parent_submission_id?"submit":"submissions"}/${encodeURIComponent(row.id)}`;
  return <>
    <div className="vendor-welcome"><div><h1>My submissions</h1><p>Start a new application or check the progress of an existing one.</p></div><Link className="button button-primary" to="/vendor/submit"><Plus size={18}/>New application</Link></div>
    {error&&<ErrorNotice message={error} retry={()=>void load()}/>}
    <VendorGuide page="onboarding"/>
    {rows&&rows.length>0&&<div className="vendor-summary">{[["pending_resubmit","Action required"],["processing","Processing"],["approved","Approved"],["needs_review","Under review"],["rejected","Not approved"]].map(([status,label])=>
      <div key={status} data-status={status}><strong>{current.filter(r=>vendorState(r.workflow_status??r.status,r.processing_status).label===label).length}</strong><span>{label}</span></div>)}</div>}
    <section className="panel vendor-history"><div className="vendor-panel-title"><h2>Application history</h2><label className="field-check"><input type="checkbox" checked={all} onChange={e=>setAll(e.target.checked)}/>Show previous attempts</label></div>
    {!rows?<Loading/>:shown.length?shown.map(row=><Link key={row.id} className="vendor-history-row" to={href(row)}><span className="vendor-file-icon"><FileText size={22}/></span><div><b>{getName(row)==="Unnamed vendor"?"Vendor application":getName(row)}</b><small>{dateLabel(row.updated_at??row.created_at)} · {row.id.slice(0,8)}{row.is_latest===false?" · Previous run":""}</small></div><VendorBadge row={row}/><span className="vendor-row-action">{row.status==="draft"&&!row.parent_submission_id?"Continue":row.workflow_status==="pending_resubmit"?"Correct documents":"View"} <ArrowRight size={15}/></span></Link>):<Empty title="Start your first application" body="Have your company registration, tax documents, completed vendor form and banking documents ready." action={<Link to="/vendor/submit" className="button button-primary">Start application <ArrowRight size={16}/></Link>}/>}
    </section>
  </>;
}
const stages = [
  {keys:["accepted"], label:"Documents received",description:"Store your files with your application."},
  {keys:["reuse","extraction","extraction_retry"],label:"Reading documents",description:"Read company and bank details from your files."},
  {keys:["rule_matrix"],label:"Checking information",description:"Compare details across the submitted documents."},
  {keys:["exception_resolution"],label:"Preparing result",description:"Identify any corrections or review needed."},
  {keys:["vendor_communication"],label:"Preparing next steps",description:"Record the outcome and any document requests."},
];
function VendorStages({events,status}:{events:RunEvent[];status?:string}) {
  return <section className="panel vendor-stages" aria-label="Live verification progress"><div className="vendor-panel-title"><h2>Verification progress</h2>{status==="processing"||events.some(e=>e.status==="running")?<span className="vendor-live"><span/>Live</span>:null}</div>
  <ol>{stages.map((stage,i)=>{
    const found=events.filter(e=>stage.keys.includes(e.stage));
    const last=found[found.length-1];const later=events.some(e=>stages.slice(i+1).some(s=>s.keys.includes(e.stage)));
    // Multiple documents share one stage: completion is only known when a later stage starts.
    const active=found.some(e=>e.status==="running")||(i===1&&!!last&&!later&&status==="processing");
    const failed=!active&&found.some(e=>e.status==="failed");
    const skipped=!last && (status==="duplicate_candidate" || status==="processing_failed");
    const state=active?"active":failed?"failed":last?"done":"waiting";
    return <li key={stage.label} className={`vendor-stage ${state}`}><span className="vendor-stage-icon">{state==="done"?<Check size={18}/>:state==="active"?<LoaderCircle className="spin" size={18}/>:state==="failed"?<ShieldAlert size={18}/>:<span>{i+1}</span>}</span><div><b>{stage.label}</b><small>{stage.description}</small></div><span className="vendor-stage-status">{active?"In progress":failed?"Issue encountered":last?"Completed":skipped?"Not run":"Not started"}</span></li>;
  })}</ol></section>;
}
function VendorCorrections({id,request}: {id:string;request:NonNullable<VendorSubmission["correction"]>}) {
  const navigate=useNavigate();
  const [files,setFiles]=useState<Record<string,File[]>>({});
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState("");
  const sending=useRef(false);
  const submit=async(event:FormEvent)=>{
    event.preventDefault();
    if(sending.current)return;
    const data=new FormData();
    for(const slot of request.required_slots) {
      if(!files[slot]?.length){setError("Choose a replacement for every requested document.");return;}
      files[slot].forEach(file=>data.append(slot,file));
    }
    sending.current=true;setBusy(true);setError("");
    try {
      const url=request.url || (await vendorApi.correction(id)).url;
      const token=url.split("/").pop()!;
      const next=await api.submitResubmission(token,data);
      navigate(`/vendor/submissions/${encodeURIComponent(next.child_submission_id)}`);
    } catch(e) {setError((e as Error).message);sending.current=false;setBusy(false);}
  };
  return <form id="corrections" className="panel vendor-corrections" onSubmit={submit}>
    <div className="vendor-panel-title"><h2>Documents to correct</h2><span>{request.required_slots.length} requested</span></div>
    {request.review_pending&&<p>The onboarding team also needs to confirm some details. You can correct the documents below now. Any remaining discrepancies will still require review.</p>}
    {request.required_slots.map(slot=>{
      const name=defaultDocumentTypes.find(d=>d.id===slot)?.name??humanize(slot);
      return <div key={slot} className="vendor-correction-row"><FileText size={20}/><div>
        <b>{name}</b>
        <ul>{request.slot_reasons[slot]?.map((reason,i)=><li key={i}>{reason}</li>)}</ul>
        <label className="upload-choose">{files[slot]?.length?"Change file":"Choose file"}
          <input type="file" aria-label={name} name={slot} disabled={busy} accept=".pdf,.jpg,.jpeg,.png" multiple={slot==="gst_cert"}
            onChange={e=>{const chosen=Array.from(e.target.files??[]);setFiles(old=>({...old,[slot]:chosen}));setError("");}}/>
        </label>
        {files[slot]?.map((file,i)=><small key={i}>Ready to upload · {file.name}</small>)}
      </div></div>;
    })}
    <div className="correction-submit"><p>Only the selected documents will be uploaded. We’ll keep the other files and check the updated application.</p>
      {error&&<p className="field-error" role="alert">{error}</p>}
      <button className="button button-primary" disabled={busy}>{busy?"Uploading…":"Submit corrected documents"}</button>
    </div>
  </form>;
}

function VendorRunRoute(){const {id}=useParams();return <VendorRun key={id}/>;}
function VendorRun() {
  const {id=""}=useParams();const navigate=useNavigate();
  const [row,setRow]=useState<VendorSubmission|null>(null),[error,setError]=useState(""),[retrying,setRetrying]=useState(false);
  useEffect(()=>{let alive=true;const poll=async()=>{try{const next=await vendorApi.submission(id);if(!alive)return;setRow(next);setError("");}catch(e){if(alive)setError((e as Error).message);}};void poll();const t=window.setInterval(poll,2000);return()=>{alive=false;window.clearInterval(t);}},[id]);
  const retry=async()=>{setRetrying(true);try{const next=await vendorApi.retry(id);navigate(`/vendor/submissions/${next.id}`);}catch(e){setError((e as Error).message);}finally{setRetrying(false);}};
  if(!row)return error?<ErrorNotice message={error}/>:<Loading/>;
  const state=vendorState(row.workflow_status??row.status,row.processing_status), correction=row.correction;
  const technical=row.processing_status==="technical_failure"||row.processing_status==="interrupted";
  return <><Link className="back-button" to="/vendor"><ArrowLeft size={16}/>My submissions</Link><div className="vendor-welcome"><div><h1>{getName(row)==="Unnamed vendor"?"Your application":getName(row)}</h1><p>Reference {id.slice(0,8)} · Updated {dateLabel(row.updated_at)}</p></div></div>
  {error&&<ErrorNotice message={error}/>}
  <section className={`vendor-outcome ${state.tone}`}><span className="vendor-outcome-icon">{state.tone==="good"?<BadgeCheck size={31}/>:row.status==="processing"?<LoaderCircle className="spin" size={28}/>:<CircleHelp size={28}/>}</span><div><h2>{state.label}</h2><p>{row.status==="draft"&&row.parent_submission_id?"The onboarding team is preparing an update for this application.":state.description}</p>
    {row.is_latest===false&&row.latest_submission_id&&<Link className="button button-primary" to={`/vendor/submissions/${row.latest_submission_id}`}>View latest run <ArrowRight size={15}/></Link>}
    {row.status==="draft"&&!row.parent_submission_id&&<Link className="button button-primary" to={`/vendor/submit/${id}`}>Continue application <ArrowRight size={15}/></Link>}
    {row.is_latest!==false&&technical&&row.status!=="approved"&&<button className="button button-primary" disabled={retrying} onClick={()=>void retry()}>{retrying?"Retrying…":"Retry verification"} <RefreshCw size={15}/></button>}
    {row.duplicate_matches?.map(match=><Link key={match.id} className="button button-secondary" to={`/vendor/${match.status==="draft"?"submit":"submissions"}/${match.id}`}>Open existing application <ArrowRight size={15}/></Link>)}</div></section>
    {!correction&&row.is_latest!==false&&!technical&&["rejected","needs_review","pending_resubmit","incomplete"].includes(row.status??"")&&<section className="panel vendor-corrections"><div className="vendor-panel-title"><h2>What happens next?</h2></div>{!!row.next_step_reasons?.length&&<ul className="vendor-reason-list">{row.next_step_reasons.map(reason=><li key={reason}>{reason}</li>)}</ul>}<p>The onboarding team will review the outcome. Check this page for document requests or contact your onboarding representative.</p></section>}
    {correction&&row.is_latest!==false&&<VendorCorrections key={id} id={id} request={correction}/>}
    <VendorStages events={row.run_events??[]} status={row.status}/>
    <section className="panel vendor-files"><div className="vendor-panel-title"><h2>Documents on file</h2><span>{row.documents?.length??0} files</span></div>{row.documents?.map(doc=><div key={doc.id}><FileText size={17}/><span>{doc.filename??doc.name}</span>
        <small>{correction?.required_slots.includes(String(doc.slot))?"Correction required":doc.status==="passed"?"Passed":correction?"Retained":"On file"}</small></div>)}{!row.documents?.length&&<p>No documents uploaded yet.</p>}</section>
  </>;
}

function App() {
  const location = useLocation();
  if (location.pathname.startsWith("/resubmit/")) return <Routes><Route path="/resubmit/:token" element={<ResubmitPortal />} /></Routes>;
  if (location.pathname === "/") return <Navigate to="/vendor" replace/>;
  if (location.pathname === "/vendor" || location.pathname.startsWith("/vendor/")) return <VendorWorkspace/>;
  return <ReviewerGate />;
}

function ReviewerGate() {
  const [session,setSession] = useState<{authenticated:boolean;configured:boolean}|null>(null);
  const [password,setPassword] = useState("");
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState("");
  const load = useCallback(async () => {
    try { setSession(await api.session()); setError(""); }
    catch(err) { setError((err as Error).message); }
  },[]);
  useEffect(()=>{ void load(); const expired=()=>setSession({authenticated:false,configured:true});
    window.addEventListener("zamp-auth-required",expired); return ()=>window.removeEventListener("zamp-auth-required",expired); },[load]);
  const login = async (e:FormEvent) => {
    e.preventDefault(); setBusy(true); setError("");
    try { setSession(await api.login(password)); setPassword(""); }
    catch(err) { setError((err as Error).message); }
    finally {setBusy(false);}
  };
  const logout = async () => {
    try { await api.logout(); setSession({authenticated:false,configured:true}); }
    catch(err) {setError((err as Error).message);}
  };
  if (session?.authenticated) return <ReviewerWorkspace onLogout={()=>void logout()}/>;
  return <div className="vendor-portal"><main className="vendor-portal-main"><section className="panel portal-card reviewer-login">
    <span className="brand-symbol"><Shield size={22}/></span><h1>Reviewer sign in</h1><p>Sign in to review all submissions, evidence and decisions.</p><Link to="/vendor" className="quiet-link"><ArrowLeft size={14}/> Back to vendor portal</Link>
    {error && <ErrorNotice message={error} retry={!session ? ()=>void load() : undefined}/>}
    {!session && !error && <Loading label="Checking access…"/>}
    {session && !session.configured && <div className="notice notice-warn">Set REVIEWER_PASSWORD (at least 12 characters) in backend/.env and restart the backend.</div>}
    {session?.configured && <form onSubmit={e=>void login(e)}><label className="field"><span>Reviewer password</span><input type="password" autoComplete="current-password" required value={password} onChange={e=>setPassword(e.target.value)}/></label><button className="button button-primary" disabled={busy}>{busy?"Signing in…":"Sign in"}</button></form>}
  </section></main></div>;
}

function ReviewerWorkspace({ onLogout }: {onLogout:()=>void}) {
  const [mobileOpen,setMobileOpen] = useState(false);

  return <div className="app-shell">
    <aside className={`sidebar ${mobileOpen ? "sidebar-open" : ""}`}>
      <Link to="/reviewer" className="brand" onClick={() => setMobileOpen(false)}>
        <span className="brand-symbol"><Shield size={19} /></span>
        <span><strong>Zamp</strong><small>VENDOR OPERATIONS</small></span>
      </Link>
      <div className="nav-caption">WORKSPACE</div>
      <nav className="main-nav">
        <NavLink end to="/reviewer" onClick={() => setMobileOpen(false)}><LayoutDashboard size={17} />Overview</NavLink>
        <NavLink to="/history" onClick={() => setMobileOpen(false)}><History size={17} />Submissions</NavLink>

        <NavLink to="/aop" onClick={() => setMobileOpen(false)}><SlidersHorizontal size={17} />AOP rules</NavLink>
      </nav>
      <div className="sidebar-bottom">
        <Link to="/vendor" className="support-card"><span className="support-icon"><Building2 size={15}/></span><div><b>Vendor portal</b><small>Open vendor experience</small></div><ArrowRight size={14}/></Link>
        <div className="user-chip"><span className="avatar">ZO</span><span><b>Zamp Operations</b><small>Verification team</small></span><button className="text-button" onClick={onLogout}>Sign out</button></div>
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
          <Route path="/reviewer" element={<Overview />} />
          <Route path="/submit" element={<NewDraft />} />
          <Route path="/submit/:id" element={<DraftRoute />} />
          <Route path="/resubmit/:token" element={<ResubmitPortal />} />
          <Route path="/submissions/:id" element={<RunRoute />} />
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
    setError("");
    try { setSubmissions(await api.submissions({latestOnly:true})); } catch (err) { setError((err as Error).message); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => { void load(); const timer=window.setInterval(load,5000);return ()=>window.clearInterval(timer); }, [load]);
  const stats = useMemo(() => ({
    total: submissions.length,
    active: submissions.filter(s=>s.workflow_status==="pending_resubmit").length,
    passed: submissions.filter((s) => String(s.status) === "approved").length,
    attention: submissions.filter(s=>["needs_review","duplicate_candidate","processing_failed"].includes(String(s.workflow_status))).length,
  }), [submissions]);
  return <>
    <PageHeading eyebrow="OVERVIEW · VENDOR VERIFICATION" title="Verification pipeline" description="Review vendor submissions, monitor checks, and keep onboarding moving." action={<Link className="button button-primary" to="/submit"><Plus size={17} />New submission</Link>} />
    {error && <ErrorNotice message={error} retry={() => void load()} />}
    <div className="stat-grid">
      <StatCard label="Total submissions" value={stats.total} icon={<FileText size={18} />} detail="Latest attempt per case" />
      <StatCard label="Awaiting vendor" value={stats.active} icon={<Activity size={18} />} detail="Corrections requested" tone="blue" />
      <StatCard label="Verified" value={stats.passed} icon={<BadgeCheck size={18} />} detail="Completed successfully" tone="green" />
      <StatCard label="Reviewer attention" value={stats.attention} icon={<ShieldAlert size={18} />} detail="Review or action required" tone="amber" />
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
  return <div className="table-wrap submission-list"><table><thead><tr><th>VENDOR</th><th>SUBMISSION ID</th><th>STATUS</th><th>LAST UPDATED</th><th><span className="sr-only">Open</span></th></tr></thead><tbody>{rows.map((row, index) => {
    const id = getId(row) || String(index);
    const href = `/${row.status==="draft" ? "submit" : "submissions"}/${encodeURIComponent(id)}`;
    return <tr key={id}>
      <td><Link className="vendor-cell" to={href}><span className="vendor-avatar"><Building2 size={16} /></span>
        <span><b>{getName(row)}</b><small>{String(row.vendor_email ?? row.email ?? "Vendor submission")}</small></span>
      </Link></td>
      <td className="mono">{id}</td>
      <td><Badge value={row.workflow_status==="pending_resubmit"?"Awaiting vendor":row.workflow_status??row.status} />
        {row.exception_summary&&row.status!=="approved"&&<small className="queue-exception">{row.exception_summary}</small>}{row.is_latest===false && <small className="muted-copy"> Earlier revision</small>}</td>
      <td>{dateLabel(String(row.updated_at ?? row.created_at ?? ""))}</td>
      <td><Link className="row-open" to={href} aria-label={`Open ${getName(row)}`}><ArrowRight size={16} /></Link></td>
    </tr>;
  })}</tbody></table></div>;
}

function HistoryPage() {
  const [submissions, setSubmissions] = useState<Submission[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState("all");
  const [allRevisions,setAllRevisions] = useState(false);
  const [availableStatuses, setAvailableStatuses] = useState<string[]>([]);
  const [seeding, setSeeding] = useState(false);
  const [seedMessage, setSeedMessage] = useState("");
  const [refresh, setRefresh] = useState(0);
  const load = useCallback(async () => {
    setLoading(true); setError("");
    try {
      const rows = await api.submissions({ search: search.trim() || undefined,latestOnly:!allRevisions });
      setSubmissions(rows);
      setAvailableStatuses((previous) => Array.from(new Set([...previous, ...rows.map(row=>row.workflow_status??row.status??"unknown")])));
    } catch (err) { setSubmissions([]); setError((err as Error).message); }
    finally { setLoading(false); }
  }, [search, status, allRevisions]);
  useEffect(() => { void load(); }, [load, refresh]);
  const statuses = useMemo(() => Array.from(new Set([
    ...availableStatuses,
    ...(status === "all" ? [] : [status]),
  ])), [availableStatuses, status]);
  const filtered = submissions.filter(row=>status==="all" || (row.workflow_status??row.status)===status);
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
      <div className="filter-bar"><label className="search-box"><Search size={17} /><input aria-label="Search submissions" placeholder="Search vendor or submission ID…" value={search} onChange={(e) => setSearch(e.target.value)} /><kbd>⌘ K</kbd></label><label className="select-box"><Filter size={15} /><select aria-label="Filter by status" value={status} onChange={(e) => setStatus(e.target.value)}><option value="all">All statuses</option>{statuses.map((s) => <option key={s} value={s}>{s==="pending_resubmit"?"Awaiting vendor":humanize(s)}</option>)}</select><ChevronDown size={14} /></label><button className="icon-button" title="Refresh" onClick={() => setRefresh((n) => n + 1)}><RefreshCw size={16} /></button><label className="field-check"><input type="checkbox" checked={allRevisions} onChange={e=>setAllRevisions(e.target.checked)}/>All revisions</label><span className="result-count">{filtered.length} results</span></div>
      {error ? null : loading ? <Loading label="Loading submission history…" /> : filtered.length ? <SubmissionTable rows={filtered} /> : <Empty title={submissions.length ? "No matching submissions" : "No submissions yet"} body={submissions.length ? "Try a different search or status filter." : "Create a submission to see it appear here."} action={!submissions.length && <Link to="/submit" className="button button-primary"><Plus size={15} />New submission</Link>} />}
    </section>
  </>;
}

function NewDraft({vendor=false}:{vendor?:boolean}) {
  const client=vendor?vendorApi:api; const prefix=vendor?"/vendor":"";
  const navigate=useNavigate();
  const pending=useRef<Promise<Submission>|null>(null);
  const [error,setError]=useState("");
  useEffect(()=>{
    let active=true;
    pending.current ??= client.createDraft();
    void pending.current.then(d=>{if(active) navigate(`${prefix}/submit/${encodeURIComponent(d.id)}`,{replace:true});})
      .catch(err=>{if(active)setError((err as Error).message);});
    return ()=>{active=false;};
  },[navigate,client,prefix]);
  return error?<ErrorNotice message={error}/>:<Loading label="Creating saved draft…"/>;
}

function DraftRoute({vendor=false,guard}:{vendor?:boolean;guard?:DraftGuard}) { const { id }=useParams(); return <SubmissionForm key={id} vendor={vendor} guard={guard}/>; }
function RunRoute() { const { id }=useParams(); return <RunView key={id}/>; }

type BulkDocument = Omit<BulkSuggestion, "pdf_base64"> & { file: File };

function prepareDocument({pdf_base64, ...item}: BulkSuggestion, originals: File[]): BulkDocument {
  const file = pdf_base64
    ? new File([Uint8Array.from(atob(pdf_base64), c => c.charCodeAt(0))], item.filename, {type:"application/pdf"})
    : originals[item.input_index];
  return {...item, file};
}

function PdfPreview({file}: {file: File}) {
  const [url, setUrl] = useState("");
  useEffect(() => {
    const src = URL.createObjectURL(file);
    setUrl(src);
    return () => URL.revokeObjectURL(src);
  }, [file]);
  return <a className="text-button" href={url} target="_blank" rel="noopener noreferrer">Preview PDF</a>;
}

function SubmissionForm({vendor=false,guard}:{vendor?:boolean;guard?:DraftGuard}) {
  const client=vendor?vendorApi:api; const prefix=vendor?"/vendor":"";
  const { id } = useParams();
  const navigate = useNavigate();
  const location = useLocation();
  const resubmitId = id;
  const [parentId,setParentId]=useState<string|undefined>();
  const [types, setTypes] = useState<DocumentType[]>(defaultDocumentTypes);
  const [typesError, setTypesError] = useState("");
  const [vendorName, setVendorName] = useState("");
  const [useVendorForm, setUseVendorForm] = useState(!resubmitId);
  const [geminiHealth, setGeminiHealth] = useState<GeminiHealth | null>(null);
  const [testingGemini, setTestingGemini] = useState(false);
  const testGemini = async () => {
    setTestingGemini(true); setGeminiHealth(null);
    try { setGeminiHealth(await api.checkGemini()); }
    catch (err) { setGeminiHealth({ ok: false, model: "", message: (err as Error).message }); }
    finally { setTestingGemini(false); }
  };
  const [email, setEmail] = useState("");
  const [emailError,setEmailError]=useState("");
  const [stateDeclared, setStateDeclared] = useState("");
  const [declaredMsme, setDeclaredMsme] = useState(false);
  const [files, setFiles] = useState<Record<string, File[]>>({});
  const [existing, setExisting] = useState<SubmissionDocument[]>([]);
  const [removeIds,setRemoveIds]=useState<string[]>([]);
  const [dirty,setDirty]=useState(false);
  const [touched,setTouched]=useState<Record<string,boolean>>({});
  const edited = useRef(0);
  const [saveAgain,setSaveAgain]=useState(0);
  const fieldErrors = {
    name: !useVendorForm && !vendorName.trim() ? "Enter the registered legal name." : "",
    state: !useVendorForm && !stateDeclared.trim() ? "Enter the registered state." : "",
    email: !email.trim() ? "Enter a contact email for verification updates."
      : !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email.trim()) ? "Enter a valid email, such as name@company.com." : emailError,
  };
  const validation = (key:keyof typeof fieldErrors) => ({
    onBlur:()=>setTouched(old=>({...old,[key]:true})),
    "aria-invalid": Boolean(touched[key] && fieldErrors[key]),
    "aria-describedby": touched[key] && fieldErrors[key] ? key+"-error" : undefined,
  });
  const inlineError = (key:keyof typeof fieldErrors) => touched[key] && fieldErrors[key]
    ? <small className="field-error" role="alert" id={key+"-error"}>{fieldErrors[key]}</small> : null;
  const [saving,setSaving]=useState(false);
  const [savedAt,setSavedAt]=useState("");
  const savingRef=useRef<Promise<boolean> | null>(null);
  const [loading, setLoading] = useState(Boolean(resubmitId));
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState(() => typeof location.state?.verificationError === "string" ? location.state.verificationError : "");
  const [typeWarning, setTypeWarning] = useState(false);
  const [bulkFiles, setBulkFiles] = useState<File[]>([]);
  const [bulkSuggestions, setBulkSuggestions] = useState<BulkDocument[]>([]);
  const [bulkMapping, setBulkMapping] = useState<Record<number, string>>({});
  const [classifying, setClassifying] = useState(false);
  const [bulkError, setBulkError] = useState("");
  const [allowIncomplete, setAllowIncomplete] = useState(false);
  const classify = async (selected: File[]) => {
    setBulkError(""); setBulkFiles(selected); setBulkMapping({}); setBulkSuggestions([]);
    if (!selected.length) return;
    if (selected.length > 32) { setBulkError("Choose at most 32 documents per batch."); return; }
    setClassifying(true);
    try {
      const form = new FormData();
      selected.forEach(file => form.append("files", file));
      const result = await client.classifyBulk(form, declaredMsme);
      setBulkSuggestions(result.suggestions.map(item => prepareDocument(item, selected)));
      setBulkMapping(Object.fromEntries(result.suggestions.map(item => [item.index, item.assigned ? item.suggested_slot : ""])));
    } catch (err) { setBulkError((err as Error).message); }
    finally { setClassifying(false); }
  };
  const keepTogether = (item: BulkDocument) => {
    const file = bulkFiles[item.input_index];
    setBulkSuggestions(items => items.flatMap(row => {
      if (row.input_index !== item.input_index) return [row];
      if (row.index !== item.index) return [];
      return [{...item, file, filename:file.name, start_page:1, end_page:item.page_count,
        assigned:false, reason:"Original PDF kept together. Choose the document type."}];
    }));
    setBulkMapping(old => ({...old, [item.index]:""}));
    setBulkError("");
  };
  const applyBulk = () => {
    const mapped = { ...files };
    for (const item of bulkSuggestions) {
      const slot = bulkMapping[item.index];
      if (slot === "skip") continue;
      if (!slot) { setBulkError("Choose a document type for each file or exclude it."); return; }
      if (slot !== "gst_cert" && mapped[slot]?.length) {
        setBulkError(`Multiple files map to ${humanize(slot)}. Remove or exclude the conflicting file.`); return;
      }
      mapped[slot] = [...(mapped[slot] ?? []), item.file];
    }
    setFiles(mapped); setDirty(true); setBulkFiles([]); setBulkSuggestions([]); setBulkMapping({}); setBulkError("");
  };
  useEffect(() => {
    let alive = true;
    void client.documentTypes().then((result) => {
      if (!alive) return;
      if (result.length) { setTypes(result); setTypeWarning(false); }
      else { setTypeWarning(true); setTypesError("Using the standard document list because the API returned no document requirements."); }
    }).catch(() => { if (alive) { setTypeWarning(true); setTypesError("Using the standard document list because document requirements could not be loaded."); } });
    if (resubmitId) void client.submission(resubmitId).then((result) => {
      if (!alive) return;
      if(result.status!=="draft") {navigate(`${prefix}/submissions/${encodeURIComponent(result.id)}`,{replace:true});return;}
      setParentId(result.parent_submission_id);
      setSavedAt(String(result.updated_at??""));
      const metadataValue = result.metadata_json ?? result.metadata;
      let metadata: Record<string, unknown> | undefined;
      if (metadataValue && typeof metadataValue === "object") metadata = metadataValue as Record<string, unknown>;
      else if (typeof metadataValue === "string") {
        try { metadata = JSON.parse(metadataValue) as Record<string, unknown>; } catch { metadata = undefined; }
      }
      setUseVendorForm(metadata?.declaration_source === "vendor_form");
      setVendorName(String(result.legal_name_declared ?? metadata?.legal_name_declared ?? result.vendor_name ?? result.company_name ?? ""));
      setEmail(String(result.contact_email ?? metadata?.contact_email ?? result.vendor_email ?? result.email ?? ""));
      setStateDeclared(String(result.state_declared ?? metadata?.state_declared ?? ""));
      setDeclaredMsme(Boolean(result.declared_msme ?? metadata?.declared_msme ?? metadata?.is_msme));
      setExisting(getDocuments(result));
    }).catch((err) => alive && setError((err as Error).message)).finally(() => alive && setLoading(false));
    return () => { alive = false; };
  }, [resubmitId,navigate,client,prefix]);
  const msmeTypes = types.filter((type) => type.id === "udyam_cert" || type.id === "msmed_declaration");
  const msmeDocsTouched = msmeTypes.some((type) => (files[type.id]?.length ?? 0) > 0 || hasDocument(existing, type));
  const requireMsmeDocuments = declaredMsme || msmeDocsTouched;
  const isRequired = (type: DocumentType) => type.required || (requireMsmeDocuments && (type.id === "udyam_cert" || type.id === "msmed_declaration"));
  const requiredCount = types.filter(isRequired).length;
  const completeCount = types.filter((type) => isRequired(type) && ((files[type.id]?.length ?? 0) > 0 || hasDocument(existing, type))).length;
  const packDraft = () => {
    const data=new FormData();
    const metadata:SubmissionMetadata={declaration_source:useVendorForm?"vendor_form":"manual",
      ...(!useVendorForm?{...(vendorName.trim()?{legal_name_declared:vendorName.trim()} : {}),...(stateDeclared.trim()?{state_declared:stateDeclared.trim()}:{}),declared_msme:declaredMsme}:{}),
      ...(email.trim()?{contact_email:email.trim()}:{})};
    data.append("metadata_json",JSON.stringify(metadata));
    data.append("remove_document_ids_json",JSON.stringify(removeIds));
    if(savedAt) data.append("expected_updated_at",savedAt);
    for(const [slot,selected] of Object.entries(files)) for(const file of selected) data.append(slot,file);
    return data;
  };
  const persistDraft = async () => {
    if(!resubmitId) return false;
    const version = edited.current;
    setSaving(true);setError("");
    try {
      await client.saveDraft(resubmitId,packDraft());
      const updated=await client.submission(resubmitId);
      setExisting(getDocuments(updated));setFiles({});setRemoveIds([]);setDirty(version !== edited.current);
      setSavedAt(String(updated.updated_at??new Date().toISOString()));
      if (version !== edited.current) { setSaveAgain(n=>n+1); return false; }
      return true;
    } catch(err) {setError((err as Error).message);return false;}
    finally {savingRef.current=null;setSaving(false);}
  };
  const save = () => savingRef.current ??= persistDraft();
  const canLeave = async () => {
    if (submitting) return false;
    if (bulkFiles.length) {
      setError("Confirm the document types or clear the batch before leaving.");
      return false;
    }
    return !dirty || await save();
  };
  useEffect(() => {
    if (!guard) return;
    guard.current = canLeave;
    return () => { guard.current = null; };
  });
  useEffect(()=>{
    if(!dirty || loading || saving || submitting || classifying || bulkFiles.length) return;
    const timer=window.setTimeout(()=>void save(),850);
    return ()=>window.clearTimeout(timer);
    // Only input changes schedule a save; failures remain visible until edited or manually retried.
  },[dirty,files,removeIds,vendorName,email,stateDeclared,declaredMsme,useVendorForm,loading,classifying,bulkFiles.length,saveAgain]);
  useEffect(()=>{
    const warn=(e:BeforeUnloadEvent)=>{if(dirty || saving || bulkFiles.length){e.preventDefault();e.returnValue="";}};
    window.addEventListener("beforeunload",warn);return ()=>window.removeEventListener("beforeunload",warn);
  },[dirty,saving,bulkFiles.length]);
  const submit=async(event:FormEvent)=>{
    event.preventDefault();setError("");
    if(!resubmitId || savingRef.current) return;
    setTouched({name:true,state:true,email:true});
    if(Object.values(fieldErrors).some(Boolean)){
      const key=fieldErrors.name?"name":fieldErrors.email?"email":"state";
      document.getElementById("draft-"+key)?.focus();
      return;
    }
    const missing=types.filter(type=>isRequired(type)&&!files[type.id]?.length&&!hasDocument(existing,type));
    if(classifying||bulkFiles.length){setError("Confirm or clear the bulk classification first.");return;}
    if(missing.length&&!allowIncomplete){setError(`Please attach required documents: ${missing.map(d=>d.name).join(", ")}.`);return;}
    setSubmitting(true);
    try{
      if(dirty && !await save()) return;
      const result=await client.verifyDraft(resubmitId);
      navigate(`${prefix}/${result.status==="draft"?"submit":"submissions"}/${encodeURIComponent(result.id)}`);
    }catch(err){
      if(err instanceof ContactEmailError){
        setEmailError(err.message);
        requestAnimationFrame(()=>document.getElementById("draft-email")?.focus());
      } else setError((err as Error).message);
    }
    finally{setSubmitting(false);}
  };
  if (loading) return <Loading label="Loading submission details…" />;
  return <>
    <div className="back-row"><button className="back-button" onClick={async () => { if (!vendor) navigate(-1); else if (await canLeave()) navigate("/vendor"); }}><ArrowLeft size={16} />Back</button></div>
    <PageHeading eyebrow={vendor?"":parentId ? "VENDOR CASE · REVISION" : "NEW VENDOR · DRAFT"} title={vendor?"Upload your documents":parentId ? "Update saved vendor documents" : "Start a verification run"} description={vendor?"Upload clear copies of your documents. Your draft saves automatically.":"Your draft and uploaded files are saved to the backend. You can return later from Submissions."} action={!vendor&&<Link className="button button-secondary" to="/history">Submission history</Link>} />
    {error && <ErrorNotice message={error} />}
    {typeWarning && <div className="notice notice-warn"><CircleHelp size={17} />{typesError}</div>}
    <div role="status" className={dirty||bulkFiles.length?"notice notice-warn":"notice notice-success"}>{saving?"Saving draft…":bulkFiles.length?"Batch not saved yet. Confirm document types below.":dirty?"Unsaved changes":savedAt?`Draft saved · ${dateLabel(savedAt)}`:"Draft created"} {parentId&&<Link className="quiet-link" to={`${prefix}/submissions/${parentId}`}>Previous verification</Link>}</div>
    <form noValidate className={vendor?"form-layout vendor-upload-form":"form-layout"} onSubmit={(e) => void submit(e)}>
      <fieldset className="form-main draft-fieldset" disabled={submitting}>
        <section className="panel form-panel" onChangeCapture={()=>{edited.current++;setError("");}}><div className="form-section-heading"><span className="section-icon"><Building2 size={17} /></span><div><h2>Vendor details</h2><p>Use the completed vendor form as the source of declared information.</p></div></div>
          <label className="field field-check"><input type="checkbox" checked={useVendorForm} disabled={Boolean(parentId)} onChange={e=>{setUseVendorForm(e.target.checked);setDirty(true);}} /><span>{vendor?"Use details from my completed vendor form (recommended)":"Extract vendor declarations from the uploaded form (recommended)"}</span></label>
          <div className="input-grid">
            {!useVendorForm && <label className="field"><span>Legal name declared <i>*</i></span><input required id="draft-name" maxLength={200} {...validation("name")} value={vendorName} onChange={e=>{setVendorName(e.target.value);setDirty(true);}} placeholder="e.g. Acme Services Pvt Ltd"  />{inlineError("name")}</label>}
            <label className="field"><span>Contact email <i>*</i></span><input type="email" required autoComplete="email" id="draft-email" maxLength={254} {...validation("email")} value={email} onChange={e=>{setEmail(e.target.value);setEmailError("");setTouched(old=>({...old,email:false}));setDirty(true);}} placeholder="name@company.com"  />{inlineError("email")}<small>We’ll send updates and correction links here. You can use the same email for multiple vendors.</small></label>
            {!useVendorForm && <><label className="field"><span>State declared <i>*</i></span><input required id="draft-state" maxLength={100} {...validation("state")} value={stateDeclared} onChange={e=>{setStateDeclared(e.target.value);setDirty(true);}} placeholder="e.g. Maharashtra"  />{inlineError("state")}</label><label className="field field-check"><input type="checkbox" checked={declaredMsme} onChange={e=>{setDeclaredMsme(e.target.checked);setDirty(true);}} /><span>Vendor declares MSME registration</span></label></>}
          </div>
          {useVendorForm && <p className="muted-copy">We will read your company and bank details from your completed form. Include both MSME documents if your company is registered as an MSME.</p>}
          {!vendor&&<><div className="form-submit-row"><span>Check the configured model before uploading.</span><button type="button" className="button button-secondary" disabled={testingGemini} onClick={() => void testGemini()}>{testingGemini && <LoaderCircle className="spin" size={15} />}{testingGemini ? "Testing…" : "Test Gemini"}</button></div>
          {geminiHealth && <div role="status" className={geminiHealth.ok ? "notice notice-success" : "notice notice-warn"}>{geminiHealth.model && <b>{geminiHealth.model}: </b>}{geminiHealth.message}{geminiHealth.error_code && <small> ({geminiHealth.error_code})</small>}</div>}</>}
        </section>
        <fieldset disabled={saving} className="panel form-panel upload-fieldset"><div className="form-section-heading"><span className="section-icon"><Upload size={17} /></span><div><h2>Documents</h2><p>PDF, JPG or PNG · You can upload multiple files where specified.</p></div><span className="form-count">{completeCount}/{requiredCount} required</span></div>
          {!parentId && <div className="bulk-ingestion">
            <div className="bulk-heading"><div><h3>Smart bulk upload</h3><p>Choose separate files or one combined PDF. Review the detected documents before saving.</p></div><label className="button button-secondary"><Upload size={15} />Choose files<input type="file" multiple accept=".pdf,.jpg,.jpeg,.png" className="bulk-file-input" disabled={classifying} onChange={e => { void classify(Array.from(e.target.files ?? [])); e.currentTarget.value = ""; }} /></label></div>
            {classifying && <Loading label="Checking document types and PDF page ranges…" />}
            {bulkError && <div className="inline-error">{bulkError}</div>}
            {bulkSuggestions.length > 0 && <div className="bulk-mappings">
              <p role="status">{bulkSuggestions.length} document{bulkSuggestions.length===1?"":"s"} detected in {bulkFiles.length} file{bulkFiles.length===1?"":"s"}</p>
              {bulkSuggestions.map(item => {
                const original = bulkFiles[item.input_index];
                const split = item.file !== original;
                return <div key={item.index} className="bulk-mapping">
                  <div><b>{original.name}</b>
                    {item.page_count && <small>{item.start_page
                      ? item.start_page===item.end_page ? `Page ${item.start_page} of ${item.page_count}` : `Pages ${item.start_page}–${item.end_page} of ${item.page_count}`
                      : "Could not detect page ranges. Use this file only if it contains one document."}</small>}
                    <small>{vendor?(item.assigned?"Suggested document type":"Choose a document type"):`${humanize(item.source)} · ${item.reason}`}</small>
                    {item.page_count && <div className="bulk-preview">
                      <PdfPreview file={item.file}/>
                      {split && item.start_page===1 && <button type="button" className="text-button" onClick={()=>keepTogether(item)}>Keep PDF together</button>}
                    </div>}
                  </div>
                  <select aria-label={`Document slot for ${item.filename}`} value={bulkMapping[item.index] ?? ""} onChange={e => setBulkMapping(old => ({ ...old, [item.index]: e.target.value }))}>
                    <option value="">Choose document type</option>
                    {types.map(type => <option key={type.id} value={type.id}>{type.name}</option>)}
                    <option value="skip">Exclude this document</option>
                  </select>
                </div>;
              })}
              <p className="muted-copy">Check each type and page range. If the boundaries are wrong, clear the batch and upload separate files.</p>
              <button type="button" className="button button-primary" onClick={applyBulk}>{vendor?"Confirm document types":"Confirm mapping"}</button>
            </div>}
            {bulkFiles.length > 0 && !classifying && <button type="button" className="text-button" onClick={() => { setBulkFiles([]); setBulkSuggestions([]); setBulkMapping({}); setBulkError(""); }}>Clear batch</button>}
          </div>}
          <div className="upload-list">{types.map((type) => <UploadRow key={type.id} type={type} required={isRequired(type)} files={files[type.id] ?? []} existing={existing.filter((doc) => hasDocument([doc], type))} onFiles={(next)=>{setFiles(old=>({...old,[type.id]:next}));setDirty(true);}} onRemoveExisting={docId=>{setExisting(old=>old.filter(d=>d.id!==docId));setRemoveIds(old=>[...old,docId]);setDirty(true);}} />)}</div>
        </fieldset>
        {completeCount < requiredCount && <label className="field field-check incomplete-option"><input type="checkbox" checked={allowIncomplete} onChange={e => setAllowIncomplete(e.target.checked)} /><span>Submit incomplete package and receive a request for missing documents</span></label>}
        <div className="form-submit-row"><span><Shield size={14} />Files are sent securely to the verification service.</span><button type="button" className="button button-secondary" onClick={()=>void save()} disabled={!dirty||saving||classifying||bulkFiles.length>0}>Save draft</button><button className="button button-primary" disabled={submitting || saving || classifying || bulkFiles.length > 0}>{submitting ? <LoaderCircle className="spin" size={16} /> : <ArrowRight size={16} />}{submitting ? "Submitting…" : parentId ? "Verify updated documents" : "Submit for verification"}</button></div>
      </fieldset>
      {!vendor&&<aside className="panel form-aside"><span className="aside-shield"><Shield size={20} /></span><h3>Before you submit</h3><p>Clear, current documents help the verification run finish faster. Company details should match across all submitted files.</p><div className="aside-rule" /><div className="aside-key"><span className="required-dot" /><span><b>Required document</b><small>Needed to start verification</small></span></div><div className="aside-key"><span className="optional-dot" /><span><b>Optional document</b><small>Include if it applies to your business</small></span></div><div className="secure-note"><Shield size={14} />Access-controlled verification</div></aside>}
    </form>
  </>;
}

function UploadRow({ type, required, files, existing, onFiles,onRemoveExisting }: { type: DocumentType; required: boolean; files: File[]; existing: SubmissionDocument[]; onFiles: (files: File[]) => void;onRemoveExisting?:(id:string)=>void }) {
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
      {existing.map((file) => <small key={file.id} className="existing-file"><Check size={12} />Current: {file.filename ?? file.name}{onRemoveExisting&&<button type="button" aria-label={`Remove saved ${file.filename??file.name}`} onClick={()=>onRemoveExisting(file.id)}><X size={12}/></button>}</small>)}
      {files.map((file, i) => <small className="selected-file" key={`${file.name}-${i}`}><Check size={12} />{file.name}<button type="button" aria-label={`Remove ${file.name}`} onClick={() => onFiles(files.filter((_, index) => index !== i))}><X size={12} /></button></small>)}
      {uploadError && <small className="upload-error">{uploadError}</small>}
    </div><span className={`requirement ${required ? "requirement-required" : ""}`}>{required ? "REQUIRED" : "OPTIONAL"}</span><label htmlFor={inputId} className="upload-choose">{files.length ? "Replace" : existing.length ? type.multiple ? "Add another" : "Replace" : "Choose file"}<input id={inputId} type="file" accept=".pdf,.jpg,.jpeg,.png" multiple={type.multiple} onChange={(e) => { selectFiles(e.target.files); e.currentTarget.value = ""; }} /></label>
  </div>;
}

function ResubmitPortal() {
  const { token = "" } = useParams();
  const [info, setInfo] = useState<ResubmitInfo | null>(null);
  const [files, setFiles] = useState<Record<string, File[]>>({});
  const [result, setResult] = useState<ResubmitResult | null>(null);
  const [receipt,setReceipt]=useState<Awaited<ReturnType<typeof api.resubmitReceipt>> | null>(null);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");
  const [tokenProblem, setTokenProblem] = useState<"expired" | "used" | "unavailable" | null>(null);
  useEffect(() => {
    let alive = true;
    void api.resubmitInfo(token).then((data) => {
      if (alive) setInfo(data);
    }).catch((err) => {
      if (alive) {
        setError((err as Error).message);
        setTokenProblem(classifyResubmitError(err));
        void api.resubmitReceipt(token).then(value=>{if(alive)setReceipt(value);}).catch(()=>{});
      }
    }).finally(() => {
      if (alive) setLoading(false);
    });
    return () => { alive = false; };
  }, [token]);
  useEffect(()=>{
    if(!result && !receipt) return;
    const poll=()=>void api.resubmitReceipt(token).then(setReceipt).catch(()=>{});
    poll();const timer=window.setInterval(poll,3000);return ()=>window.clearInterval(timer);
  },[token,Boolean(result||receipt)]);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!info) return;
    const missing = info.required_slots.filter((slot) => !files[slot]?.length);
    if (missing.length) {
      setError(`Please attach the requested documents: ${missing.map((slot) => humanize(slot)).join(", ")}.`);
      return;
    }
    const data = new FormData();
    for (const [slot, selected] of Object.entries(files)) {
      for (const file of selected) data.append(slot, file);
    }
    setSubmitting(true);
    setError("");
    try {
      setResult(await api.submitResubmission(token, data));
    } catch (err) {
      const problem = classifyResubmitError(err);
      if (problem) {
        setTokenProblem(problem);
        setInfo(null);
      } else {
        setError((err as Error).message);
      }
    } finally {
      setSubmitting(false);
    }
  };
  const outcome = vendorState(receipt?.workflow_status ?? receipt?.status ?? result?.status ?? "processing", receipt?.processing_status);
  const acceptedBySlot = new Map((info?.accepted_docs ?? []).map((doc) => [doc.doc_slot, doc.original_filename]));
  const slotLabel = (slot: string) => defaultDocumentTypes.find((type) => type.id === slot)?.name ?? humanize(slot);
  return <div className="vendor-portal">
    <header className="vendor-portal-header"><div className="brand"><span className="brand-symbol"><Shield size={19} /></span><span><strong>Zamp</strong><small>SECURE VENDOR PORTAL</small></span></div><span className="portal-secure"><Shield size={14} /> Secure document upload</span></header>
    <main className="vendor-portal-main">
      {loading ? <section className="panel portal-card"><Loading label="Loading your secure request…" /></section> : (result || receipt) ? <section className="panel portal-card portal-complete">
        <span className="portal-success-icon"><CheckCircle2 size={24} /></span><div className="eyebrow">DOCUMENTS RECEIVED</div><h1>Thank you, {info?.legal_name ?? "vendor"}</h1><p>Your updated files are saved. {receipt?.processing_status==="technical_failure" || receipt?.processing_status==="interrupted" ? "Open My submissions in the original browser to retry verification, or contact the onboarding team." : outcome.description}</p>
        <div className={`notice notice-${outcome.tone==="good"?"success":outcome.tone==="bad"?"error":"warn"}`}>Reference {(receipt?.child_submission_id??result?.child_submission_id)?.slice(0,8)} · {outcome.label}</div>
        <VendorStages events={receipt?.run_events??[]} status={receipt?.status??result?.status??"processing"}/><Link to="/vendor" className="button button-secondary">My submissions <ArrowRight size={15}/></Link><p>Keep this link to check your update. History is available in the browser where you applied.</p>
      </section> : !info ? <section className="panel portal-card"><span className="portal-error-icon"><ShieldAlert size={23} /></span><div className="eyebrow">{tokenProblem === "expired" ? "LINK EXPIRED" : tokenProblem === "used" ? "LINK ALREADY USED" : "REQUEST UNAVAILABLE"}</div><h1>{tokenProblem === "expired" ? "This resubmission link has expired" : tokenProblem === "used" ? "This resubmission link has already been used" : "This upload link is unavailable"}</h1><p>{tokenProblem === "expired" ? "The upload window has closed. Please contact your Zamp operations representative for a new link." : tokenProblem === "used" ? "This secure link has already submitted a resubmission. Contact your Zamp operations representative if you need to send another update." : "The link may be invalid or the submission is unavailable. Please contact your Zamp operations representative."}</p>{error && tokenProblem === null && <ErrorNotice message={error} />}</section> : <>
        <div className="eyebrow">SECURE RESUBMISSION · #{info.submission_id}</div><h1 className="portal-title">Update your documents</h1><p className="portal-intro">Hello {info.legal_name}. Upload only the documents requested below. Your existing submission details and other documents will be retained.</p>
        {info.expires_at && <div className="portal-expiry"><Clock3 size={15} />Link expires {dateLabel(info.expires_at)}</div>}
        {error && <ErrorNotice message={error} />}
        <form className="portal-form" onSubmit={(event) => void submit(event)}>
          <div className="portal-counts"><div className="portal-count-verified"><CheckCircle2 size={18} /><span><b>{info.accepted_docs.length}</b><small>On file · no re-upload needed</small></span></div><div className="portal-count-action"><Upload size={18} /><span><b>{info.required_slots.length}</b><small>Action required · upload below</small></span></div></div>
          <section className="panel portal-card"><div className="panel-heading"><div><h2>Requested documents</h2><p>{info.required_slots.length} requested {info.required_slots.length === 1 ? "document" : "documents"}</p></div><span className="count-pill">{info.required_slots.length}</span></div>
            <div className="portal-slot-list">{info.required_slots.map((slot) => {
              const selected = files[slot] ?? [];
              const multiple = slot === "gst_cert";
              const reasons = info.slot_reasons[slot] ?? [];
              return <div className="portal-slot" key={slot}><span className="upload-doc-icon"><FileText size={17} /></span><div className="portal-slot-content"><b>{slotLabel(slot)}</b>{reasons.length ? <ul className="slot-reason-list">{reasons.map((reason, index) => <li key={`${reason}-${index}`}>{reason}</li>)}</ul> : <small>Please provide an updated copy.</small>}{acceptedBySlot.get(slot) && <span className="portal-existing"><Check size={12} />Current: {acceptedBySlot.get(slot)}</span>}{selected.map((file) => <span className="portal-selected" key={`${file.name}-${file.size}`}>{file.name}</span>)}</div>
                <label className="upload-choose">{selected.length ? "Replace" : "Choose file"}<input type="file" name={slot} accept=".pdf,.jpg,.jpeg,.png" multiple={multiple} onChange={(event) => {
                  const chosen = Array.from(event.target.files ?? []);
                  const accepted = chosen.filter((file) => /\.(pdf|jpe?g|png)$/i.test(file.name));
                  if (accepted.length !== chosen.length) setError("Only PDF, JPG, and PNG files are accepted.");
                  else setError("");
                  if (accepted.length) setFiles((previous) => ({ ...previous, [slot]: multiple ? [...selected, ...accepted] : accepted.slice(-1) }));
                  event.currentTarget.value = "";
                }} /></label>
              </div>;
            })}</div>
          </section>
          <section className="panel portal-card"><div className="panel-heading"><div><h2>Documents already on file</h2><p>These will stay with your submission unless specifically replaced.</p></div><span className="count-pill">{info.accepted_docs.length}</span></div>
            {info.accepted_docs.length ? <ul className="portal-accepted">{info.accepted_docs.map((doc, index) => <li className="portal-verified-row" key={`${doc.doc_slot}-${index}`}><LockKeyhole size={14} /><span>{slotLabel(doc.doc_slot)}<b>On file — no re-upload needed</b></span><small>{doc.original_filename}</small></li>)}</ul> : <p className="muted-copy">No previous documents will be carried forward.</p>}
          </section>
          <div className="portal-submit"><span><Shield size={14} />Your files are sent securely for verification.</span><button className="button button-primary" disabled={submitting}>{submitting ? <LoaderCircle className="spin" size={16} /> : <Upload size={15} />}{submitting ? "Submitting…" : "Submit updated documents"}</button></div>
        </form>
      </>}
    </main>
    <footer className="portal-footer">Zamp · Secure vendor verification</footer>
  </div>;
}

function ReviewerExceptions({submission}: {submission: Submission}) {
  const issues=submission.exception_report?.issues??[];
  if(!issues.length)return null;
  const requested=submission.active_resubmit_link?.required_slots??[];
  const show=(value:unknown):string=>Array.isArray(value)?value.map(show).join(", "):value==null?"Unavailable":String(value);
  return <section className="panel review-exceptions">
    <div className="panel-heading"><div><h2>Exceptions · {issues.length}</h2>
      <p>{submission.is_latest===false?"Historical findings for this attempt":requested.length?"Awaiting vendor correction":submission.processing_status==="technical_failure"?"Processing needs recovery":submission.status==="approved"?"Approved by reviewer":"Review the findings below"}</p>
    </div></div>
    {issues.map(issue=>{
      const slots=issue.slots??[];
      const sent=!issue.human_review && slots.some(slot=>requested.includes(slot));
      return <article key={issue.check_code}>
        <div><Badge value={issue.severity??issue.status}/><strong>{issue.title??issue.message}</strong></div>
        <p>{slots.map(slot=>defaultDocumentTypes.find(d=>d.id===slot)?.name??humanize(slot)).join(" · ")}</p>
        {issue.title && issue.title!==issue.message && !issue.check_code.endsWith("_present") && <p>{issue.message}</p>}
        <div className="review-values"><span>Expected <b>{show(issue.expected)}</b></span><span>Observed <b>{show(issue.actual)}</b></span></div>
        <div>{issue.sources?.map(src=>{
          const doc=submission.documents?.find(d=>d.id===src.id);
          return doc&&<a className="quiet-link" key={src.id} target="_blank" rel="noopener noreferrer" href={api.documentFileUrl(src.id)+(src.page?"#page="+src.page:"")}>{doc.filename}{src.page?` · p. ${src.page}`:" · Open file"} <ArrowUpRight size={14}/></a>;
        })}</div>
        {issue.review_reason&&<p><b>Why review is needed</b> · {issue.review_reason}</p>}
        <p><b>{sent?"Requested from vendor":"Recommended action"}</b> · {issue.action??"Review the evidence."}</p>
        {!sent&&<small>{submission.correction_requested?"A correction was requested on this attempt.":"No correction requested."}</small>}
        {issue.ai_suggestion&&<aside><b>AI hypothesis · unverified</b><p>{issue.ai_suggestion.explanation}</p>{issue.ai_suggestion.recommended_action}</aside>}
      </article>;
    })}
  </section>;
}

function RunView() {
  const { id = "" } = useParams();
  const navigate=useNavigate();
  const [revisionReason,setRevisionReason]=useState("");
  const [revisionBusy,setRevisionBusy]=useState(false);
  const [revisionError,setRevisionError]=useState("");
  const openRevision=async(mode:"replace"|"rerun"|"recover")=>{
    if(!revisionReason.trim()){setRevisionError("Enter a reason for the new verification revision.");return;}
    setRevisionBusy(true);setRevisionError("");
    try {
      const next=await api.reopen(id,mode,revisionReason.trim());
      if(next.status==="draft" && (mode==="rerun" || mode==="recover") && next.reused===false){
        try {const result=await api.verifyDraft(next.id);navigate(`/${result.status==="draft"?"submit":"submissions"}/${encodeURIComponent(result.id)}`);}
        catch (err) {navigate(`/submit/${encodeURIComponent(next.id)}`,{state:{verificationError:(err as Error).message}});}
      }else navigate(`/${next.status==="draft"?"submit":"submissions"}/${encodeURIComponent(next.id)}`);
    }catch(err){setRevisionError((err as Error).message);}
    finally{setRevisionBusy(false);}
  };
  const [submission, setSubmission] = useState<Submission | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [selectedDoc, setSelectedDoc] = useState<SubmissionDocument | null>(null);
  const [overrideOpen, setOverrideOpen] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [refreshKey, setRefreshKey] = useState(0);
  const [resubmitLink, setResubmitLink] = useState<ResubmitLink | null>(null);
  const [linkReviewer, setLinkReviewer] = useState("Zamp Operations");
  const [linkLoading, setLinkLoading] = useState(false);
  const [linkError, setLinkError] = useState("");
  const [linkCopied, setLinkCopied] = useState(false);
  const [diff, setDiff] = useState<SubmissionDiff | null>(null);
  const [diffLoading, setDiffLoading] = useState(false);
  const [diffError, setDiffError] = useState("");
  const [hideUnchanged, setHideUnchanged] = useState(true);
  const load = useCallback(async (quiet = false) => {
    if (!quiet) setLoading(true);
    setError("");
    try {
      const result = await api.submission(id);
      setSubmission(result);
      setResubmitLink(result.active_resubmit_link ?? null);
    }
    catch (err) { setError((err as Error).message); }
    finally { setLoading(false); setRefreshing(false); }
  }, [id]);
  useEffect(() => { void load(); }, [load, refreshKey]);
  useEffect(() => {
    const timer = window.setInterval(() => { void load(true); }, 1000);
    return () => window.clearInterval(timer);
  }, [load]);
  if (loading) return <Loading label="Loading verification run…" />;
  const docs = submission ? getDocuments(submission) : [];
  const checks = submission ? getChecks(submission) : [];
  const audit = submission ? getAudit(submission) : [];
  const refresh = () => { setRefreshing(true); setRefreshKey((n) => n + 1); };
  const metadata = submission?.metadata && typeof submission.metadata === "object" ? submission.metadata as Record<string, unknown> : {};
  const parentId = submission?.parent_submission_id ?? (metadata.parent_submission_id == null ? undefined : String(metadata.parent_submission_id));
  const childItems = submission?.children ?? submission?.child_submission_ids ?? [];
  const childIds = childItems.flatMap((child) => {
    const childId = typeof child === "string" ? child : child.id ?? child.submission_id;
    return childId ? [{ id: String(childId), status: typeof child === "string" ? undefined : child.status }] : [];
  });
  const isLatest=submission?.is_latest!==false;
  const state=String(submission?.status??"");
  const canChange=isLatest && ["needs_review","pending_resubmit","incomplete","rejected","processing_failed"].includes(state);
  const canRerun=canChange || (isLatest && state==="approved");
  const technicalFailures=submission?.technical_failures??[];
  const recoveryNeeded=["technical_failure","interrupted"].includes(submission?.processing_status??"");
  const canRecover=canChange && recoveryNeeded;
  const canManuallyGenerateLink = !recoveryNeeded && isLatest && ["pending_resubmit","incomplete","needs_review","rejected"].includes(state) && childIds.length === 0;
  const canGenerateLink = !!resubmitLink || canManuallyGenerateLink;
  const portalUrl = resubmitLink ? new URL(resubmitLink.url, window.location.origin).toString() : "";
  const createLink = async () => {
    if (!linkReviewer.trim()) { setLinkError("Enter a reviewer name to create a link."); return; }
    setLinkLoading(true); setLinkError("");
    try { setResubmitLink(await api.createResubmitLink(id, { reviewer_name: linkReviewer.trim() })); }
    catch (err) { setLinkError((err as Error).message); }
    finally { setLinkLoading(false); }
  };
  const loadDiff = async (childId: string) => {
    setDiffLoading(true); setDiffError(""); setDiff(null);
    try { setDiff(await api.submissionDiff(childId)); }
    catch (err) { setDiffError((err as Error).message); }
    finally { setDiffLoading(false); }
  };
  const copyLink = async () => {
    if (!portalUrl) return;
    try {
      await navigator.clipboard.writeText(portalUrl);
      setLinkCopied(true);
      window.setTimeout(() => setLinkCopied(false), 1800);
    } catch {
      setLinkError("Copy was blocked by the browser. Select the URL to copy it.");
    }
  };
  const visibleDocChanges = diff?.doc_changes.filter((change) => !hideUnchanged || !/^(inherited|unchanged)$/i.test(change.change_type)) ?? [];
  const visibleCheckChanges = diff?.check_changes.filter((change) => !hideUnchanged || !/^unchanged$/i.test(change.change_type)) ?? [];
  return <>
    <div className="back-row"><Link to="/history" className="back-button"><ArrowLeft size={16} />Submission history</Link><button className="icon-button" title="Refresh run" onClick={refresh}>{refreshing ? <LoaderCircle className="spin" size={16} /> : <RefreshCw size={16} />}</button></div>
    {error && <ErrorNotice message={error} retry={refresh} />}
    {!submission ? <Empty title="Submission unavailable" body="The requested verification run could not be loaded." action={<Link to="/history" className="button button-secondary">Back to history</Link>} /> : <>
      <div className="run-heading"><div><div className="eyebrow">LIVE VERIFICATION RUN</div><h1>{getName(submission)}</h1><p><span className="mono">#{getId(submission) || id}</span><span className="dot-separator">·</span>Started {dateLabel(String(submission.created_at ?? ""))}</p></div><div className="run-heading-actions"><Badge value={submission.workflow_status==="pending_resubmit"?"Awaiting vendor":submission.workflow_status??submission.status} /><button className="button button-secondary" onClick={() => setOverrideOpen(true)} disabled={!isLatest || ["processing","processing_failed","draft","duplicate_candidate"].includes(state) || (submission.run_events ?? []).some(event => event.status === "running")}><ArrowDownUp size={15} />Reviewer decision</button>{state==="draft"&&<Link className="button button-primary" to={`/submit/${encodeURIComponent(id)}`}>Resume draft</Link>}</div></div>
      {!isLatest&&submission.latest_submission_id && <div className="notice notice-warn">This is a historical verification revision. <Link to={`/${submission.latest_status==="draft"?"submit":"submissions"}/${encodeURIComponent(submission.latest_submission_id)}`}>Open current case ({humanize(submission.latest_status)}) <ArrowRight size={14}/></Link></div>}
      <ReviewerExceptions submission={submission}/>
      {state==="duplicate_candidate" && <section className="panel form-panel"><h2>Existing vendor detected</h2><p>This application has not registered another vendor. Open the existing case and continue according to its status. Matching information is a potential duplicate, not permission to merge records.</p>
        {(submission.duplicate_candidates??[]).map(candidate=><div className="stage-row" key={candidate.case_id}><Badge value={candidate.status}/><div><b>Case {candidate.case_id}</b><small>{candidate.reasons.map(humanize).join(" · ")}</small></div><Link className="button button-secondary" to={`/${candidate.status==="draft"?"submit":"submissions"}/${encodeURIComponent(candidate.submission_id)}`}>{candidate.status==="approved"?"View existing approved vendor":candidate.status==="processing"?"View current progress":candidate.status==="draft"?"Resume draft":"Open existing case"}</Link></div>)}
      </section>}
      {recoveryNeeded && <div className="notice notice-warn"><div><b>Verification processing incomplete</b><p>{submission.saved_document_count??0} of {docs.length} document readings saved. Technical failures are separate from document validation results. Recover processing before requesting corrections.</p>{technicalFailures.map(failure=><p key={failure.document_id}><b>{humanize(failure.slot)}</b>: {failure.message} ({humanize(failure.category)} · {failure.attempt_count} recorded attempts)</p>)}</div></div>}
      {!resubmitLink && (canChange||canRerun) && <section className="panel form-panel lifecycle-panel">
        <div className="panel-heading"><div><h2>Continue vendor case</h2><p>Each new verification is retained as a revision of case {submission.case_id??id}.</p></div></div>
        <p>{state==="approved"?"This vendor is already approved. Re-verification is an explicit reviewer action, not a new registration.":state==="rejected"?"An authorized reviewer can reopen the rejected case with a recorded reason.":"Replace individual documents or rerun verification using the files already on record."}</p>
        <label className="field"><span>Reason for correction or re-verification</span><input value={revisionReason} onChange={e=>setRevisionReason(e.target.value)} placeholder="e.g. Updated bank signature or retest extraction"/></label>
        {revisionError&&<ErrorNotice message={revisionError}/>}
        <div className="form-submit-row">{canRecover&&<button type="button" className="button button-primary" disabled={revisionBusy} onClick={()=>void openRevision("recover")}><RefreshCw size={15}/>Reprocess failed documents</button>}{canChange&&<button type="button" className="button button-secondary" disabled={revisionBusy} onClick={()=>void openRevision("replace")}><Upload size={15}/>{state==="rejected"?"Reopen rejected case":"Replace documents"}</button>}{canRerun&&<button type="button" className="button button-primary" disabled={revisionBusy} onClick={()=>void openRevision("rerun")}><RefreshCw size={15}/>{revisionBusy?"Opening…":"Rerun verification"}</button>}</div>
        <p className="muted-copy">Recovery retains completed document readings and processes only failed or unfinished documents. Replacement reuses unchanged evidence. Rerun reads all saved files again (bypasses extraction cache).</p>
      </section>}
      {metadata.declaration_source === "vendor_form" && <section className="panel form-panel"><div className="panel-heading"><div><h2>Vendor form declarations</h2><p>Read from the completed form, not copied from supporting evidence.</p></div></div><details className="extraction-detail"><summary>View extracted declarations and provenance</summary><pre>{JSON.stringify(Object.fromEntries(Object.entries(metadata).filter(([key]) => ["legal_name", "pan", "gstins", "cin", "ifsc", "account_number", "bank_holder", "state_declared", "is_msme", "udyam_number", "entity_type", "declaration_provenance"].includes(key))), null, 2)}</pre></details></section>}
      <section className="panel live-stages">
        <div className="panel-heading"><div><h2>Execution timeline</h2><p>Committed backend events · refreshed every second</p></div><Badge value={submission.status} /></div>
        {(submission.run_events ?? []).length ? <div className="stage-list">{submission.run_events!.map(event => <div className="stage-row" key={event.id}><span className={`check-status ${statusTone(event.status)}`}>{event.status === "running" ? <LoaderCircle size={16} className="spin" /> : event.status === "failed" ? <X size={16} /> : <Check size={16} />}</span><div><b>{humanize(event.stage)}</b><p>{event.message}</p><small>{dateLabel(event.started_at)}{event.duration_ms != null && ` · ${(event.duration_ms / 1000).toFixed(2)}s`}</small></div><Badge value={event.status} /></div>)}</div> : <p className="muted-copy">No live events recorded for this run.</p>}
        {submission.status === "processing_failed" && <div className="notice notice-warn">Verification was interrupted or failed. Reopen or rerun this case using its saved documents; no automatic approval was made.</div>}
      </section>
      <FeedbackPanel key={id} submission={submission} onUpdated={setSubmission}
        findings={canRerun && state !== "processing_failed" ? checks.filter(c => ["fail","review"].includes(c.status)) : []} />
      <section className="panel communication-panel"><div className="panel-heading"><div><h2>Vendor communication</h2><p>Notifications, corrections, reminders and escalation history</p></div></div>
        {(submission.vendor_messages ?? []).length ? <div className="stage-list">{submission.vendor_messages!.map(message => <details className="message-row" key={message.id}><summary><span><b>{message.subject}</b><small>{message.recipient || "No contact email"} · {dateLabel(message.created_at)}</small></span><Badge value={message.status} /></summary><pre>{message.body}</pre></details>)}</div> : <p className="muted-copy">No notification recorded yet.</p>}
      </section>
      <section className="panel run-relations">
        <div className="panel-heading"><div><h2>Resubmission & lineage</h2><p>Scoped vendor uploads and submission family</p></div><span className="soft-icon"><RefreshCw size={16} /></span></div>
        <div className="run-relation-body">
          <div className="lineage-block"><b>Submission lineage</b>
            {parentId ? <div className="lineage-link"><span>Parent submission</span><Link className="quiet-link" to={`/submissions/${encodeURIComponent(parentId)}`}>#{parentId}<ArrowRight size={13} /></Link></div> : <p className="muted-copy">This is the original submission.</p>}
            {childIds.length > 0 && <div className="lineage-children"><span>Child submissions</span>{childIds.map((child) => <div className="lineage-link" key={child.id}><Link className="quiet-link" to={`/submissions/${encodeURIComponent(child.id)}`}>#{child.id} {child.status && <Badge value={child.status} />}<ArrowRight size={13} /></Link><button className="text-button" onClick={() => void loadDiff(child.id)}>Compare before / after</button></div>)}</div>}
            {parentId && !diff && <button className="text-button lineage-current-diff" onClick={() => void loadDiff(id)}>Compare this run with its parent</button>}
          </div>
          {canGenerateLink && <div className="link-block"><b>Scoped vendor resubmission</b><p>Vendors can replace only flagged document slots. Other verified documents stay locked and are retained.</p>{canManuallyGenerateLink && <div className="scoped-link-controls"><input aria-label="Reviewer name for resubmission link" value={linkReviewer} onChange={(event) => setLinkReviewer(event.target.value)} /><button className="button button-secondary" onClick={() => void createLink()} disabled={linkLoading}>{linkLoading ? <LoaderCircle className="spin" size={15} /> : <Plus size={15} />}{linkLoading ? "Creating…" : "Generate Scoped Resubmission Link"}</button></div>}
            {linkError && <p className="inline-error">{linkError}</p>}
            {resubmitLink && <div className="generated-link"><div className="copy-link-row"><input aria-label="Copyable scoped resubmission URL" readOnly value={portalUrl} onFocus={(event) => event.currentTarget.select()} /><button className="button button-secondary" onClick={() => void copyLink()}><Copy size={14} />{linkCopied ? "Copied" : "Copy URL"}</button></div><a className="direct-open-link" href={portalUrl} target="_blank" rel="noreferrer">Open vendor portal <ArrowUpRight size={13} /></a><small>Expires {dateLabel(resubmitLink.expires_at)}</small><div className="slot-scope"><b>Flagged slots</b>{resubmitLink.required_slots.length ? resubmitLink.required_slots.map((slot) => <span key={slot}><strong>{humanize(slot)}</strong>{(resubmitLink.slot_reasons[slot] ?? []).map((reason, index) => <small key={`${reason}-${index}`}>{reason}</small>)}</span>) : <small>No required slots were returned.</small>}</div></div>}
          </div>}
        </div>
      </section>
      {(diff || diffLoading || diffError) && <section className="panel diff-panel"><div className="panel-heading"><div><h2>Before / after comparison</h2><p>{diff ? `Parent #${diff.parent_id} → child #${diff.child_id}` : "Comparing the parent and resubmitted run"}</p></div>{diff && <button className="icon-button" title="Close comparison" onClick={() => { setDiff(null); setDiffError(""); }}><X size={15} /></button>}</div>
        {diffLoading ? <Loading label="Loading comparison…" /> : diffError ? <div className="muted-copy">{diffError}</div> : diff && <>
          <div className="diff-status-transition"><span>Parent <b>#{diff.parent_id}</b> <Badge value={diff.parent_status} /></span><ArrowRight size={16} /><span>Child <b>#{diff.child_id}</b> <Badge value={diff.child_status} /></span><span className="diff-aop-badges">AOP <span className="aop-version-chip">v{diff.parent_aop_version ?? "—"}</span><ArrowRight size={12} /><span className="aop-version-chip">v{diff.child_aop_version ?? "—"}</span></span></div>
          <div className="diff-summary"><strong>{diff.docs_inherited_count} docs reused (0 AI calls) · {diff.docs_reprocessed_count} re-verified</strong><label className="hide-unchanged"><input type="checkbox" checked={hideUnchanged} onChange={(event) => setHideUnchanged(event.target.checked)} />Hide unchanged</label></div>
          <div className="diff-columns"><section><h3>Document changes <small>{visibleDocChanges.length}</small></h3>{visibleDocChanges.length ? <div className="table-wrap"><table className="diff-table"><thead><tr><th>DOCUMENT</th><th>CHANGE</th><th>BEFORE</th><th>AFTER</th><th>AI</th></tr></thead><tbody>{visibleDocChanges.map((change, index) => <tr key={`${change.doc_slot}-${index}`}><td>{humanize(change.doc_slot)}</td><td>{humanize(change.change_type)}</td><td>{change.old_filename ?? "—"}</td><td>{change.new_filename ?? "—"}</td><td>{change.ai_reprocessed ? "Re-verified" : "Reused"}</td></tr>)}</tbody></table></div> : <p className="muted-copy">{hideUnchanged ? "No changed documents. Turn off “Hide unchanged” to see reused documents." : "No document changes returned."}</p>}</section>
            <section><h3>Check changes <small>{visibleCheckChanges.length}</small></h3>{visibleCheckChanges.length ? <div className="table-wrap"><table className="diff-table"><thead><tr><th>CHECK</th><th>CHANGE</th><th>BEFORE</th><th>AFTER</th></tr></thead><tbody>{visibleCheckChanges.map((change, index) => <tr key={`${change.rule_code}-${index}`}><td><b>{change.category} · {change.rule_code}</b>{change.doc_slot && <small>{humanize(change.doc_slot)}</small>}</td><td>{humanize(change.change_type)}</td><td><Badge value={change.before_status ?? "—"} />{change.before_value != null && <small>{JSON.stringify(change.before_value)}</small>}</td><td><Badge value={change.after_status ?? "—"} />{change.after_value != null && <small>{JSON.stringify(change.after_value)}</small>}{change.after_detail && <small>{change.after_detail}</small>}</td></tr>)}</tbody></table></div> : <p className="muted-copy">{hideUnchanged ? "No changed checks. Turn off “Hide unchanged” to see unchanged checks." : "No check changes returned."}</p>}</section>
          </div>
        </>}
      </section>}
      <div className="run-progress"><div className="run-progress-top"><span><Activity size={16} />Verification checks</span><b>{checks.length} <small>of {checks.length} completed</small></b></div><div className="progress-track"><span style={{ width: `${checks.length ? Math.round(checks.length / checks.length * 100) : 0}%` }} /></div></div>
      <div className="run-grid"><section className="panel check-panel"><div className="panel-heading"><div><h2>Verification check matrix</h2><p>Evidence-based checks for this vendor</p></div><span className="count-pill">{checks.length} checks</span></div>
          {checks.length ? <div className="check-list">{checks.map((check, index) => <div className="check-row" key={check.id ?? `${check.name}-${index}`}><span className={`check-status ${statusTone(check.status)}`}>{/pass|approved|complete|success|verified/i.test(check.status) ? <Check size={15} /> : /fail|reject/i.test(check.status) ? <X size={15} /> : <Clock3 size={15} />}</span><div className="check-main"><b>{check.name ?? humanize(check.id)}</b><span>{check.message ?? check.details ?? "Check result available for review."}</span>{typeof check.evidence?.learned_from === "string" && <Link className="quiet-link" to={`/submissions/${encodeURIComponent(check.evidence.learned_from)}`}>Passed using approved learning · View source <ArrowRight size={13}/></Link>}{check.severity && <small className="check-severity">Severity: {humanize(check.severity)}</small>}{check.evidence && <details className="check-evidence"><summary>Evidence</summary><pre>{JSON.stringify(check.evidence, null, 2)}</pre></details>}</div>{check.confidence !== undefined && <span className="confidence">{Math.round(Number(check.confidence) <= 1 ? Number(check.confidence) * 100 : Number(check.confidence))}% <small>confidence</small></span>}<Badge value={check.status} /></div>)}</div> : <Empty title="Checks are starting" body="Check results will appear here as the run progresses." />}
        </section>
        <section className="panel documents-panel"><div className="panel-heading"><div><h2>Submitted documents</h2><p>Select a document to preview</p></div><span className="count-pill">{docs.length}</span></div>{docs.length ? <div className="run-doc-list">{docs.map((doc, index) => <button className={`run-doc ${selectedDoc?.id === doc.id ? "run-doc-active" : ""}`} key={doc.id ?? index} onClick={() => setSelectedDoc(doc)}><span className="run-doc-icon"><FileText size={16} /></span><span><b>{doc.filename ?? doc.name}</b><small>{technicalFailures.some(f=>f.document_id===doc.id)?"Technical extraction failure":doc.is_inherited?"Reused saved reading":(doc.stage2 as {source?:string}|undefined)?.source==="pending"?"Awaiting extraction":doc.content_type ?? "Submitted document"}</small></span><ArrowRight size={14} /></button>)}</div> : <p className="muted-copy">No document metadata returned for this run.</p>}</section>
      </div>
      <div className="run-lower"><section className="panel preview-panel"><div className="panel-heading"><div><h2>Document preview</h2><p>{selectedDoc ? selectedDoc.filename ?? selectedDoc.name : "Select a document above to inspect its evidence"}</p></div>{selectedDoc && <a className="quiet-link" href={api.documentFileUrl(selectedDoc.id)} target="_blank" rel="noreferrer">Open file <ArrowRight size={14} /></a>}</div><DocumentPreview doc={selectedDoc} />{selectedDoc && selectedDoc.stage2 != null && <details className="extraction-detail"><summary>Extraction output and retry history</summary><pre>{JSON.stringify(selectedDoc.stage2, null, 2)}</pre></details>}</section>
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

function dryRunData(value: unknown) {
  const report = value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
  const cases = Array.isArray(report.cases)
    ? report.cases.filter((item): item is Record<string, unknown> => Boolean(item) && typeof item === "object" && !Array.isArray(item))
    : [];
  const count = (key: string, classification: string) => typeof report[key] === "number"
    ? Number(report[key])
    : cases.filter((item) => String(item.classification ?? "").toLowerCase() === classification).length;
  const changedCases = cases.filter((item) => {
    const checks = Array.isArray(item.changed_checks) ? item.changed_checks : [];
    return String(item.classification ?? "").toLowerCase() !== "unchanged" || checks.length > 0;
  });
  return {
    improved: count("improved_count", "improved"),
    unchanged: count("unchanged_count", "unchanged"),
    regressions: count("regression_count", "regression"),
    total: typeof report.total_replayed === "number" ? report.total_replayed : cases.length,
    changedCases,
  };
}

function DryRunSummary({ report }: { report: unknown }) {
  const summary = dryRunData(report);
  return <div className="dry-run-report">
    <div className="dry-run-counts">
      <span className="dry-run-count improved"><b>{summary.improved}</b> improved</span>
      <span className="dry-run-count unchanged"><b>{summary.unchanged}</b> unchanged</span>
      <span className="dry-run-count regression"><b>{summary.regressions}</b> regressions</span>
      <span className="dry-run-total">{summary.total} replayed</span>
    </div>
    <details className="dry-run-cases"><summary>Changed cases ({summary.changedCases.length})</summary>
      {summary.changedCases.length ? <div className="dry-run-case-list">{summary.changedCases.map((testCase, index) => {
        const submissionId = String(testCase.submission_id ?? "");
        const changedChecks = Array.isArray(testCase.changed_checks) ? testCase.changed_checks : [];
        return <article className="dry-run-case" key={`${submissionId}-${index}`}><div className="dry-run-case-heading"><span><b>{String(testCase.legal_name ?? "Vendor case")}</b>{submissionId && <small>#{submissionId}</small>}</span><Badge value={String(testCase.classification ?? "Unknown")} /><span className="dry-case-status"><Badge value={String(testCase.old_status ?? "Unknown")} /><ArrowRight size={12} /><Badge value={String(testCase.new_status ?? "Unknown")} /></span></div>
          {changedChecks.length > 0 && <ul>{changedChecks.map((change, changeIndex) => {
            const delta = change && typeof change === "object" ? change as Record<string, unknown> : {};
            return <li key={`${String(delta.rule_code ?? "check")}-${changeIndex}`}><b>{String(delta.rule_code ?? "Changed check")}</b><span>{formatProposalValue(delta.before)} → {formatProposalValue(delta.after)}</span></li>;
          })}</ul>}
        </article>;
      })}</div> : <p className="muted-copy">No changed cases in this dry run.</p>}
    </details>
  </div>;
}

function FeedbackPanel({submission, findings, onUpdated}: {
  submission: Submission; findings: CheckResult[]; onUpdated: (next: Submission) => void;
}) {
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState("");
  const history = submission.feedback ?? [];
  if (!findings.length && !history.length) return null;
  async function send(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    setBusy(true);
    setError("");
    try {
      onUpdated(await api.feedback(submission.id, {
        check_code: String(data.get("finding")), reviewer_name: String(data.get("reviewer")),
        reason: String(data.get("reason")),
      }));
      form.reset();
    } catch (err) { setError((err as Error).message); }
    finally { setBusy(false); }
  }
  return <section className="panel form-panel">
    <div className="panel-heading"><div><h2>Reviewer feedback</h2>
      <p>Feedback leaves the decision unchanged. Proposed changes require AOP approval.</p></div></div>
    {findings.length > 0 && <form onSubmit={send}>
      <div className="input-grid">
        <label className="field"><span>Exception</span><select name="finding" required>
          {findings.map(c => <option key={c.id} value={c.name}>{humanize(c.name)} · {c.message}</option>)}
        </select></label>
        <label className="field"><span>Reviewer name</span><input name="reviewer" required maxLength={120} defaultValue="Zamp Operations"/></label>
      </div>
      <label className="field"><span>What did you verify?</span>
        <textarea name="reason" required maxLength={2000} rows={2} placeholder="For example, I verified the flagged name as this vendor’s trading alias."/>
        <small>Gemini receives your note and finding. Omit sensitive identifiers.</small>
      </label>
      {error && <ErrorNotice message={error}/>}
      <button className="button button-secondary" disabled={busy}>{busy ? "Analyzing…" : "Save and analyze feedback"}</button>
    </form>}
    <div aria-live="polite">{history.map(item => <div className="stage-row" key={item.created_at}>
      <div><b>{item.analysis.root_cause ? humanize(item.analysis.root_cause) : "Analysis unavailable"}</b>
        <small>{humanize(item.analysis.source)} · {item.reviewer_name} · {dateLabel(item.created_at)} · {humanize(item.check_code ?? item.decision ?? "")}</small>
        <p>{item.reason}</p><p>{item.analysis.explanation}</p>
        <p><strong>Recommendation</strong> · {item.analysis.recommended_improvement}</p>
        {item.proposal_status === "DRAFT" && item.proposal_id
          ? <Link className="quiet-link" to={`/aop#${encodeURIComponent(item.proposal_id)}`}>Review proposed learning <ArrowRight size={13}/></Link>
          : <small>{item.proposal_status === "MERGED" ? "Approved in AOP" : item.proposal_status === "DISCARDED" ? "Rejected in AOP" : "No policy change proposed"}</small>}
      </div>
    </div>)}</div>
  </section>;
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
  return   <div className="modal-backdrop" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}><form className="modal" onSubmit={(e) => void save(e)}><div className="modal-title"><span className="section-icon"><ArrowDownUp size={17} /></span><div><h2>Record reviewer decision</h2><p>Submission #{submissionId}</p></div><button type="button" className="icon-button" aria-label="Close" onClick={onClose}><X size={17} /></button></div><div className="notice notice-warn"><ShieldAlert size={17} />This decision applies to the submission and will be recorded in its audit trail.</div><label className="field"><span>Decision</span><select value={decision} onChange={(e) => setDecision(e.target.value as typeof decision)}><option value="APPROVED">Approved</option><option value="REJECTED">Rejected</option><option value="PENDING_RESUBMIT">Pending resubmission</option></select></label><label className="field"><span>Reviewer name <i>*</i></span><input required value={reviewerName} onChange={(e) => setReviewerName(e.target.value)} /></label><label className="field"><span>Reason <i>*</i></span><textarea rows={3} required value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Explain why this reviewer decision is needed…" /></label><p className="muted-copy">Gemini analyzes your reason after you save. Omit sensitive identifiers. Review suggested changes in AOP.</p><label className="field field-check"><input type="checkbox" checked={saveAlias} onChange={(e) => setSaveAlias(e.target.checked)} /><span>Suggest verified aliases for this vendor only</span></label>{saveAlias && <><p className="muted-copy">The active AOP remains unchanged until an authorized reviewer merges the proposal.</p><label className="field"><span>Alias legal name</span><input value={aliasLegalName} onChange={(e) => setAliasLegalName(e.target.value)} /></label><label className="field"><span>Alias bank holder</span><input value={aliasBankHolder} onChange={(e) => setAliasBankHolder(e.target.value)} /></label></>}{error && <ErrorNotice message={error} />}<div className="modal-actions"><button type="button" className="button button-secondary" onClick={onClose}>Cancel</button><button className="button button-primary" disabled={saving}>{saving ? <LoaderCircle className="spin" size={15} /> : <Check size={15} />}{saving ? "Saving…" : "Record decision"}</button></div></form></div>;
}

function proposalHasRegressions(value: unknown): boolean {
  const visit = (entry: unknown, depth: number): boolean => {
    if (depth > 6 || !entry || typeof entry !== "object") return false;
    if (Array.isArray(entry)) return entry.some((item) => visit(item, depth + 1));
    const report = entry as Record<string, unknown>;
    for (const [key, nested] of Object.entries(report)) {
      if (/regress|worsen|new_fail/i.test(key)) {
        if (nested === true || (typeof nested === "number" && nested > 0)) return true;
        if (typeof nested === "string" && nested.trim() && !/^(none|false|0)$/i.test(nested.trim()) && !/\bno regressions?\b|\bwithout regressions?\b/i.test(nested)) return true;
        if (Array.isArray(nested) && nested.length > 0) return true;
        if (nested && typeof nested === "object" && visit(nested, depth + 1)) return true;
      }
      if (/status|result|outcome/i.test(key) && typeof nested === "string" && /regress|worsen|new.fail/i.test(nested)) return true;
      if (nested && typeof nested === "object" && visit(nested, depth + 1)) return true;
    }
    return false;
  };
  return visit(value, 0);
}

function formatProposalValue(value: unknown): string {
  if (value === undefined || value === null || value === "") return "Not provided";
  if (typeof value === "string") return value;
  try { return JSON.stringify(value, null, 2) ?? String(value); }
  catch { return String(value); }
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
    <PageHeading eyebrow="POLICY · VERIFICATION CONFIGURATION" title="AOP policy" description="Review active rules, propose policy updates, and safely approve versioned changes." action={<button className="button button-secondary" onClick={() => void load()}><RefreshCw size={15} />Refresh policy</button>} />
    {error && <ErrorNotice message={error} retry={() => void load()} />}
    {active && <div className="aop-banner"><span className="aop-banner-icon"><Shield size={20} /></span><div><b>{String(active.name ?? active.title ?? "Active operating policy")}</b><p>Version {String(active.version ?? active.id ?? "current")}{active.effective_at || active.created_at ? ` · Effective ${dateLabel(String(active.effective_at ?? active.created_at))}` : ""}{active.created_by ? ` · Updated by ${String(active.created_by)}` : ""}{active.change_reason ? ` · ${active.change_reason}` : ""}</p></div><span className="policy-readonly"><span />ACTIVE</span></div>}
    <section className="panel aop-panel"><div className="panel-heading"><div><h2>Active AOP aliases</h2><p>New aliases apply only to the source vendor’s PAN</p></div><span className="soft-icon"><SlidersHorizontal size={17} /></span></div>
      {loading ? <Loading label="Loading AOP policy…" /> : error ? null : <div className="aop-alias-grid">{aliasGroups.map((group) => <section className="aop-alias-group" key={group.name}><div className="aop-alias-heading"><b>{group.name}</b><span>{group.values.length}</span></div>{group.values.length ? <ul>{group.values.map((alias) => <li key={alias}>{alias}</li>)}</ul> : <p>No aliases configured.</p>}</section>)}</div>}
    </section>
    <ProposalWorkspace onMerged={() => void load()} />
    {!loading && !error && rules.length > 0 && <section className="panel aop-history-panel"><div className="panel-heading"><div><h2>Policy rules</h2><p>{rules.length} {rules.length === 1 ? "rule" : "rules"} configured</p></div></div><div className="aop-list">{rules.map((rule, index) => <article className="aop-row" key={rule.id ?? index}><span className="aop-index">{String(index + 1).padStart(2, "0")}</span><div className="aop-rule"><b>{rule.name ?? rule.check ?? humanize(rule.id)}</b><p>{rule.description ?? "Rule provided by the active policy."}</p></div></article>)}</div></section>}
    {!loading && !error && policy && <section className="panel aop-history-panel"><div className="panel-heading"><div><h2>AOP version history</h2><p>{policy.history.length} previous {policy.history.length === 1 ? "version" : "versions"}</p></div><History size={17} className="heading-muted-icon" /></div>
      {policy.history.length ? <div className="aop-list">{policy.history.map((version, index) => <article className="aop-row" key={version.id ?? version.version ?? index}><span className="aop-index">{String(index + 1).padStart(2, "0")}</span><div className="aop-rule"><b>{String(version.name ?? `AOP version ${version.version ?? version.id ?? "—"}`)}</b><p>Version {String(version.version ?? version.id ?? "—")}{version.created_at || version.effective_at ? ` · ${dateLabel(String(version.created_at ?? version.effective_at))}` : ""}{version.created_by ? ` · ${String(version.created_by)}` : ""}</p>{version.change_reason && <p>{String(version.change_reason)}</p>}{version.aliases && <details className="aop-version-details"><summary>View alias snapshot</summary><span>Legal: {version.aliases.legal_names?.join(", ") || "None"}</span><span>Bank holders: {version.aliases.bank_holders?.join(", ") || "None"}</span></details>}</div><span className="count-pill">{(version.aliases?.legal_names?.length ?? 0) + (version.aliases?.bank_holders?.length ?? 0)} aliases</span></article>)}</div> : <Empty title="No previous versions" body="The API returned no earlier AOP versions." />}
    </section>}
    <div className="aop-footnote"><CircleHelp size={16} /><span>Proposals are dry-run before merge. Regressions require explicit reviewer acknowledgement.</span></div>
  </>;
}

function ProposalWorkspace({ onMerged }: { onMerged: () => void }) {
  const [drafts, setDrafts] = useState<AopProposal[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [actionMessage, setActionMessage] = useState("");
  const [reviewerName, setReviewerName] = useState("Zamp Operations");
  const [overrideNote, setOverrideNote] = useState("");
  const [sourceSubmissionId, setSourceSubmissionId] = useState("");
  const [busyId, setBusyId] = useState("");
  const [acknowledgements, setAcknowledgements] = useState<Record<string, boolean>>({});
  const [discardReasons, setDiscardReasons] = useState<Record<string, string>>({});
  const loadDrafts = useCallback(async () => {
    setLoading(true);
    setError("");
    try { setDrafts(await api.aopProposals("DRAFT")); }
    catch (err) { setError((err as Error).message); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => { void loadDrafts(); }, [loadDrafts]);
  useEffect(() => {
    if (loading || !window.location.hash) return;
    const proposalId = decodeURIComponent(window.location.hash.slice(1));
    const timer = window.setTimeout(() => document.getElementById(proposalId)?.scrollIntoView({ behavior: "smooth", block: "start" }), 0);
    return () => window.clearTimeout(timer);
  }, [drafts, loading]);
  const createProposal = async (event: FormEvent) => {
    event.preventDefault();
    if (!reviewerName.trim() || !overrideNote.trim()) {
      setError("Enter a reviewer name and describe the verified override.");
      return;
    }
    setBusyId("new"); setError(""); setActionMessage("");
    try {
      const proposal = await api.proposeAop({
        reviewer_name: reviewerName.trim(),
        override_note: overrideNote.trim(),
        ...(sourceSubmissionId.trim() ? { source_submission_id: sourceSubmissionId.trim() } : {}),
      });
      setDrafts((previous) => [proposal, ...previous.filter((item) => item.id !== proposal.id)]);
      setOverrideNote("");
      setSourceSubmissionId("");
      setActionMessage("Proposal created. Review and dry-run it before merging.");
    } catch (err) { setError((err as Error).message); }
    finally { setBusyId(""); }
  };
  const runDryRun = async (proposal: AopProposal) => {
    setBusyId(proposal.id); setError(""); setActionMessage("");
    try {
      const updated = await api.dryRunProposal(proposal.id, proposal);
      setDrafts((previous) => previous.map((item) => item.id === proposal.id ? updated : item));
      setActionMessage(`Dry run complete for proposal ${proposal.id}.`);
    } catch (err) { setError((err as Error).message); }
    finally { setBusyId(""); }
  };
  const merge = async (proposal: AopProposal) => {
    if (!reviewerName.trim()) { setError("Enter the reviewer name before merging."); return; }
    const regressions = proposalHasRegressions(proposal.dry_run_report);
    if (!proposal.dry_run_report) { setError("Run a dry-run review before merging this proposal."); return; }
    if (proposal.unsupported_reason) { setError("This proposal contains unsupported changes and cannot be merged."); return; }
    if (regressions && !acknowledgements[proposal.id]) { setError("Acknowledge the reported regressions before merging."); return; }
    setBusyId(proposal.id); setError(""); setActionMessage("");
    try {
      const updated = await api.mergeProposal(proposal.id, {
        reviewer_name: reviewerName.trim(),
        ...(regressions ? { acknowledge_regressions: true } : {}),
      }, proposal);
      setDrafts((previous) => /merge|applied|complete/i.test(updated.status)
        ? previous.filter((item) => item.id !== proposal.id)
        : previous.map((item) => item.id === proposal.id ? updated : item));
      setActionMessage(`Proposal ${proposal.id} merged${updated.merged_version == null ? "." : ` as AOP version ${updated.merged_version}.`}`);
      onMerged();
    } catch (err) { setError((err as Error).message); }
    finally { setBusyId(""); }
  };
  const discard = async (proposal: AopProposal) => {
    if (!reviewerName.trim()) { setError("Enter the reviewer name before discarding."); return; }
    setBusyId(proposal.id); setError(""); setActionMessage("");
    try {
      await api.discardProposal(proposal.id, {
        reviewer_name: reviewerName.trim(),
        ...(discardReasons[proposal.id]?.trim() ? { reason: discardReasons[proposal.id].trim() } : {}),
      }, proposal);
      setDrafts((previous) => previous.filter((item) => item.id !== proposal.id));
      setActionMessage(`Proposal ${proposal.id} discarded.`);
    } catch (err) { setError((err as Error).message); }
    finally { setBusyId(""); }
  };
  return <>
    <section className="panel proposal-composer">
      <div className="panel-heading"><div><h2>Propose an AOP update</h2><p>Capture an approved exception as a versioned policy proposal.</p></div><span className="soft-icon"><Plus size={17} /></span></div>
      <form className="proposal-form" onSubmit={(event) => void createProposal(event)}>
        <div className="input-grid"><label className="field"><span>Reviewer name <i>*</i></span><input required value={reviewerName} onChange={(event) => setReviewerName(event.target.value)} /></label><label className="field"><span>Source submission ID <small>(required for aliases)</small></span><input value={sourceSubmissionId} onChange={(event) => setSourceSubmissionId(event.target.value)} placeholder="e.g. submission ID" /></label></div>
        <label className="field"><span>Verified override note <i>*</i></span><textarea rows={3} required value={overrideNote} onChange={(event) => setOverrideNote(event.target.value)} placeholder="Explain the approved exception and the policy behavior it should change…" /></label>
        <div className="proposal-submit"><span>Proposals remain drafts until reviewed and merged.</span><button className="button button-primary" disabled={busyId === "new"}>{busyId === "new" ? <LoaderCircle className="spin" size={15} /> : <Plus size={15} />}{busyId === "new" ? "Creating…" : "Create proposal"}</button></div>
      </form>
    </section>
    <section className="panel proposal-drafts">
      <div className="panel-heading"><div><h2>Draft proposal review</h2><p>{drafts.length} {drafts.length === 1 ? "draft" : "drafts"} awaiting decision</p></div><button className="icon-button" title="Refresh draft proposals" onClick={() => void loadDrafts()}><RefreshCw size={15} /></button></div>
      {error && <div className="proposal-notice"><ErrorNotice message={error} retry={() => void loadDrafts()} /></div>}
      {actionMessage && <div className="proposal-notice"><div className="notice notice-success"><CheckCircle2 size={16} />{actionMessage}</div></div>}
      {loading ? <Loading label="Loading draft proposals…" /> : drafts.length ? <div className="proposal-list">{drafts.map((proposal) => {
        const regressions = proposalHasRegressions(proposal.dry_run_report);
        const hasDryRun = proposal.dry_run_report !== undefined && proposal.dry_run_report !== null;
        const canMerge = hasDryRun && !proposal.unsupported_reason && (!regressions || acknowledgements[proposal.id]);
        return <article className="proposal-card" id={proposal.id} key={proposal.id}>
          <div className="proposal-card-heading"><div><span className="aop-index">{String(proposal.base_version)}</span><div><b>Proposal #{proposal.id}</b><p>Base version {String(proposal.base_version)} · {dateLabel(proposal.created_at)}</p></div></div><Badge value={proposal.status} /></div>
          <p className="proposal-note">{proposal.override_note}</p>
          <div className="proposal-meta"><span>Reviewer: <b>{proposal.reviewer_name || "—"}</b></span>{proposal.source_submission_id && <Link className="quiet-link" to={`/submissions/${encodeURIComponent(proposal.source_submission_id)}`}>Source #{proposal.source_submission_id}<ArrowRight size={13} /></Link>}</div>
          {proposal.unsupported_reason && <div className="notice notice-warn"><ShieldAlert size={16} />Unsupported: {proposal.unsupported_reason}</div>}
          {proposal.ai_rationale && <div className="proposal-rationale"><b>Proposal rationale</b><p>{proposal.ai_rationale}</p></div>}
          <div className="proposal-review-grid"><details open><summary>Proposed patch</summary><pre>{formatProposalValue(proposal.proposed_patch)}</pre></details><details><summary>Proposed configuration</summary><pre>{formatProposalValue(proposal.proposed_config)}</pre></details><details><summary>Diff summary</summary><pre>{formatProposalValue(proposal.diff_summary)}</pre></details></div>
          <div className="dry-run-section"><div className="dry-run-heading"><div><b>Dry-run summary</b><small>{hasDryRun ? "Check the proposed changes against the reviewer note before merging." : "Required before the proposal can be merged."}</small></div><button className="button button-secondary" onClick={() => void runDryRun(proposal)} disabled={busyId === proposal.id}>{busyId === proposal.id ? <LoaderCircle className="spin" size={14} /> : <RefreshCw size={14} />}{busyId === proposal.id ? "Working…" : "Run dry-run"}</button></div>
            {hasDryRun ? <DryRunSummary report={proposal.dry_run_report} /> : <p className="muted-copy">No dry-run report is available yet.</p>}
            {regressions && <label className="field field-check regression-ack"><input type="checkbox" checked={Boolean(acknowledgements[proposal.id])} onChange={(event) => setAcknowledgements((previous) => ({ ...previous, [proposal.id]: event.target.checked }))} /><span>I reviewed and acknowledge the regressions reported by this dry run.</span></label>}
          </div>
          <div className="proposal-actions"><label className="discard-reason"><span className="sr-only">Optional discard reason</span><input value={discardReasons[proposal.id] ?? ""} onChange={(event) => setDiscardReasons((previous) => ({ ...previous, [proposal.id]: event.target.value }))} placeholder="Optional discard reason" /></label><button className="button button-secondary" onClick={() => void discard(proposal)} disabled={busyId === proposal.id}><X size={14} />Reject</button><button className="button button-primary" onClick={() => void merge(proposal)} disabled={busyId === proposal.id || !canMerge}><Check size={14} />Approve and merge</button></div>
          {!hasDryRun && <small className="proposal-gate">A dry run is required before merge.</small>}{regressions && !acknowledgements[proposal.id] && <small className="proposal-gate">Regression acknowledgement is required before merge.</small>}
        </article>;
      })}</div> : !error && <Empty title="No draft proposals" body="AOP proposals created from reviewer overrides will appear here for review." />}
    </section>
  </>;
}

export default App;
