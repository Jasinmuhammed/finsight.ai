import { DiscoveryWorkspace } from "@/components/discovery-workspace";

export default function DiscoveryPage() {
  return (
    <div className="page-stack">
      <section className="page-heading">
        <div>
          <p className="eyebrow">FINANCIAL DISCOVERY</p>
          <h1>Relationship investigation</h1>
          <p className="muted">
            Map company connections, formulate hypotheses, and attach source notes to your investigation.
          </p>
        </div>
      </section>
      <DiscoveryWorkspace />
    </div>
  );
}
