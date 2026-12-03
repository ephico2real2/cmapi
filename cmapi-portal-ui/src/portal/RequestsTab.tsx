// The Requests tab on GET /api/v1/requests. The words and the columns are the mockup's (mockups/portal/Main.dc.html).
import { Alert, AlertActionLink, Button, EmptyState, EmptyStateBody, Flex, SearchInput, Skeleton, Stack } from "@patternfly/react-core";
import { LockIcon } from "@patternfly/react-icons";
import { useEffect, useRef, useState } from "react";
import { useMe, useRequests } from "../api/hooks";
import type { RequestsQuery } from "../api/hooks";
import { DataTable, Empty, Filter, Head, Pager, Panel, Pill, Small } from "../components/ui";
import { actionOf, approvalOf, prOf, rangeOf, toneOf, whenOf, whereOf } from "./format";
import { useFocusAfterDialog } from "./focus";
import { ActionDialog, RowActions } from "./RequestActions";
import type { Picked } from "./RequestActions";
import type { TabProps } from "./route";

const LIMIT = 25;
const STATES = [["all", "All"], ["open", "Open"], ["closed", "Closed"]] as const;
type StateFilter = (typeof STATES)[number][0];
const SEARCH_DELAY_MS = 300;
/** The id of a row's "Open at current step", where focus goes when the row's menu is gone after its action. */
const openId = (requestId: string): string => `open-${requestId}`;

export function RequestsTab({ config, params, setParams, open }: TabProps) {
  const q = params.get("q") ?? "";
  const wanted = params.get("state");
  const state: StateFilter = STATES.some(([id]) => id === wanted) ? (wanted as StateFilter) : "all";
  // A cursor belongs to one set of filters, so it lives here and not in the address: a shared link starts at page one.
  const [cursor, setCursor] = useState<string | null>(null);
  const [text, setText] = useState(q);
  useEffect(() => setText(q), [q]);

  const apply = (next: { q?: string; state?: StateFilter }) => {
    setCursor(null);
    setParams({ q: next.q ?? q, state: (next.state ?? state) === "all" ? "" : next.state ?? state });
  };
  // The search is a parameter of the API. It goes out when the typing stops, and Query cancels the call it replaces.
  useEffect(() => {
    if (text.trim() === q) return;
    const timer = setTimeout(() => apply({ q: text.trim() }), SEARCH_DELAY_MS);
    return () => clearTimeout(timer);
  });

  const query: RequestsQuery = { limit: LIMIT };
  if (q) query.q = q;
  if (state !== "all") query.state = state;
  if (cursor) query.cursor = cursor;
  const result = useRequests(query);
  const me = useMe();
  const person = me.state === "ok" ? me.data : null;
  // The confirmation of a row's action is the tab's, not the row's: the list is read again after the answer, and a request
  // that left it (cancelled, under Open) takes its row with it, while the dialog still shows what the API answered.
  const [picked, setPicked] = useState<Picked | null>(null);
  const asked = useRef<string | null>(null);
  const pick = (next: Picked) => { asked.current = next.request.requestId; setPicked(next); };
  const search = useRef<HTMLInputElement>(null);
  // The row's menu is gone when its request has no action left: then its "Open at current step", or the search when the row left too.
  useFocusAfterDialog(picked !== null, () => (asked.current && document.getElementById(openId(asked.current))) || search.current);

  const head = <Head title="Requests" lede="Every write you or your team started, newest first. Open one to replay it step by step in the workflow." />;
  if (result.state === "forbidden") {
    return (
      <Stack hasGutter>
        {head}
        <EmptyState titleText="You do not have permission to see requests." headingLevel="h2" icon={LockIcon}>
          <EmptyStateBody>{result.detail}</EmptyStateBody>
        </EmptyState>
      </Stack>
    );
  }

  const filters = STATES.map(([id, label]) => ({ label, on: id === state, pick: () => apply({ state: id }) }));
  const retry = () => {
    // The API refuses a cursor of other filters (400 invalid-cursor). Page one is always valid.
    if (result.state === "error" && result.code === "invalid-cursor") setCursor(null);
    else result.reload();
  };
  const page = result.state === "ok" ? result.data.page : null;
  const now = new Date();

  return (
    <Stack hasGutter>
      {head}
      <Panel>
        <Flex alignItems={{ default: "alignItemsCenter" }} gap={{ default: "gapMd" }}>
          <div className="cp-combo">
            <SearchInput ref={search} aria-label="Find a request" placeholder="Find by request ID, namespace or cluster" value={text} onChange={(_, value) => setText(value)} onClear={() => setText("")} />
          </div>
          <Filter label="Status" options={filters} />
        </Flex>
      </Panel>
      <Panel>
        {result.state === "loading" && (
          <Stack hasGutter><span role="status">Loading requests…</span><Skeleton /><Skeleton /><Skeleton /></Stack>
        )}
        {result.state === "error" && (
          <Alert variant="danger" isInline title="The requests did not load." actionLinks={<AlertActionLink onClick={retry}>Try again</AlertActionLink>}>
            {result.cause}
          </Alert>
        )}
        {result.state === "ok" && page && (
          <>
            <Pager
              busy={result.refreshing}
              range={rangeOf(page)}
              prev={() => page.prevCursor && setCursor(page.prevCursor)}
              next={() => page.nextCursor && setCursor(page.nextCursor)}
              prevDis={!page.prevCursor}
              nextDis={!page.nextCursor}
            />
            <DataTable
              busy={result.refreshing}
              label="Requests"
              cols={["Request", "Cluster", "Namespace", "Action", "Status", "Where it is", "Approval", "PR", "Updated", ""]}
              rows={result.data.items}
              rowKey={(r) => r.requestId}
              cells={(r) => {
                const where = whereOf(r);
                return [
                  r.requestId, r.clusterId, r.namespace, actionOf(r), <Pill tone={toneOf(r.status)}>{r.status}</Pill>,
                  <>{where.event}<div><Small>{where.by}</Small></div></>,
                  approvalOf(r), prOf(r), whenOf(r.updatedAt, now),
                  <Flex gap={{ default: "gapSm" }} alignItems={{ default: "alignItemsCenter" }} flexWrap={{ default: "nowrap" }}>
                    <Button id={openId(r.requestId)} variant="secondary" size="sm" onClick={() => open("workflow", { request: r.requestId })}>Open at current step</Button>
                    {person && <RowActions request={r} me={person} onPick={pick} />}
                  </Flex>
                ];
              }}
            />
            {result.data.items.length === 0 && <Empty>{`No requests on the ${config.instance} instance match this search and filter.`}</Empty>}
          </>
        )}
        {person && <Small>{`Cancel, Retry, Revert and Confirm prune show only where ${person.username} may take them, each with a confirmation step. Open a request to see why an action is not offered.`}</Small>}
        <Small>This list shows the {config.instance} instance only; requests for other environments live in their own instance. A request refused before it is stored (a policy rejection or the wrong instance) never appears here.</Small>
      </Panel>
      {picked && person && <ActionDialog action={picked.action} request={picked.request} me={person} onClose={() => setPicked(null)} />}
    </Stack>
  );
}
