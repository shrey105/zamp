import { useEffect, useState, type FormEvent } from "react";
import { Link, Route, Routes, useNavigate, useParams } from "react-router-dom";
import { ArrowLeft, ArrowRight, FileText, LoaderCircle, Plus, ShieldAlert } from "lucide-react";
import "./risk.css";

const slots = [
  ["balance_sheet", "Audited balance sheets", "3 completed financial years, combined into one PDF"],
  ["profit_loss", "Profit & loss statements", "3 completed financial years, combined into one PDF"],
  ["cash_flow", "Cash flow statements", "3 completed financial years, combined into one PDF"],
  ["credit_report", "Credit report / rating", "Latest company rating, issued within 12 months"],
  ["insurance", "Insurance certificate", "Policy and expiry date"],
  ["risk_declaration", "Vendor risk declaration", "Compliance, litigation, experience, continuity, performance, adverse information and references"],
] as const;
const categories: Record<string,string> = {financial:"Financial", compliance_legal:"Compliance & legal", operational:"Operational", reputation:"Reputation"};
type Evidence = {slot:string; filename:string; page:number; chunk_id:string; quote:string; source:string};
type Fact = {value:string|number; evidence:Evidence};
type Finding = {summary:string; direction:"risk"|"strength"; evidence:Evidence[]};
type Category = {id:string; weight:number; score:number|null; known:number; total:number; reasoning:string; findings:Finding[]; mitigations:string[]; uncertainty:string[]; missing:string[]; evidence:Evidence[]};
type Decision = {recommendation:string; source:string; reasoning:string; conditions:string[]; escalation_reasons:string[]; deviation_note?:string; evidence:Evidence[]};
type Metrics = {by_financial_year:Record<string,Record<string,number|null>>; revenue_cagr_percent:number|null; operating_cash_flow_nonpositive_years:number|null; credit_report_age_days:number|null; insurance_days_remaining:number|null};
type Doc = {filename:string; status:string; message?:string; retrieval?:string; chunks?:number; retrieved_chunks?:number; ocr_pages?:number};
type Report = {overall_score:number|null; classification:string; coverage:number; provisional:boolean; categories:Category[]; missing:string[];
  limitations:string[]; decision:Decision; financial_metrics:Metrics; financial_years:number[]; facts:Record<string,Record<string,Fact>>; policy_version:string; model:string; as_of:string};
type Review = {reviewer_name:string; decision:string; comments:string; reviewed_at:string};
type Assessment = {id:string; vendor_name:string; status:string; documents:Record<string,Doc>; report:Report|null; review:Review|null; created_at:string; error?:string};

const fmt = (s: string) => s.replace(/_/g, " ");
const scoreText = (score:number|null) => score == null ? "—" : String(score);
const tone = (score:number|null) => score == null ? "neutral" : score <= 30 ? "good" : score <= 60 ? "warn" : "bad";
const decisionTone = (s?:string) => s==="recommended" ? "good" : s==="not_recommended" ? "bad" : s==="recommended_with_conditions" || s==="human_review_required" ? "warn" : "neutral";
const level = (s:number|null) => s == null ? "Unknown" : s <= 30 ? "Low" : s <= 60 ? "Medium" : "High";

async function riskRequest<T>(path = "", init?:RequestInit):Promise<T>{
  const response = await fetch("/api/risk-assessments" + path, init);
  if (!response.ok) {
    if(response.status === 401) window.dispatchEvent(new Event("zamp-auth-required"));
    const body = await response.json().catch(()=>({detail:"Risk assessment request failed."}));
    throw new Error(typeof body.detail === "string" ? body.detail : "Risk assessment request failed.");
  }
  return response.json();
}

function RiskError({message}:{message:string}) { return message ? <div role="alert" className="notice notice-error"><ShieldAlert size={17}/>{message}</div> : null; }
function RiskBadge({children,kind="neutral"}:{children:React.ReactNode;kind?:string}) {return <span className={"badge badge-"+kind}>{children}</span>}
function Busy({text}:{text:string}) {return <div className="risk-busy"><LoaderCircle size={18} className="spin"/>{text}</div>}
function Section({title,children}:{title:string;children:React.ReactNode}){return <section className="panel risk-section"><div className="panel-heading"><h2>{title}</h2></div><div className="risk-body">{children}</div></section>}

