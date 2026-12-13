"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

const apiBase =
  process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000/api/v1";

type ProviderStatus = {
  provider: string;
  status: string;
  configured: boolean;
  health?: string;
  last_error?: string | null;
  capabilities?: { search?: boolean };
  universe_configured?: boolean;
  message: string;
};

type Instrument = {
  symbol: string;
  exchange: "NSE" | "BSE";
  name: string;
};

type ApiError = { detail?: string };

export function CompanyDirectory() {
  const [provider, setProvider] = useState<ProviderStatus | null>(null);
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<Instrument[]>([]);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    fetch(`${apiBase}/market-data/status`, { signal: controller.signal })
      .then(async (response) => {
        const payload = (await response.json()) as ProviderStatus | ApiError;
        if (!response.ok || !("configured" in payload)) {
          throw new Error(
            "detail" in payload && payload.detail
              ? payload.detail
              : `Provider status request failed (${response.status}).`,
          );
        }
        setProvider(payload);
      })
      .catch((requestError: unknown) => {
        if (!controller.signal.aborted) {
          setError(
            requestError instanceof Error
              ? requestError.message
              : "Provider status is unavailable.",
          );
        }
      });
    return () => controller.abort();
  }, []);

  useEffect(() => {
    const cleanQuery = query.trim();
    setResults([]);
    setMessage("");
    if (cleanQuery.length < 2) {
      setLoading(false);
      return;
    }
    if (
      provider?.configured === false &&
      !provider.capabilities?.search
    ) {
      setMessage(
        provider.message || "Instrument search is unavailable from the selected provider.",
      );
      setLoading(false);
      return;
    }

    const controller = new AbortController();
    const timeout = window.setTimeout(async () => {
      setLoading(true);
      setError("");
      try {
        const params = new URLSearchParams({ query: cleanQuery, limit: "12" });
        const response = await fetch(
          `${apiBase}/market-data/instruments/search?${params}`,
          { signal: controller.signal },
        );
        const payload = (await response.json()) as Instrument[] | ApiError;
        if (!response.ok || !Array.isArray(payload)) {
          throw new Error(
            !Array.isArray(payload) && payload.detail
              ? payload.detail
              : `Instrument search failed (${response.status}).`,
          );
        }
        setResults(payload);
        setMessage(
          payload.length
            ? ""
            : "No matching instruments were returned by the configured provider.",
        );
      } catch (requestError) {
        if (!controller.signal.aborted) {
          setError(
            requestError instanceof Error
              ? requestError.message
              : "Instrument search is unavailable.",
          );
        }
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    }, 250);

    return () => {
      window.clearTimeout(timeout);
      controller.abort();
    };
  }, [provider?.configured, provider?.capabilities?.search, query]);

  return (
    <section className="section-card company-directory" aria-labelledby="company-search-heading">
      <div className="section-heading compact">
        <div>
          <p className="eyebrow">PROVIDER-BACKED SEARCH</p>
          <h2 id="company-search-heading">Find a company or ticker</h2>
          <p className="muted">
            Results come from the configured provider. FinSight does not fill gaps with sample companies.
          </p>
        </div>
        <span
          className={`provider-tag ${
            provider?.configured || provider?.capabilities?.search
              ? "configured"
              : ""
          }`}
        >
          {provider
            ? provider.configured
              ? `${provider.provider} · ${provider.status} · ${provider.health ?? "UNKNOWN"}`
              : provider.capabilities?.search
                ? `${provider.provider} · INSTRUMENT MASTER ONLY`
              : "NO PROVIDER"
            : "CHECKING SOURCE"}
        </span>
      </div>

      {provider?.message && <p className="data-provenance">{provider.message}</p>}
      <label className="field company-search-field">
        <span>Company name or symbol</span>
        <input
          autoCapitalize="characters"
          autoComplete="off"
          maxLength={80}
          onChange={(event) => setQuery(event.target.value)}
          placeholder="For example, RELIANCE"
          value={query}
        />
      </label>

      {loading && <p className="loading-state" role="status">Searching the configured provider…</p>}
      {error && <p className="error-state" role="alert">{error}</p>}
      {message && !error && <p className="empty-state" role="status">{message}</p>}
      {results.length > 0 && (
        <div className="table-wrap company-results">
          <table>
            <thead>
              <tr><th>Company / instrument</th><th>Exchange</th><th></th></tr>
            </thead>
            <tbody>
              {results.map((instrument) => (
                <tr key={`${instrument.exchange}:${instrument.symbol}`}>
                  <td>
                    <strong>{instrument.name || instrument.symbol}</strong>
                    <span className="table-subtitle">{instrument.symbol}</span>
                  </td>
                  <td><span className="exchange-chip">{instrument.exchange}</span></td>
                  <td className="numeric">
                    <Link
                      className="text-link"
                      href={`/analysis?symbol=${encodeURIComponent(instrument.symbol)}&exchange=${instrument.exchange}`}
                    >
                      Open research →
                    </Link>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {query.trim().length > 0 && query.trim().length < 2 && (
        <p className="data-provenance" role="status">Enter at least two characters to search.</p>
      )}
    </section>
  );
}
