import { Stack } from "@patternfly/react-core";
import { AdminHead, GitLogCard, InstanceCards, OperationsCard, ReloadCard, rowsOfModel, SwitchCard } from "../components/admin/AdminCards";
import type { OfferView } from "../components/admin/AdminCards";
import { roundOfModel } from "../components/admin/RoundPanel";
import type { TabProps } from "../model/types";

/** The mockup's offer of one action (offer() of Main.dc.html) as the cards take it. */
const offerOf = (id: string, label: string, o: { offered?: boolean; on?: boolean; why: string; start?: () => void; pick?: () => void }): OfferView =>
  ({ id, label, offered: !!(o.offered ?? o.on), why: o.why, start: o.start ?? o.pick ?? (() => undefined) });

/** The Admin tab of the demo build (#26), from the mockup's adminView(). */
export function Admin({ v }: TabProps) {
  const ad = v.ad;
  const panel = ad.panel.show ? roundOfModel(ad.panel) : null;
  const ops = ad.ops;
  return (
    <Stack hasGutter>
      <AdminHead instance={v.inst.label} />
      <InstanceCards version={ad.version} plugins={rowsOfModel(ad.plugins, "plugin")} />
      <ReloadCard view={{ files: rowsOfModel(ad.reload.files, "file"), offer: offerOf("ad-reload", "Reload rules", ad.reload), panel: ad.at.reload ? panel : null }} />
      <SwitchCard view={{ tone: ad.sw.tone, state: ad.sw.state, text: ad.sw.text, offer: offerOf("ad-sw", ad.sw.label, ad.sw), panel: ad.at.sw ? panel : null }} />
      <OperationsCard
        forbidden={ops.forbidden ? ops.forbiddenText : null}
        view={ops.can ? {
          templates: ops.templates.map((t: any) => offerOf(`ad-start-${t.label}`, t.label, t)),
          startPanel: ad.at.start ? panel : null,
          rows: rowsOfModel(ops.rows, "op"),
          none: ops.none,
          steps: ops.has ? { title: ops.title, rows: rowsOfModel(ops.steps, "step") } : null,
          cancel: ops.canCancel ? { id: "ad-cancel", label: "Cancel operation", offered: true, why: "", start: ops.cancel } : null,
          cancelPanel: ad.at.cancel ? panel : null
        } : null}
      />
      <GitLogCard view={ad.gitLog.forbidden ? "forbidden" : ad.gitLog.lines.map((l: any) => l.t)} />
    </Stack>
  );
}
