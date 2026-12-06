// The Policies tab's "Bundle on each cluster" on the API (story #26): GET /api/v1/policies (objects:read), each cluster's
// policies against this instance's render by each policy's digest. The words are the mockup's (mockups/portal/Main.dc.html, the
// policyBundle card and bundleView()); the section is src/components/admin/AdminCards.tsx, which the demo build draws from the
// mockup's logic too. Closed at first, as the mockup's; its count is read with the tab.
import { useState } from "react";
import { usePolicyBundle } from "../api/hooks/admin";
import type { PolicyBundleCluster, PolicyBundlePage } from "../api/hooks/admin";
import { BundleSection } from "../components/admin/AdminCards";
import type { BundleView, CardStatus } from "../components/admin/AdminCards";
import { STATE } from "./PoliciesTab";

/** The mockup's bundle pill: current ok, drift warn, unknown with no tone; the API's behind and off as well. */
const HASH_TONE: Record<PolicyBundleCluster["hashState"], string> = { current: "ok", drift: "warn", behind: "warn", unknown: "", off: "" };

/** A list of names that the API cuts at 20, with how many more it counted. "none" for an empty one. */
const names = (list: string[], total: number): string => (list.length ? `${list.join(", ")}${total > list.length ? ` and ${total - list.length} more` : ""}` : "none");

export function bundleView(data: PolicyBundlePage): BundleView {
  const p = data.policy;
  return {
    engine: p.engine === "none" ? "none" : `Kyverno · ${Object.entries(p.environments).map(([e, m]) => `${e}: ${m}`).join(", ")}`,
    rows: data.clusters.map((c) => {
      const b = c.bundle;
      return { key: c.clusterId, cells: [{ t: c.clusterId }, { t: c.env }, { t: c.mode }, { t: c.hashState, pill: true, tone: HASH_TONE[c.hashState] },
        { t: b ? `${b.live} / ${b.expected}` : "—" }, { t: b && b.ready !== null ? String(b.ready) : "—" },
        { t: b ? names(b.missing, b.expected - b.live) : "—" }, { t: b ? names(b.differing, b.current === null ? b.differing.length : b.live - b.current) : "—" },
        // The cluster's reports in the Clusters section's words.
        { t: STATE[c.state](c)[0] }] };
    }),
    foot: "GET /api/v1/policies · hashes.rendered is the render of this instance's configuration; hashes.live, each cluster's. A cluster whose policies are not known (not installed, unreachable) has a state and null values, never zeros."
  };
}

export function BundleCard() {
  const [open, setOpen] = useState(false);
  const bundle = usePolicyBundle(true);
  const view: BundleView | CardStatus = bundle.state === "ok" ? bundleView(bundle.data)
    : bundle.state === "loading" ? { kind: "loading", text: "Loading the bundle of each cluster…" }
      : bundle.state === "error" ? { kind: "error", title: "The bundle of each cluster did not load.", cause: bundle.cause, retry: bundle.reload }
        : { kind: "forbidden", title: "Not shown: objects:read is not granted", text: bundle.detail };
  return <div id="pol-bundle"><BundleSection open={open} onToggle={() => setOpen((o) => !o)} view={view} /></div>;
}
