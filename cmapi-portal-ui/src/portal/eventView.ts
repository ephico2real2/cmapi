// What the Workflow tab shows for one event of the API (#840, D6): its label first, and its name under it, because support, logs
// and alerts use the name. The words come from the mockup's EVENT_LABELS (src/portal/eventLabels.generated.ts) and its eventView().
import { EVENT_LABELS } from "./eventLabels.generated";

const BY_NAME = new Map(EVENT_LABELS.map((e) => [e.name, e]));

/** The label and the line under it: "event <name>", or "event <name> · no label yet" for a name the table lacks. */
export function eventView(name: string): { label: string; raw: string } {
  const known = BY_NAME.get(name);
  return known ? { label: known.label, raw: `event ${name}` } : { label: name, raw: `event ${name} · no label yet` };
}
