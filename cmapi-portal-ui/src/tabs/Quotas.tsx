import { ActionGroup, Button, Flex, FlexItem, Form, FormGroup, Grid, GridItem, Menu, MenuContent, MenuItem, MenuList, Stack, TextArea, TextInput, TextInputGroup, TextInputGroupMain } from "@patternfly/react-core";
import { SaField, SaPanel, SaTable, SaTokenPanel } from "../components/serviceAccounts";
import type { GrantChip, PanelView, SaRowView, TokenView } from "../components/serviceAccounts";
import { Callout, Checks, Choices, Code, ComboBox, DataTable, Empty, Filter, Head, Hint, KV, Meter, Pager, Panel, Pill, RowButton, Small } from "../components/ui";
import { ConfirmStep } from "../components/confirm";
import type { TabProps } from "../model/types";

function Search({ v }: TabProps) {
  const s = v.qSug;
  return (
    <ComboBox
      isOpen={s.open}
      // The demo owns the state; reuse its Escape dismissal without applying the search.
      onClose={() => s.onKey({ key: "Escape" })}
      input={(
        <TextInputGroup>
          <TextInputGroupMain
            inputId="q-search"
            type="search"
            role="combobox"
            aria-label="Find a namespace, team or app"
            aria-controls="q-sug"
            isExpanded={s.expanded === "true"}
            placeholder="Find a namespace, team or app (type 2+ characters)"
            value={s.text}
            onChange={(e) => s.onType(e)}
            inputProps={{ autoComplete: "off", "aria-autocomplete": "list", "aria-activedescendant": s.active || undefined, onKeyDown: s.onKey }}
          />
        </TextInputGroup>
      )}
      list={(
        <Menu role="listbox">
          <MenuContent>
            <MenuList id="q-sug" aria-label="Matching namespaces">
              {s.items.map((x: any) => (
                <MenuItem component="div" key={x.id} id={x.id} itemId={x.id} isFocused={x.sel === "true"} isSelected={x.sel === "true"} description={<>{x.where} {x.why}</>} onClick={x.pick}>{x.ns}</MenuItem>
              ))}
              {s.none && <MenuItem isDisabled>No namespace matches "{s.text}".</MenuItem>}
            </MenuList>
          </MenuContent>
        </Menu>
      )}
    />
  );
}

/** The mockup's model hands its inputs an event; the shared fields hand back the value. */
const asEvent = (handler: (e: { target: { value: string } }) => void) => (value: string) => handler({ target: { value } });

/**
 * The Service accounts card of the mockup (#23, #24), from its logic (saView()): the same components as the portal's card,
 * so the parity test holds both to the mockup.
 */
