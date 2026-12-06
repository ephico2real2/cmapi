// The demo build's Access tab (#15): the mockup's accessView(), drawn by the portal's own renderer.
import { AccessView } from "../components/clusters/AccessView";
import type { AccessVM } from "../components/clusters/AccessView";
import type { TabProps } from "../model/types";

export function Access({ v }: TabProps) {
  return <AccessView ac={v.ac as unknown as AccessVM} instLabel={v.inst.label} />;
}
