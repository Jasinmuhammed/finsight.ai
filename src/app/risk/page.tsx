import { PortfolioWorkspace } from "@/components/portfolio-workspace";

export default function RiskIntelligencePage() {
  return (
    <div className="page-stack">
      <section className="page-heading">
        <div>
          <p className="eyebrow">RISK INTELLIGENCE</p>
          <h1>Portfolio risk</h1>
          <p className="muted">
            Review sourced historical volatility, drawdown, holdings exposure, and the assumptions behind each assessment.
          </p>
        </div>
      </section>
      <PortfolioWorkspace />
    </div>
  );
}
