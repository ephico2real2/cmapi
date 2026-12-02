// The event names the demo's Workflow tab shows across every scenario, before and after the round.
import { readFileSync } from "node:fs";
const load = (file) => {
  const src = readFileSync(file, "utf8");
  const script = src.slice(src.indexOf(">", src.indexOf("data-dc-script")) + 1, src.lastIndexOf("</script>"));
  return new Function("DCLogic", `${script}; return { SCENARIOS: typeof SCENARIOS !== "undefined" ? SCENARIOS : null, INSTANCE_SCN };`)(class {});
};
const names = (file) => {
  const { SCENARIOS } = load(file);
  const all = new Set();
  for (const sc of SCENARIOS) {
    const built = sc.build();
    const s = JSON.parse(JSON.stringify(built.init));
    s.events = s.events || [];
    for (const step of built.steps) if (step.apply) step.apply(s);
    for (const e of s.events) all.add(e.type);
  }
  return all;
};
const before = names(process.argv[2]), after = names(process.argv[3]);
console.log("gone:", [...before].filter((n) => !after.has(n)).sort().join(", "));
console.log("new:", [...after].filter((n) => !before.has(n)).sort().join(", "));
