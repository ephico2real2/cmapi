// The demo build's Clusters tab (#15, #21, #26): the mockup's clustersView(), drawn by the portal's own renderer.
import { ClustersView } from "../components/clusters/ClustersView";
import type { ClustersVM } from "../components/clusters/ClustersView";
import type { TabProps } from "../model/types";

export function Clusters({ v }: TabProps) {
  return <ClustersView cl={v.cl as unknown as ClustersVM} instLabel={v.inst.label} />;
}
