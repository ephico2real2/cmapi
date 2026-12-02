// What the demo shows from the logic class, before and after the round: scenarios, Requests rows, Approvals cards.
import { readFileSync } from "node:fs";
const load = (file) => {
  const src = readFileSync(file, "utf8");
  const script = src.slice(src.indexOf(">", src.indexOf("data-dc-script")) + 1, src.lastIndexOf("</script>"));
  class DCLogic { constructor(props) { this.props = props; } setState(p) { this.state = { ...this.state, ...p }; } subscribe() {} componentWillUnmount() {} }
  return new Function("DCLogic", `${script}; return Component;`)(DCLogic);
};
for (const [name, file] of [["before", process.argv[2]], ["after", process.argv[3]]]) {
  const C = load(file);
  console.log(`== ${name}`);
  for (const instance of ["nonprod", "staging", "prod"]) {
    const v = new C({ instance, startTab: "workflow" }).renderVals();
    const scn = (v.wf.scenarios || v.scenarios || []).map((s) => s.label);
    const req = (v.requests || []).map((r) => `${r.id} ${r.status}`);
    const apv = (v.apv.items || v.apv.list || v.apv.cards || []).map((a) => a.id || a.title);
    console.log(instance, "| scenarios:", scn.join("; "), "\n   requests:", req.join(", "), "\n   approvals:", JSON.stringify(apv));
  }
}