function History() {
  const [cases,setCases]=useState<Assessment[]>([]);
  const [error,setError]=useState("");
  const [loading,setLoading]=useState(true);
  useEffect(()=>{
    let active=true;
    let timer:ReturnType<typeof setTimeout>;
    async function load() {
      try {
        const rows=await riskRequest<Assessment[]>();
        if (!active) return;
        setCases(rows);
        if (rows.some(c=>c.status==="processing")) timer=setTimeout(load,2500);
      } catch (e) {if (active) setError((e as Error).message);}
      finally {if (active) setLoading(false);}
    }
    void load();
    return ()=>{active=false;clearTimeout(timer);};
  },[]);
  return <>
    <header className="page-heading"><div><h1>Vendor risk assessment</h1><p>Evaluate vendor credibility independently from onboarding verification.</p></div><Link to="new" className="button button-primary"><Plus size={15}/> New assessment</Link></header>
    <div className="risk-weight-grid">{Object.entries(categories).map(([key,name],i)=><div className="panel risk-weight" key={key}><span>{name}</span><strong>{[40,25,20,15][i]}%</strong><small>Policy weight</small></div>)}</div>
    <RiskError message={error}/>
    <Section title="Assessment history">
      {loading?<Busy text="Loading assessments…"/>:!cases.length?<div className="risk-empty"><FileText size={26}/><h3>No assessments yet</h3><p>Upload the six document sets to create an evidence-backed risk report.</p><Link to="new" className="button button-primary">Start assessment <ArrowRight size={14}/></Link></div>:
      <div className="table-wrap"><table><thead><tr><th>Vendor</th><th>Created</th><th>Risk level</th><th>Score</th><th>Risk decision</th><th></th></tr></thead><tbody>{cases.map(c=><tr key={c.id}><td><strong>{c.vendor_name}</strong></td><td>{new Date(c.created_at).toLocaleDateString()}</td><td><RiskBadge kind={c.report?.provisional?"warn":tone(c.report?.overall_score??null)}>{fmt(c.report?.classification??c.status)}</RiskBadge></td><td>{scoreText(c.report?.overall_score??null)}{c.report?.provisional&&" (provisional)"}</td><td>{c.review?<><RiskBadge kind="neutral">{fmt(c.review.decision)}</RiskBadge><small className="risk-decision-source">Reviewer</small></>:c.report?<><RiskBadge kind={decisionTone(c.report.decision.recommendation)}>{fmt(c.report.decision.recommendation)}</RiskBadge><small className="risk-decision-source">{c.report.decision.source==="gemini"?"Gemini":"Escalated"}</small></>:fmt(c.status)}</td><td><Link className="quiet-link" to={c.id}>Open report <ArrowRight size={12}/></Link></td></tr>)}</tbody></table></div>}
    </Section>
    <p className="risk-muted">AI-generated risk scores use illustrative guidelines, not an approved CBRE risk model.</p>
  </>;
}

function NewAssessment(){
  const navigate=useNavigate();
  const [vendor,setVendor]=useState("");
  const [files,setFiles]=useState<Record<string,File>>({});
  const [error,setError]=useState("");
  const [busy,setBusy]=useState(false);
  async function submit(e:FormEvent) {
    e.preventDefault();setError("");setBusy(true);
    try {
      const form=new FormData();form.append("vendor_name",vendor);
      Object.entries(files).forEach(([key,file])=>form.append(key,file));
      const result=await riskRequest<Assessment>("",{method:"POST",body:form});navigate("/risk/"+result.id);
    }catch(e){setError((e as Error).message)}finally{setBusy(false)}
  }
  return <>
    <Link to="/risk" className="quiet-link risk-back"><ArrowLeft size={14}/> Assessment history</Link>
    <header className="page-heading"><div><h1>New risk assessment</h1><p>Use the legal entity name printed on the documents. This does not create or modify a vendor onboarding submission.</p></div></header>
    <RiskError message={error}/>
    <form onSubmit={submit}>
      <Section title="Vendor details"><label className="field"><span>Full legal name</span><input value={vendor} onChange={e=>setVendor(e.target.value)} maxLength={200} required placeholder="e.g. Example Services Private Limited"/></label></Section>
      <Section title={"Supporting documents · "+Object.keys(files).length+"/6"}>
        <p className="risk-muted">Upload one PDF per slot. Multiple years can be combined within a document type. Missing evidence will keep the assessment incomplete.</p>
        <div className="risk-upload-grid">{slots.map(([key,title,description])=><label key={key} className="risk-upload"><FileText size={19}/><strong>{title}</strong><span>{description}</span><input aria-label={title} type="file" accept="application/pdf,.pdf" onChange={e=>{const file=e.target.files?.[0];setFiles(old=>{const next={...old};if(file) next[key]=file;else delete next[key];return next})}}/></label>)}</div>
      </Section>
      <div className="risk-actions"><Link className="button button-secondary" to="/risk">Cancel</Link><button disabled={busy||!vendor.trim()||!Object.keys(files).length} className="button button-primary" type="submit">{busy?<LoaderCircle className="spin" size={15}/>:<ArrowRight size={15}/>} {busy?"Submitting…":"Run risk assessment"}</button></div>
    </form>
  </>;
}

