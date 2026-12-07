#!/usr/bin/env node
// The owner's decision 28 (2026-12-04, #973): cmapi reports no drift on a Role or RoleBinding that it did not create. The
// Quotas detail's Roles and role bindings card lists a binding made by hand as "not cmapi" and says nothing about Git for it:
// "not in Git" is a drift finding, and GET .../rolebindings has no such finding (BindingView.findings: "Each User subject, a
// direct grant that outlives the person's offboarding").
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const main = readFileSync(join(fileURLToPath(new URL("../..", import.meta.url)), "mockups", "portal", "Main.dc.html"), "utf8");
const open = main.indexOf("data-dc-script");
const js = main.slice(main.indexOf(">", open) + 1, main.lastIndexOf("</script>"));
class DCLogic {
  constructor(props) { this.props = props; this.state = {}; }
  setState(update) { this.state = { ...this.state, ...update }; }
}
const Component = new Function("DCLogic", `${js}\n;return Component;`)(DCLogic);

const logic = new Component({ instance: "nonprod", startTab: "quotas" });
// payments-dev on OCP_GF15 has a ServiceAccount made by hand (ci-runner) with a RoleBinding that cmapi did not create.
logic.setState({ qns: "OCP_GF15/payments-dev" });
const rows = logic.renderVals().nx.rbs.map((r) => r.cells.map((c) => c.t));
const byHand = rows.filter((r) => r[3] === "not cmapi");
assert.equal(byHand.length, 1, "the sample has one RoleBinding that cmapi did not create");
assert.deepEqual(byHand[0], ["ci-runner-admin", "ClusterRole admin", "ServiceAccount ci-runner", "not cmapi"],
  "it is listed, as the live read lists it: who made it, and no finding (decision 29, #987)");
for (const r of rows) assert.doesNotMatch(r.join(" "), /not in Git|drift/i, `no drift finding on a RoleBinding: ${r[0]}`);
// The drift card's rows name no Role or RoleBinding either.
for (const key of ["OCP_GF15/payments-dev", "OCP_GF8/ledger-rnd", "OCP_GF1/payments-prod"]) {
  logic.setState({ qns: key });
  for (const r of logic.renderVals().nx.drift.rows) assert.doesNotMatch(r.cells[0].t, /^(Cluster)?Role(Binding)?\b/, `${key}: no drift row for RBAC`);
}
console.log("ok - the Roles card and the drift card report nothing on a RoleBinding that cmapi did not create (decision 28)");
