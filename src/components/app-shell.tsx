"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { FormEvent, useEffect, useRef, useState } from "react";

const navigation = [
  { label: "Overview", href: "/", icon: "▦" },
  { label: "Markets", href: "/screener", icon: "◉" },
  { label: "Companies", href: "/companies", icon: "▤" },
  { label: "Research", href: "/analysis", icon: "⌁" },
  { label: "Discovery", href: "/discovery", icon: "✳" },
  { label: "Risk intelligence", href: "/risk", icon: "◒" },
  { label: "Decision lab", href: "/backtesting", icon: "↗" },
  { label: "Portfolio", href: "/portfolio", icon: "◫" },
  { label: "News", href: "/news", icon: "▧" },
  { label: "Watchlists", href: "/watchlists", icon: "☆" },
];

const commands = [
  { label: "Open overview", href: "/", keywords: "dashboard home" },
  { label: "Explore markets", href: "/screener", keywords: "indices equities screener" },
  { label: "Research companies", href: "/companies", keywords: "company issuer" },
  { label: "Open research workspace", href: "/analysis", keywords: "reports analysis" },
  { label: "Investigate relationships", href: "/discovery", keywords: "graph discovery" },
  { label: "Review portfolio risk", href: "/risk", keywords: "exposure volatility" },
  { label: "Run a scenario", href: "/backtesting", keywords: "decision lab backtest" },
  { label: "Review portfolio", href: "/portfolio", keywords: "holdings transactions" },
  { label: "Read market news", href: "/news", keywords: "headlines" },
  { label: "Open watchlists", href: "/watchlists", keywords: "alerts" },
];

type MarketDataStatus = {
  provider: string;
  status: string;
  configured: boolean;
  health?: string;
  last_error?: string | null;
  universe_configured?: boolean;
};