function EvidenceList({assessmentId,evidence}:{assessmentId:string;evidence:Evidence[]}) {
  return <div className="risk-evidence">{evidence.map((e,i)=><div key={e.chunk_id+":"+i}><a href={"/api/risk-assessments/"+assessmentId+"/documents/"+e.slot+"#page="+e.page} target="_blank" rel="noopener noreferrer" className="quiet-link">{e.filename} · page {e.page}</a>{e.source==="gemini_ocr"&&<span className="risk-muted"> · AI OCR</span>}<blockquote>{e.quote}</blockquote></div>)}</div>;
}

function ReviewerForm({item,update}:{item:Assessment;update:(item:Assessment)=>void}){
  const [name,setName]=useState(item.review?.reviewer_name??"");
  const [decision,setDecision]=useState(item.review?.decision??"request_information");
  const [comments,setComments]=useState(item.review?.comments??"");
  const [error,setError]=useState("");
  const [busy,setBusy]=useState(false);
  async function submit(e:FormEvent){e.preventDefault();setBusy(true);setError("");try{
    update(await riskRequest<Assessment>("/"+item.id+"/review",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({reviewer_name:name,decision,comments})}));
  }catch(e){setError((e as Error).message)}finally{setBusy(false)}}
  return <Section title="Resolve escalated assessment"><RiskError message={error}/>{item.review&&<div className="notice notice-success">Recorded decision: {fmt(item.review.decision)} · {new Date(item.review.reviewed_at).toLocaleString()}</div>}
    <form onSubmit={submit}>
      <div className="risk-review-grid"><label className="field">Reviewer name<input required maxLength={100} value={name} onChange={e=>setName(e.target.value)}/></label><label className="field">Risk decision<select value={decision} onChange={e=>setDecision(e.target.value)}><option value="request_information">Request more information</option><option value="accept_risk">Accept risk</option><option value="decline">Decline</option></select></label></div>
      <label className="field">Comments / decision rationale<textarea rows={3} required maxLength={3000} value={comments} onChange={e=>setComments(e.target.value)}/></label>
      <p className="risk-muted">This decision is separate from vendor onboarding approval.</p><button type="submit" className="button button-primary" disabled={busy}>{busy?"Saving…":"Save reviewer decision"}</button>
    </form></Section>;
}

