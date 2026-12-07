// The view in the address: "#requests?q=pay&state=open", or "#nonprod/requests?q=pay" with the instance first. A person can
// share it, and a reload keeps it.
import { useCallback, useEffect, useState } from "react";
import type { PortalConfig } from "./config";

/** The mockup's tabs, in its order. */
export const TAB_IDS = ["workflow", "new", "namespaces", "quotas", "expiration", "requests", "approvals", "policies", "capacity", "kpis", "clusters", "access", "admin"] as const;
export type TabId = (typeof TAB_IDS)[number];

export interface Route {
  /** The tab of the address, if it names one. */
  tab: TabId | null;
  params: URLSearchParams;
}

export interface TabProps {
  config: PortalConfig;
  params: URLSearchParams;
  /** Writes the tab's own parameters. An empty value removes the parameter. */
  setParams: (values: Record<string, string>) => void;
  /** Shows another tab with its parameters: "Open at current step" opens the Workflow tab on one request. */
  open: (tab: TabId, values?: Record<string, string>) => void;
}

function read(): Route {
  const [path, query = ""] = location.hash.slice(1).split("?");
  // "#<tab>", or "#<instance>/<tab>": an emailed link names its instance first, "#prod/approvals?request=…" (cmapi/src/cmapi/
  // core/channels.py, EmailChannel), so each link already in a mailbox opens its tab (#236). Any other path names no tab: an
  // empty instance, more segments, or an encoded slash in the instance (Codex's review of PR #1001).
  const parts = path.split("/");
  const instanceFirst = parts.length === 2 && parts[0] !== "" && !/%2f/i.test(parts[0]);
  const name = parts.length === 1 ? parts[0] : instanceFirst ? parts[1] : "";
  return { tab: (TAB_IDS as readonly string[]).includes(name) ? (name as TabId) : null, params: new URLSearchParams(query) };
}

export function useRoute(): { route: Route; go: (tab: TabId, values?: Record<string, string>) => void } {
  const [route, setRoute] = useState(read);
  useEffect(() => {
    const onHash = () => setRoute(read());
    addEventListener("hashchange", onHash);
    return () => removeEventListener("hashchange", onHash);
  }, []);
  const go = useCallback((tab: TabId, values: Record<string, string> = {}) => {
    const params = new URLSearchParams(Object.entries(values).filter(([, value]) => value));
    const query = params.toString();
    // replaceState: a filter change is not a page of the history.
    history.replaceState(null, "", `#${tab}${query ? `?${query}` : ""}`);
    setRoute({ tab, params });
  }, []);
  return { route, go };
}
