import { HistoricalChart } from "@/components/historical-chart";

export default function StockAnalysisPage() {
  return (
    <div className="page-stack">
      <section className="page-heading">
        <div>
          <p className="eyebrow">COMPANY RESEARCH</p>
          <h1>Research workspace</h1>
          <p className="muted">
            Investigate a supported instrument with historical calculations, linked news, and clearly labeled source gaps.
          </p>
        </div>
      </section>
      <HistoricalChart mode="analysis" />
    </div>
  );
}