function ServiceAccounts({ v }: TabProps) {
  const q = v.qsa;
  const chips = (list: any[]): GrantChip[] => list.map((g) => ({ text: g.text, tone: g.tone, removable: !!g.removable, aria: g.aria, remove: g.remove }));
  const rows: SaRowView[] = q.rows.map((s: any) => ({
    name: s.name, managedBy: s.managedBy, mTone: s.mTone, on: s.on, grants: chips(s.grants), sccs: chips(s.sccs),
    menu: s.hasMenu ? [
      ...s.items.map((m: any) => ({ label: m.label, why: m.why, pick: m.pick })),
      ...(s.tokenItem ? [{ label: "Issue token", why: s.tokenWhy, pick: s.tokenPick }] : []),
      ...(s.canDelete ? [{ label: "Delete service account", why: s.delWhy, pick: s.delPick, danger: true }] : [])
    ] : null,
    noMenuText: s.noMenuText, menuLabel: s.menuLabel, selected: s.cls === "sel"
  }));
  const p = q.panel, f = q.f, t = q.tok;
  const form = p.isCreate ? (
    <Stack hasGutter>
      <SaField id="sa-name" label="Name (required)" placeholder="e.g. payments-ci" value={f.name} onChange={asEvent(f.onName)} invalid={f.nameBad === "true"}
        hint="A DNS-1123 subdomain, up to 253 characters. Not default, builder or deployer: the platform makes those in every namespace." />
      <Grid hasGutter>
        <GridItem md={6}>
          <SaField id="sa-team" label="Team · label cmapi.net/team (required)" value={f.team} onChange={asEvent(f.onTeam)} hint="Filled from the namespace; you can change it. The same rule as the namespace's label." />
        </GridItem>
        <GridItem md={6}>
          <SaField id="sa-dl" label="Team DL · annotation cmapi.net/team-dl (required)" type="email" mono={false} value={f.dl} onChange={asEvent(f.onDl)}
            hint="Filled from the namespace. The keys and their rules are this instance's (GET /api/v1/metadata-keys)." />
        </GridItem>
      </Grid>
    </Stack>
  ) : p.isGrant ? (
    <Stack hasGutter>
      <FormGroup label="Kind of role" role="group" fieldId="sa-kind"><Choices label="Kind of role" options={f.kinds} /></FormGroup>
      <SaField id="sa-role" label={f.roleLabel} placeholder={f.rolePlaceholder} value={f.role} onChange={asEvent(f.onRole)} hint={f.roleHint} />
    </Stack>
  ) : p.isScc ? (
    <SaField id="sa-scc" label="SCC (required)" placeholder="e.g. nonroot-v2" value={f.scc} onChange={asEvent(f.onScc)}
      hint="An SCC on this environment's allowlist (access.yaml). cmapi binds the cluster's ClusterRole system:openshift:scc:<name>; it never creates or changes an SCC. anyuid adds one platform approval." />
  ) : null;
  const panel: PanelView = {
    title: p.title, lede: p.lede, danger: p.tone === "danger", form,
    why: p.hasWhy ? { value: f.why, placeholder: f.whyPlaceholder, onChange: asEvent(f.onWhy) } : null,
    list: p.hasList ? p.list.map((c: any) => ({ s: c.s, mark: c.mark, main: c.l, note: c.n })) : [],
    rows: p.rows, busy: null,
    note: p.hasNote ? { tone: p.noteTone, title: p.noteTitle, text: p.noteText } : null,
    body: p.hasBody ? p.body : null,
    asking: p.asking ? {
      check: p.hasCheck ? p.check : null,
      confirm: { label: p.confirmLabel, danger: p.confirmCls === "danger", locked: p.locked === "true", loading: false, onClick: p.confirm },
      keep: { label: p.keepLabel, onClick: p.keep }, status: p.status
    } : null,
    done: p.done ? { actions: [...(p.canOpen ? [{ label: p.openLabel, onClick: p.open }] : []), { label: p.flipLabel, onClick: p.flip }, { label: "Close", onClick: p.keep }] } : null
  };
  const tok: TokenView = {
    title: t.title, lede: t.lede, rows: t.rows,
    asking: t.asking ? { lives: t.lives, lifeHint: t.lifeHint, aud: t.aud, onAud: asEvent(t.onAud), issue: t.issue, issuing: false, keep: t.keep } : null,
    issued: t.issued ? { okTitle: t.okTitle, okText: t.okText, value: t.value, copyLabel: t.copyLabel, copyHint: t.copyHint, copy: t.copy, body: t.body, done: t.keep,
      extra: [{ label: t.flipLabel, onClick: t.flip }] } : null,
    refused: t.refused ? { title: t.noTitle, text: t.noText, body: t.noBody, actions: [...(t.canFlip ? [{ label: t.flipLabel, onClick: t.flip }] : []), { label: "Close", onClick: t.keep }] } : null
  };
  return (
    <Panel id="sa-card" title={<>Service accounts · {q.ns}</>} pill={<Pill>{q.where}</Pill>}>
      <Small>{q.lede}</Small>
      {q.off && <Callout tone={q.offTone} title={q.offTitle}>{q.offText}</Callout>}
      {q.canCreate && <div><Button variant="primary" aria-expanded={q.createOpen === "true"} aria-controls="sa-act" onClick={q.startCreate}>Create service account</Button></div>}
      <SaTable rows={rows} />
      {p.show && <SaPanel panel={panel} />}
      {t.show && <SaTokenPanel tok={tok} />}
      <Small>{q.foot}</Small>
      <Small>{q.tokFoot}</Small>
    </Panel>
  );
}