function providerHealthIsUnhealthy(status: MarketDataStatus | null) {
  return (
    status?.health === "DEGRADED" ||
    status?.health === "UNAVAILABLE" ||
    status?.health === "RATE_LIMITED"
  );
}

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const pageLabel =
    (pathname === "/charts" ? "Chart analysis" : undefined) ??
    navigation.find((item) => item.href === pathname)?.label ??
    (pathname === "/login"
      ? "Sign in"
      : pathname === "/register"
        ? "Create account"
        : pathname === "/companies"
          ? "Companies"
        : "Dashboard");
  const [email, setEmail] = useState<string | null>(null);
  const [accountError, setAccountError] = useState("");
  const [marketDataStatus, setMarketDataStatus] = useState<MarketDataStatus | null>(null);
  const [collapsed, setCollapsed] = useState(false);
  const [theme, setTheme] = useState<"dark" | "light">("dark");
  const [search, setSearch] = useState("");
  const [searchOpen, setSearchOpen] = useState(false);
  const [searchResults, setSearchResults] = useState<
    { symbol: string; exchange: string; name: string }[]
  >([]);
  const [searchError, setSearchError] = useState("");
  const searchRef = useRef<HTMLInputElement>(null);
  const apiBase =
    process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000/api/v1";
  const matchedCommands = commands.filter((command) =>
    `${command.label} ${command.keywords}`
      .toLowerCase()
      .includes(search.trim().toLowerCase()),
  );

  useEffect(() => {
    const storedTheme = window.localStorage.getItem("finsight-theme");
    if (storedTheme === "light") setTheme("light");
  }, []);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    window.localStorage.setItem("finsight-theme", theme);
  }, [theme]);

  useEffect(() => {
    function handleShortcut(event: KeyboardEvent) {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        searchRef.current?.focus();
        setSearchOpen(true);
      }
      if (event.key === "Escape") setSearchOpen(false);
    }
    window.addEventListener("keydown", handleShortcut);
    return () => window.removeEventListener("keydown", handleShortcut);
  }, []);

  useEffect(() => {
    const query = search.trim();
    setSearchResults([]);
    setSearchError("");
    const commandMatches = commands.some((command) =>
      `${command.label} ${command.keywords}`
        .toLowerCase()
        .includes(query.toLowerCase()),
    );
    if (query.length < 2 || commandMatches) return;

    const controller = new AbortController();
    const timeout = window.setTimeout(async () => {
      try {
        const params = new URLSearchParams({ query, limit: "8" });
        const response = await fetch(
          `${apiBase}/market-data/instruments/search?${params}`,
          { signal: controller.signal },
        );
        const payload = (await response.json()) as
          | { symbol: string; exchange: string; name: string }[]
          | { detail?: string };
        if (!response.ok || !Array.isArray(payload)) {
          throw new Error(
            !Array.isArray(payload) && payload.detail
              ? payload.detail
              : `Instrument search failed (${response.status}).`,
          );
        }
        setSearchResults(payload);
      } catch (error) {
        if (!controller.signal.aborted) {
          setSearchError(
            error instanceof Error ? error.message : "Instrument search is unavailable.",
          );
        }
      }
    }, 220);

    return () => {
      window.clearTimeout(timeout);
      controller.abort();
    };
  }, [apiBase, search]);

  useEffect(() => {
    const controller = new AbortController();
    fetch(`${apiBase}/market-data/status`, { signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) {
          throw new Error(`Market-data status failed (${response.status}).`);
        }
        setMarketDataStatus((await response.json()) as MarketDataStatus);
      })
      .catch((error: unknown) => {
        if (error instanceof Error && error.name !== "AbortError") {
          setMarketDataStatus({
            provider: "unavailable",
            status: "UNAVAILABLE",
            configured: false,
          });
        }
      });
    fetch(`${apiBase}/auth/me`, {
      credentials: "include",
      signal: controller.signal,
    })
      .then(async (response) => {
        if (response.ok) {
          const user = (await response.json()) as { email: string };
          setEmail(user.email);
        }
      })
      .catch((error: unknown) => {
        if (error instanceof Error && error.name !== "AbortError") {
          setEmail(null);
        }
      });
    return () => controller.abort();
  }, [apiBase, pathname]);

  function submitSearch(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (searchResults[0]) {
      router.push(
        `/analysis?symbol=${encodeURIComponent(searchResults[0].symbol)}&exchange=${searchResults[0].exchange}`,
      );
    } else if (matchedCommands[0]) {
      router.push(matchedCommands[0].href);
    }
  }

  async function signOut() {
    setAccountError("");
    try {
      const response = await fetch(`${apiBase}/auth/logout`, {
        method: "POST",
        credentials: "include",
      });
      if (!response.ok) {
        throw new Error(`Sign out failed (${response.status}).`);
      }
      setEmail(null);
    } catch (error) {
      setAccountError(
        error instanceof Error ? error.message : "Unable to sign out.",
      );
    }
  }

  return (
    <div className={`app-layout${collapsed ? " shell-collapsed" : ""}`}>
      <aside className="sidebar">
        <div className="sidebar-brand-row">
          <Link className="brand" href="/" aria-label="FinSight AI home">
            <span className="brand-mark">F</span>
            <span className="brand-text">FinSight<span>AI</span></span>
          </Link>
          <button
            aria-label={collapsed ? "Expand navigation" : "Collapse navigation"}
            className="sidebar-toggle"
            onClick={() => setCollapsed((value) => !value)}
            title={collapsed ? "Expand navigation" : "Collapse navigation"}
            type="button"
          >
            {collapsed ? "»" : "«"}
          </button>
        </div>
        <div className="workspace-label">WORKSPACE</div>
        <nav className="nav-list" aria-label="Main navigation">
          {navigation.map((item) => {
            const active =
              pathname === item.href ||
              (item.href === "/portfolio" && pathname === "/risk") ||
              (item.href === "/screener" && pathname === "/charts");
            return (
              <Link
                className={`nav-item ${active ? "active" : ""}`}
                href={item.href}
                key={item.label}
                aria-current={active ? "page" : undefined}
                title={item.label}
              >
                <span className="nav-icon" aria-hidden="true">{item.icon}</span>
                <span className="nav-label">{item.label}</span>
              </Link>
            );
          })}
        </nav>
        <div className="sidebar-bottom">
          <div
            className={`data-mode ${
              marketDataStatus?.configured && !providerHealthIsUnhealthy(marketDataStatus)
                ? "data-mode-historical"
                : ""
            }`}
            title={marketDataStatus?.last_error ?? undefined}
          >
            <span />
            {marketDataStatus?.configured
              ? providerHealthIsUnhealthy(marketDataStatus)
                ? `Data ${marketDataStatus.health?.toLowerCase()} · ${marketDataStatus.provider}`
                : `Historical data · ${marketDataStatus.provider}`
              : marketDataStatus
                ? "Historical data unavailable"
                : "Checking data source"}
          </div>
          <div className="profile">
            <div className="avatar">{email?.[0]?.toUpperCase() ?? "F"}</div>
            <div className="profile-copy">
              <strong>{email ?? "FinSight workspace"}</strong>
              <small>{email ? "Signed in" : "Sign in for private data"}</small>
            </div>
          </div>
          <button
            className="sidebar-settings"
            onClick={() => setTheme((value) => value === "dark" ? "light" : "dark")}
            title="Change appearance theme"
            type="button"
          >
            <span aria-hidden="true">⚙</span>
            <span className="nav-label">Settings</span>
          </button>
        </div>
      </aside>
      <div className="main-column">
        <header className="topbar">
          <div className="topbar-context">
            <span className="terminal-kicker">FINANCIAL INTELLIGENCE</span>
            <span className="breadcrumb">Workspace <span>/</span> {pageLabel}</span>
          </div>
          <form className="global-search" onSubmit={submitSearch} role="search">
            <span className="global-search-icon" aria-hidden="true">⌕</span>
            <input
              aria-autocomplete="list"
              aria-controls="global-search-results"
              aria-expanded={searchOpen}
              autoComplete="off"
              onChange={(event) => setSearch(event.target.value)}
              onFocus={() => setSearchOpen(true)}
              placeholder="Search instruments or commands"
              ref={searchRef}
              value={search}
            />
            <kbd>Ctrl K</kbd>
            {searchOpen && search.trim() && (
              <div className="global-search-results" id="global-search-results" role="listbox">
                {searchError && <p className="search-error" role="alert">{searchError}</p>}
                {searchResults.map((instrument) => (
                  <Link
                    href={`/analysis?symbol=${encodeURIComponent(instrument.symbol)}&exchange=${instrument.exchange}`}
                    key={`${instrument.exchange}:${instrument.symbol}`}
                    onClick={() => setSearchOpen(false)}
                    role="option"
                  >
                    <span className="search-result-symbol">{instrument.symbol}</span>
                    <span className="search-result-detail">{instrument.name} · {instrument.exchange}</span>
                    <span className="search-result-type">INSTRUMENT</span>
                  </Link>
                ))}
                {matchedCommands.map((command) => (
                  <Link
                    href={command.href}
                    key={command.href}
                    onClick={() => setSearchOpen(false)}
                    role="option"
                  >
                    <span className="search-result-symbol">{command.label}</span>
                    <span className="search-result-type">COMMAND</span>
                  </Link>
                ))}
                {!searchResults.length && !matchedCommands.length && !searchError && (
                  <p className="search-empty">No provider instruments or platform commands match.</p>
                )}
              </div>
            )}
          </form>
          <div className="topbar-right">
            <span
              className={`market-pill ${
                marketDataStatus?.configured && !providerHealthIsUnhealthy(marketDataStatus)
                  ? "historical"
                  : ""
              }`}
              title={
                marketDataStatus?.last_error ??
                "Daily historical data is not a live quote."
              }
            >
              <span />
              {!marketDataStatus
                ? "Checking data source"
                : marketDataStatus.configured
                  ? providerHealthIsUnhealthy(marketDataStatus)
                    ? `Data ${marketDataStatus.health?.toLowerCase()} · ${marketDataStatus.provider}`
                    : `Historical data · ${marketDataStatus.provider}`
                  : "Market data unavailable"}
            </span>
            <Link
              aria-label="Alerts and watchlists"
              className="topbar-icon-button"
              href="/watchlists"
              title="Alerts and watchlists"
            >
              ◉
            </Link>
            <button
              aria-label={`Switch to ${theme === "dark" ? "light" : "dark"} theme`}
              aria-pressed={theme === "light"}
              className="topbar-icon-button"
              onClick={() => setTheme((value) => value === "dark" ? "light" : "dark")}
              title={`Switch to ${theme === "dark" ? "light" : "dark"} theme`}
              type="button"
            >
              {theme === "dark" ? "☼" : "◐"}
            </button>
            {email ? (
              <button aria-label={`Sign out ${email}`} className="account-button" onClick={() => void signOut()} type="button">
                <span className="topbar-avatar">{email[0]?.toUpperCase()}</span>
                <span className="account-label">Sign out</span>
              </button>
            ) : (
              <Link className="account-button" href="/login">
                <span className="topbar-avatar">F</span>
                <span className="account-label">Sign in</span>
              </Link>
            )}
            {accountError && <span className="account-error" role="alert">{accountError}</span>}
          </div>
        </header>
        <main className="main-content">{children}</main>
      </div>
    </div>
  );
}