function ReportView({item,update}:{item:Assessment;update:(item:Assessment)=>void}) {
  const report=item.report!;
  const decision=report.decision;
  const reviewNeeded=decision.recommendation==="human_review_required";
  const financialFields=[["balance_sheet","current_assets","Current assets"],["balance_sheet","current_liabilities","Current liabilities"],["balance_sheet","interest_bearing_debt","Interest-bearing debt"],["balance_sheet","equity","Equity"],["profit_loss","revenue","Revenue"],["profit_loss","net_profit","Net profit"],["cash_flow","operating_cash_flow","Operating cash flow"]];
  const metricRows=[["current_ratio","Current ratio"],["debt_to_equity","Debt / equity"],["net_margin_percent","Net margin (%)"]];
  const metrics=report.financial_metrics;
  return <>
    <section className="panel risk-decision">
      <div className="risk-decision-heading"><div><span className="risk-muted">{item.review?"Final reviewer decision":reviewNeeded?"Decision routed to reviewer":"Autonomous AI risk decision"}</span>
        <h2>{fmt(item.review?.decision??decision.recommendation)}</h2></div><RiskBadge kind={item.review?"neutral":decisionTone(decision.recommendation)}>{item.review?"Human reviewed":reviewNeeded?"Review required":"AI finalized"}</RiskBadge>
      </div>
      {item.review?<p>{item.review.comments}</p>:<p>{decision.reasoning}</p>}
      {item.review&&<p className="risk-muted">Original AI/system recommendation: {fmt(decision.recommendation)} — {decision.reasoning}</p>}
      {decision.deviation_note&&<p><strong>Decision rationale beyond risk-band guidance:</strong> {decision.deviation_note}</p>}
      {decision.conditions.length>0&&<><strong>Recommended conditions</strong><ul className="risk-missing">{decision.conditions.map((v,i)=><li key={i}>{v}</li>)}</ul></>}
      {decision.escalation_reasons.length>0&&<><strong>Escalation reasons</strong><ul className="risk-missing">{decision.escalation_reasons.map((v,i)=><li key={i}>{v}</li>)}</ul></>}
      {decision.evidence.length>0&&<details className="risk-check"><summary><strong>Decision evidence</strong><span className="quiet-link">View sources</span></summary><EvidenceList assessmentId={item.id} evidence={decision.evidence}/></details>}
    </section>
    <div className="risk-summary panel"><div><span className="risk-muted">Overall weighted risk score</span><div className={"risk-big risk-"+tone(report.overall_score)}>{scoreText(report.overall_score)}<span>/100</span></div><RiskBadge kind={report.provisional?"warn":tone(report.overall_score)}>{report.provisional?"Incomplete — no overall score":fmt(report.classification)+" risk"}</RiskBadge></div><div><strong>Evidence coverage · {report.coverage}%</strong><div className="risk-progress"><div style={{width:report.coverage+"%"}}/></div><p className="risk-muted">Gemini scores each category; Python calculates the 40/25/20/15 weighted result. Low 0–30 · Medium &gt;30–60 · High &gt;60–100</p><p className="risk-muted">Policy {report.policy_version} · {report.model} · As of {report.as_of}</p></div></div>
    <div className="risk-weight-grid">{report.categories.map(c=><div key={c.id} className="panel risk-weight"><span>{categories[c.id]} · {c.weight}%</span><strong className={"risk-"+tone(c.score)}>{scoreText(c.score)}<small>/100</small></strong><RiskBadge kind={c.score==null?"warn":tone(c.score)}>{c.score==null?"Not scored":level(c.score)}</RiskBadge><small>{c.known}/{c.total} required facts supported</small></div>)}</div>
    {report.missing.length>0&&<Section title="Missing or uncertain evidence"><ul className="risk-missing">{report.missing.map((m,i)=><li key={i}>{fmt(m)}</li>)}</ul></Section>}
    {report.categories.map(c=><Section key={c.id} title={categories[c.id]+" assessment"}>
      <p>{c.reasoning||"A category score is unavailable. Review the submitted evidence."}</p>
      {c.missing.length>0&&<ul className="risk-missing">{c.missing.map((m,i)=><li key={i}>{m}</li>)}</ul>}
      {c.uncertainty.length>0&&<div className="notice notice-warn">{c.uncertainty.join(" · ")}</div>}
      {c.findings.map((finding,i)=><details className="risk-check" key={i}><summary><span><strong>{finding.summary}</strong></span><RiskBadge kind={finding.direction==="risk"?"warn":"good"}>{finding.direction==="risk"?"Risk factor":"Strength"}</RiskBadge></summary><div className="risk-check-body"><EvidenceList assessmentId={item.id} evidence={finding.evidence}/></div></details>)}
      {c.mitigations.length>0&&<div className="risk-mitigations"><strong>Suggested mitigations</strong><ul className="risk-missing">{c.mitigations.map((m,i)=><li key={i}>{m}</li>)}</ul></div>}
    </Section>)}
    <Section title="Financial metrics · calculated by Python">
      <div className="table-wrap"><table><thead><tr><th>Metric</th>{report.financial_years.map(y=><th key={y}>FY {y}</th>)}</tr></thead><tbody>{metricRows.map(([field,label])=><tr key={field}><td>{label}</td>{report.financial_years.map(y=><td key={y}>{scoreText(metrics.by_financial_year[String(y)]?.[field]??null)}</td>)}</tr>)}</tbody></table></div>
      <div className="risk-metric-summary"><span>Revenue CAGR: <strong>{scoreText(metrics.revenue_cagr_percent)}{metrics.revenue_cagr_percent!=null?"%":""}</strong></span><span>Non-positive operating cash flow years: <strong>{scoreText(metrics.operating_cash_flow_nonpositive_years)}</strong></span><span>Credit report age: <strong>{scoreText(metrics.credit_report_age_days)} days</strong></span><span>Insurance expiry: <strong>{metrics.insurance_days_remaining == null ? "Unknown" : metrics.insurance_days_remaining < 0 ? `Expired ${-metrics.insurance_days_remaining} days ago` : `${metrics.insurance_days_remaining} days remaining`}</strong></span></div>
      <p className="risk-muted">A missing or undefined ratio is not zero. Expand reported amounts below to inspect source readings.</p>
      <div className="table-wrap"><table><thead><tr><th>Reported amount (INR)</th>{report.financial_years.map(y=><th key={y}>FY {y}</th>)}</tr></thead><tbody>{financialFields.map(([slot,field,label])=><tr key={field}><td>{label}</td>{report.financial_years.map(year=>{const fact=report.facts[slot]?.[field+":"+year];return <td key={year}>{fact?<details><summary>{Number(fact.value).toLocaleString("en-IN")}</summary><EvidenceList assessmentId={item.id} evidence={[fact.evidence]}/></details>:"—"}</td>})}</tr>)}</tbody></table></div>
    </Section>
    <Section title="Assessment limitations">{report.limitations.map(l=><p className="risk-muted" key={l}>{l}</p>)}</Section>
    {reviewNeeded&&<ReviewerForm item={item} update={update}/>}
  </>;
}

