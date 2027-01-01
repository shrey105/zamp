import { BadgeCheck, Building2, ChartNoAxesCombined, FileCheck2, Landmark, Scale, ShieldCheck, Truck, Upload } from "lucide-react";

const guides = {
  onboarding: {
    Icon: Building2,
    title: "Why verify your business?",
    purpose: "We check that your company details, tax registrations and bank account belong to the same business so payments reach the right account.",
    tip: "If a document needs correction, open the application below and replace just the files requested.",
    areas: [
      {Icon: Building2, title: "Business identity", text: "Your legal name and registration details on the incorporation certificate and vendor form."},
      {Icon: BadgeCheck, title: "Tax registration", text: "Your company PAN and GST certificates, plus MSME documents if applicable."},
      {Icon: Landmark, title: "Bank details", text: "The account holder, account number and IFSC on your cancelled cheque and bank letter."},
      {Icon: FileCheck2, title: "Forms and signatures", text: "Required details, signatures and stamps on your vendor form and agreement."},
    ],
  },
  risk: {
    Icon: ShieldCheck,
    title: "Why assess risk?",
    purpose: "Before taking on a contract, check what could disrupt delivery or affect your ability to meet your commitments.",
    tip: "Gemini reviews your documents and links its findings to the source pages so you can see what needs attention.",
    areas: [
      {Icon: ChartNoAxesCombined, title: "Financial health", text: "Revenue trends, debt, cash flow and credit rating."},
      {Icon: Scale, title: "Legal and compliance", text: "Insurance coverage, policy expiry and declared legal disputes."},
      {Icon: Truck, title: "Operational readiness", text: "Relevant experience, delivery performance and plans for disruptions."},
      {Icon: BadgeCheck, title: "Reputation", text: "Client references and concerns disclosed in your declaration."},
    ],
  },
};

export default function VendorGuide({page}: {page: keyof typeof guides}) {
  const {Icon, title, purpose, tip, areas} = guides[page];
  return (
    <section className={`panel vendor-guide vendor-guide-${page}`} aria-label={title}>
      <div className="guide-purpose">
        <Icon size={28} aria-hidden="true"/>
        <h2>{title}</h2>
        <p>{purpose}</p>
        <p>{tip}</p>
      </div>
      <div className="guide-scope">
        <h2>What we look at</h2>
        <ul>
          {areas.map(({Icon, title, text}) => <li key={title}>
            <span><Icon size={19} aria-hidden="true"/></span>
            <div><h3>{title}</h3><p>{text}</p></div>
          </li>)}
        </ul>
      </div>
    </section>
  );
}
