import { CompanyDirectory } from "@/components/company-directory";

export default function CompaniesPage() {
  return (
    <div className="page-stack">
      <section className="page-heading">
        <div>
          <p className="eyebrow">COMPANY INTELLIGENCE</p>
          <h1>Companies</h1>
          <p className="muted">
            Find an instrument supported by your configured data source and open its sourced research workspace.
          </p>
        </div>
      </section>

      <CompanyDirectory />

      <section className="coverage-grid" aria-label="Company data coverage">
        <article className="section-card coverage-card">
          <span className="coverage-state provider-dependent">PROVIDER-DEPENDENT</span>
          <h2>Daily market history</h2>
          <p>Historical candles and calculations are available only when the selected provider supports the instrument.</p>
        </article>
        <article className="section-card coverage-card">
          <span className="coverage-state unavailable">SOURCE NOT CONNECTED</span>
          <h2>Financial statements</h2>
          <p>Revenue, earnings, cash flow, balance sheets, and valuation multiples are not available in this build.</p>
        </article>
        <article className="section-card coverage-card">
          <span className="coverage-state unavailable">SOURCE NOT CONNECTED</span>
          <h2>Filings and ownership</h2>
          <p>Exchange filings, shareholding data, earnings documents, and verified competitor data are not integrated.</p>
        </article>
      </section>
      <p className="data-provenance">
        A provider appearing as configured does not guarantee coverage for a particular symbol. The symbol search and each research result show what that source actually returned.
      </p>
    </div>
  );
}
