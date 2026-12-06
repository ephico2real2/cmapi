#!/usr/bin/env node
// A custom recommendation reaches the plan through its card's Apply (#29), which replaces "Use this size" (the owner's decision 24,
// answer 2): Apply opens its confirmation in the card, the change it names is the recommended size, and Check (dry run) plans it.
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

assert.ok(!main.includes("Use this size"), "the recommendation card replaces Use this size");
const logic = new Component({ instance: "nonprod", startTab: "quotas" });
logic.setState({ qns: "OCP_GF15/payments-dev" });
const before = logic.renderVals();
assert.equal(before.nx.rec.has, true, "the namespace has a recommendation");
assert.equal(before.nx.rec.applyOn, true, "and the requester may apply it");
assert.match(before.nx.rec.rows.find((r) => r.k === "Proposed").v, /^custom: \d+ cores · 48 Gi · /, "a custom size with 48 Gi of memory");
assert.equal(before.qc.mem, "32", "the namespace has 32 Gi today");
before.nx.rec.apply();
const asked = logic.renderVals();
assert.equal(asked.nx.at.rec, true, "Apply opens its confirmation in the card");
assert.match(asked.nx.panel.rows.find((r) => r.k === "Change").v, /requests\.memory 32Gi → 48Gi · tier custom$/, "the change is the recommended size");
assert.equal(asked.nx.panel.locked, "true", "Apply recommendation stays off until a check passes");
asked.nx.panel.check();
const planned = logic.renderVals();
assert.equal(planned.nx.panel.noteTitle, "The check passed (dry run, 200). Nothing is written yet.");
assert.equal(planned.nx.panel.locked, "false", "and is on once it passes");
console.log("ok - a custom recommendation reaches the plan through Apply");