function Detail(){
  const {id}=useParams();
  const [item,setItem]=useState<Assessment|null>(null);
  const [error,setError]=useState("");
  useEffect(()=>{
    setItem(null);setError("");
    let cancelled=false;let timer:ReturnType<typeof setTimeout>;
    async function poll(){try{const c=await riskRequest<Assessment>("/"+id);if(cancelled)return;setItem(c);setError("");if(c.status==="processing")timer=setTimeout(poll,1500)}catch(e){if(!cancelled)setError((e as Error).message)}}
    void poll();return()=>{cancelled=true;clearTimeout(timer)}
  },[id]);
  return <>
    <Link to="/risk" className="quiet-link risk-back"><ArrowLeft size={14}/> Assessment history</Link>
    <RiskError message={error}/>
    {!item?(!error&&<Busy text="Loading report…"/>):<>
      <header className="page-heading"><div><h1>{item.vendor_name}</h1><p>Risk assessment · {new Date(item.created_at).toLocaleString()}</p></div><RiskBadge kind={item.status==="failed"?"bad":"neutral"}>{fmt(item.status)}</RiskBadge></header>
      {item.status==="processing"&&<div className="notice notice-warn"><LoaderCircle className="spin" size={17}/> {Object.values(item.documents).some(d=>d.status==="processing")?"Reading documents and retrieving evidence.":"Gemini is scoring risk and deciding the recommendation."} You can return to this report from history.</div>}
      {item.error&&<RiskError message={item.error}/>}
      <Section title="Document evidence"><div className="risk-documents">{slots.map(([slot,title])=>{const doc=item.documents[slot];return <div className="risk-doc" key={slot}><div><strong>{title}</strong>{doc&&<><a className="quiet-link" href={"/api/risk-assessments/"+item.id+"/documents/"+slot} target="_blank" rel="noopener noreferrer">{doc.filename}</a>{doc.retrieval&&<small>Retrieval: {fmt(doc.retrieval)}{doc.retrieved_chunks!==undefined&&" · "+doc.retrieved_chunks+"/"+doc.chunks+" chunks"}{doc.ocr_pages? " · "+doc.ocr_pages+" OCR pages":""}</small>}{doc.message&&<small>{doc.message}</small>}</>}</div><RiskBadge kind={doc?.status==="read"?"good":doc?.status==="processing"?"neutral":"warn"}>{fmt(doc?.status??"missing")}</RiskBadge></div>})}</div></Section>
      {item.report&&<ReportView item={item} update={setItem}/>}
    </>}
  </>;
}

export default function RiskAssessment(){return <Routes><Route index element={<History/>}/><Route path="new" element={<NewAssessment/>}/><Route path=":id" element={<Detail/>}/></Routes>}
