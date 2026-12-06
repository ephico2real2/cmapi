// The Access tab (#15) as one view model, the mockup's accessView(): a cluster's ClusterRoles, ClusterRoleBindings, SCCs, users and
// groups, read live; every grant that reaches one user or group, with its path; and a person found in the directory. The demo
// build passes the mockup's model; the portal builds the same shape from the API (src/portal/AccessTab.tsx).
import { Button, Card, CardBody, Flex, FlexItem, FormGroup, List, ListItem, SearchInput, Stack, TextInput, Title } from "@patternfly/react-core";
import type { ReactNode, Ref } from "react";
import { Callout, Choices, Empty, Filter, Head, Hint, KV, Pager, Small } from "../ui";
import type { Choice } from "../ui";
import { CellTable, TabCard } from "./parts";
import type { RowView } from "./parts";

export interface AccessVM {
  clusterOpts: Choice[];
  viewOpts: Choice[];
  q: string;
  onType: (e: { target: { value: string } }) => void;
  range: string;
  up: boolean;
  down: boolean;
  downText: string;
  cols: string[];
  rows: RowView[];
  none: boolean;
  noneText: string;
  call: string;
  hasSel: boolean;
  selTitle: string;
  selInfo: { k: string; v: string }[];
  grants: RowView[];
  noGrants: boolean;
  selCall: string;
  clearSel: () => void;
  dir: {
    q: string;
    onType: (e: { target: { value: string } }) => void;
    open: boolean;
    items: { label: string; sub: string; pick: () => void }[];
    none: boolean;
    has: boolean;
    rows: { k: string; v: string }[];
    isUser: boolean;
    grants: () => void;
    grantsLabel: string;
    notUser: boolean;
    notUserText: string;
  };
}

/** What only the portal has: a read that loads, fails or pages, and the refs that the focus moves to. */
export interface AccessPortal {
  /** Replaces the table while the list loads, fails or is refused. */
  list?: ReactNode;
  listBusy?: boolean;
  /** Next and previous of a list longer than one page of the API. */
  pager?: { prev: () => void; next: () => void; prevDis: boolean; nextDis: boolean } | null;
  /** Replaces the selected subject's details and grants while they load or fail. */
  sel?: ReactNode;
  grantsPager?: { prev: () => void; next: () => void; prevDis: boolean; nextDis: boolean } | null;
  /** Replaces the people found while the search loads or fails. */
  dir?: ReactNode;
  /** Replaces the found person's details while they load or fail. */
  person?: ReactNode;
  selRef?: Ref<HTMLDivElement>;
}

export function AccessView({ ac, instLabel, portal = {} }: { ac: AccessVM; instLabel: string; portal?: AccessPortal }) {
  const d = ac.dir;
  return (
    <Stack hasGutter>
      <Head
        title="Access"
        lede={`Who can do what on each cluster of the ${instLabel} instance, read live from the cluster: ClusterRoles and their bindings, SecurityContextConstraints, and OpenShift's users and groups with every grant that reaches them. Read only: a namespace's service accounts change through requests in the Quotas tab, and anything else through the platform team.`}
      />
      <Card isCompact>
        <CardBody>
          <Stack hasGutter>
            <Filter label="Cluster" options={ac.clusterOpts} />
            <Choices label="What to list" options={ac.viewOpts} />
            <Flex alignItems={{ default: "alignItemsCenter" }}>
              <FlexItem className="cp-combo">
                <SearchInput aria-label="Filter by name" placeholder="Filter by name" value={ac.q}
                  onChange={(_, value) => ac.onType({ target: { value } })} onClear={() => ac.onType({ target: { value: "" } })} />
              </FlexItem>
              <FlexItem><Small>{ac.range}</Small></FlexItem>
            </Flex>
          </Stack>
        </CardBody>
      </Card>
      <Card id="ac-list" isCompact tabIndex={-1}>
        <CardBody>
          <Stack hasGutter className="cp-wrap">
            {ac.down && <div role="alert"><Callout tone="bad" title="The cluster did not answer">{ac.downText}</Callout></div>}
            {portal.list ?? (
              <>
                {ac.up && <CellTable label="Access objects" cols={ac.cols} rows={ac.rows} busy={portal.listBusy} />}
                {portal.pager && <Pager range="" prev={portal.pager.prev} next={portal.pager.next} prevDis={portal.pager.prevDis} nextDis={portal.pager.nextDis} busy={portal.listBusy} />}
                {ac.none && <Empty>{ac.noneText}</Empty>}
              </>
            )}
            <Small>{`${ac.call} (objects:read): paged like every list, with each watch's age; a cluster that does not answer is 503 cluster-unreachable, never an empty list.`}</Small>
          </Stack>
        </CardBody>
      </Card>
      {ac.hasSel && (
        <div id="ac-sel" ref={portal.selRef} tabIndex={-1}>
          <TabCard title={ac.selTitle} pill={<Button variant="secondary" size="sm" onClick={ac.clearSel}>Close</Button>}>
            {portal.sel ?? (
              <>
                <KV rows={ac.selInfo} />
                <Title headingLevel="h3" size="md">Every grant that reaches them</Title>
                <CellTable label="Grants" cols={["Kind", "Name", "Where", "Role", "How it reaches them", "Via", "Managed by"]} rows={ac.grants} />
                {portal.grantsPager && <Pager range="" prev={portal.grantsPager.prev} next={portal.grantsPager.next} prevDis={portal.grantsPager.prevDis} nextDis={portal.grantsPager.nextDis} />}
                {ac.noGrants && <Empty>No grant reaches them on this cluster.</Empty>}
              </>
            )}
            <Small>{`${ac.selCall} (objects:read): bindings by name, through a group, and the SCCs that name them or are granted to them through RBAC.`}</Small>
          </TabCard>
        </div>
      )}
      <TabCard title="Find a person">
        <FormGroup label="Username or name (2 or more characters)" fieldId="ac-dir">
          <TextInput id="ac-dir" type="search" autoComplete="off" value={d.q} aria-describedby="ac-dir-hint" onChange={(_, value) => d.onType({ target: { value } })} />
          <Hint id="ac-dir-hint">From the organisation's directory, the people that Keycloak knows: up to ten matches.</Hint>
        </FormGroup>
        {portal.dir ?? (
          <>
            {d.open && (
              <List isPlain aria-label="People found">
                {d.items.map((p) => (
                  <ListItem key={p.label}>
                    <Button variant="secondary" size="sm" onClick={p.pick}>{p.label}</Button> <Small>{p.sub}</Small>
                  </ListItem>
                ))}
              </List>
            )}
            {d.none && <Empty>{`Nobody in the directory matches "${d.q}".`}</Empty>}
          </>
        )}
        {portal.person ?? (d.has && (
          <>
            <KV rows={d.rows} />
            {d.isUser && <div><Button variant="secondary" onClick={d.grants}>{d.grantsLabel}</Button></div>}
            {d.notUser && <Small>{d.notUserText}</Small>}
          </>
        ))}
        <Small>GET /api/v1/directory/users?q= and GET /api/v1/directory/users/{"{username}"} (objects:read). The employee ID is returned to an operator only.</Small>
      </TabCard>
    </Stack>
  );
}