export function Quotas({ v }: TabProps) {
  const { qd, qc, qdel, qPage, qExp, qSug } = v;
  return (
    <Stack hasGutter>
      <Head
        title="Quotas"
        lede={<>The ResourceQuota of every namespace in the environments your roles cover on the {v.inst.label} instance, read live from cmapi's watch cache of each cluster. Used is what pods have requested, not what they consume; real usage is read from Thanos only when you plan a change.</>}
        pill={<Pill>{v.qHead}</Pill>}
      />
      <Panel>
        <Filter label="Needs attention" options={v.qAttn} />
        <form role="search" onSubmit={qSug.go}>
          <Flex alignItems={{ default: "alignItemsCenter" }} gap={{ default: "gapSm" }}>
            <Search v={v} />
            <Button variant="secondary" type="submit">Show all matches</Button>
            {qSug.applied && <Button variant="tertiary" onClick={qSug.clear}>matching "{qSug.appliedText}" ✕</Button>}
            <Button variant="secondary" onClick={qExp.go}>Export CSV</Button>
          </Flex>
        </form>
        <Flex gap={{ default: "gapMd" }}>
          <Filter label="Env" options={v.qEnvOpts} />
          <Filter label="Cluster" options={v.qClusterOpts} />
          <Filter label="Tier" options={v.qTierOpts} />
          <Filter label="Sort" options={v.qSortOpts} />
          <Filter label="Per page" options={v.qSizeOpts} />
        </Flex>
        <Flex role="group" aria-label="Jump to the first namespace starting with a letter" gap={{ default: "gapXs" }}>
          {v.qAz.map((l: any) => (
            <Button
              key={l.t}
              variant={/\bon\b/.test(l.cls) ? "primary" : "tertiary"}
              size="sm"
              isAriaDisabled={String(l.dis) === "true"}
              aria-label={l.aria}
              onClick={l.pick}
            >
              {l.t}
            </Button>
          ))}
        </Flex>
        {qExp.show && (
          <>
            <Callout tone="info" title={qExp.title}>{qExp.text}</Callout>
            <Code text={qExp.preview} />
            <div><RowButton onClick={qExp.close}>Close</RowButton></div>
          </>
        )}
      </Panel>

      <Panel>
        <Pager range={qPage.range} prev={qPage.prev} next={qPage.next} prevDis={qPage.prevDis} nextDis={qPage.nextDis} />
        <DataTable
          label="Quotas"
          cols={["Namespace", "Cluster", "Env", "Tier", "CPU requests", "Memory requests", "Pods", "Verdict", ""]}
          rows={v.quotas as any[]}
          selected={(q) => q.cls === "sel"}
          cells={(q) => [
            q.ns, q.cluster, q.env, q.tier,
            <Meter ariaLabel="CPU requests of quota" value={q.cpuNow} pct={q.cpuPct} bar={q.cpuBar} label={q.cpuText} />,
            <Meter ariaLabel="Memory requests of quota" value={q.memNow} pct={q.memPct} bar={q.memBar} label={q.memText} />,
            q.pods, <Pill tone={q.vTone}>{q.verdict}</Pill>, <RowButton onClick={q.pick}>{q.btn}</RowButton>
          ]}
        />
        {v.noQuotas && <Empty>{`No namespace on the ${v.inst.label} instance matches these filters.`}</Empty>}
        {qPage.stale && (
          <Callout tone="warn" title="This page link is out of date">
            <Stack hasGutter>
              <span>The filters or sort changed after it was made, so the API refused it (400 invalid-cursor) rather than show the wrong rows.</span>
              <div><RowButton onClick={qPage.first}>Back to the first page</RowButton></div>
            </Stack>
          </Callout>
        )}
        <Pager range={qPage.call} prev={qPage.prev} next={qPage.next} prevDis={qPage.prevDis} nextDis={qPage.nextDis} />
        <Small>Quota status from the watch cache, verdicts from the 02:00 usage sweep; no Thanos call. Pages follow a cursor on the sort key, so namespaces created or deleted between pages never cause a skip or a repeat. Bars turn amber at 80% and red at 95% of the hard limit.</Small>
      </Panel>

      {v.qHasDetail && (
        <Grid hasGutter>
          <GridItem md={12} lg={6}>
            <Panel title={qd.title} pill={<Pill tone={qd.vTone}>{qd.verdict}</Pill>}>
              <Small>{qd.meta}</Small>
              <DataTable
                label="ResourceQuota"
                cols={["ResourceQuota", "Used", "Hard", ""]}
                blank="Used of hard"
                rows={qd.rows as any[]}
                cells={(r) => [r.k, r.used, r.hard, <Meter ariaLabel={`${r.k} used of hard`} value={r.now} pct={r.pct} bar={r.bar} label={r.pctText} />]}
              />
              <b>Usage verdict</b>
              <Small>{qd.vNote}</Small>
              {qd.hasRec && (
                <Callout tone="info" title={<>Recommendation {qd.recId}</>}>
                  <Stack hasGutter>
                    <span>{qd.recText}</span>
                    <div><RowButton onClick={qd.useRec}>Use this size</RowButton></div>
                  </Stack>
                </Callout>
              )}
              <Small>GET /api/v1/clusters/{qd.cluster}/namespaces/{qd.ns}/quota · ETag {qd.etag} · ResourceQuota and LimitRange for tier {qd.tier} live in the namespace folder in Git.</Small>
            </Panel>
          </GridItem>
          <GridItem md={12} lg={6}>
            <Panel title={<>Change quota · {qd.ns}</>} pill={<Pill>{qd.env} · {qd.cluster}</Pill>}>
              <Form noValidate={false} onSubmit={v.qSubmit}>
                {qc.locked && (
                  <Callout tone="warn" title={qc.lockTitle}>
                    <Stack hasGutter>
                      <span>{qc.lockText}</span>
                      <div><RowButton onClick={qc.openLock}>Open at current step</RowButton></div>
                    </Stack>
                  </Callout>
                )}
                {qc.open && (
                  <>
                    <FormGroup label="New size" role="group" fieldId="q-size">
                      <Choices label="New size" options={qc.sizes} />
                      <Hint>{"A tier changes one label and the operator re-stamps the quota (PATCH …/namespaces/{ns}). Custom sets requests.cpu and requests.memory directly (PATCH …/namespaces/{ns}/quota)."}</Hint>
                    </FormGroup>
                    {qc.custom && (
                      <Grid hasGutter>
                        <GridItem md={6}>
                          <FormGroup label="requests.cpu (cores)" fieldId="q-cpu">
                            <TextInput id="q-cpu" type="number" min="1" step="1" inputMode="numeric" value={qc.cpu} onChange={(e) => qc.onCpu(e)} />
                          </FormGroup>
                        </GridItem>
                        <GridItem md={6}>
                          <FormGroup label="requests.memory (Gi)" fieldId="q-mem">
                            <TextInput id="q-mem" type="number" min="1" step="1" value={qc.mem} onChange={(e) => qc.onMem(e)} />
                          </FormGroup>
                        </GridItem>
                      </Grid>
                    )}
                    <FormGroup label="Justification" fieldId="q-why">
                      <TextArea id="q-why" placeholder="Why this size is needed, for example the load test or launch it supports" />
                    </FormGroup>
                    <ActionGroup>
                      <Button variant="secondary" type="button" onClick={v.qPlan}>Plan change</Button>
                      <Button variant="primary" type="submit">Submit change</Button>
                    </ActionGroup>
                    {qc.nothing && <Empty>The new size equals the current quota; pick another tier or custom values.</Empty>}
                    {qc.planned && (
                      <Stack hasGutter>
                        <b>Live usage · last 14 days</b>
                        <DataTable
                          label="Live usage"
                          cols={["Resource", "Now", "7d avg", "p95", "Peak", "Quota", "New / peak"]}
                          rows={qc.usage as any[]}
                          cells={(u) => [u.k, u.now, u.avg, u.p95, u.peak, u.quota, u.ratio]}
                        />
                        <Small>Read live from {qd.cluster}'s Thanos by cmapi-capacity for this plan; cached 10 minutes and not stored. Cluster headroom comes from the 17:00 snapshot, committed quota and reservations, with no Thanos call.</Small>
                        <Checks items={qc.checks.map((c: any) => ({ s: c.s, mark: c.mark, main: c.l, note: c.n }))} />
                        <Callout tone={qc.apprTone} title={qc.apprTitle}>{qc.apprDetail}</Callout>
                      </Stack>
                    )}
                    {qc.sent && (
                      <>
                        <Callout tone={qc.sentTone} title={qc.sentTitle}>{qc.sentText}</Callout>
                        <Code text={qc.sentBody} />
                      </>
                    )}
                  </>
                )}
              </Form>
            </Panel>
          </GridItem>
          <GridItem md={12} lg={6}>
            <Panel title={<>Delete namespace · {qd.ns}</>} pill={<Pill>{qd.env} · {qd.cluster}</Pill>}>
              <Small>{qdel.lede}</Small>
              {qdel.off && <Callout tone={qdel.offTone} title={qdel.offTitle}>{qdel.offText}</Callout>}
              {qdel.offered && <div><Button variant="danger" onClick={qdel.start}>Delete namespace</Button></div>}
              <ConfirmStep step={qdel.panel} id="q-del-h" />
              <Small>{qdel.foot}</Small>
            </Panel>
          </GridItem>
        </Grid>
      )}
      {v.qHasDetail && v.qsa.canRead && <ServiceAccounts v={v} />}
    </Stack>
  );
}
