# Review of cmapi PR #884

## 0. Independent design

1. Give the click handler ownership of the focus move so it finishes before the next input action.
2. Determine the intended control from the same row or validation data used to render it.
3. Commit the row insertion or section expansion synchronously in that handler.
4. Focus the enabled control immediately after the commit and leave subsequent focus choices to the user.
5. Test the focus at click completion, then enter text in a sibling and verify both fields.

## 1. Review decision

The original Add race has a sound fix on both tabs. The broader claim that every problem link focuses its intended field is false. Four Medium findings below also exist on main. They matter here because they affect the focus guarantees under review. The review patch fixes all four. The Low finding concerns the test harness.

Line references below are relative to `head/cmapi-portal-ui/` at `b7aa66b5`. The source graph served a different checkout and reported 30 stale files, so I checked the actual snapshots and `pr.diff`.

## 2. Upstream contracts

- React documents that “flushSync in event handlers is safe” and “React cannot flush when React is already rendering.” Rendering, class lifecycle methods, layout effects and passive effects are excluded. The DOM reflects the flushed updates on return. The call can hurt performance, run pending effects and their updates, flush work outside the callback, or reveal a Suspense fallback. The DOM guarantee alone cannot make a nonexistent or hidden target focusable. [React DOM API reference](https://react.dev/reference/react-dom/flushSync)
- The lockfile resolves `@patternfly/react-core` 6.7.0. Its controlled section takes expansion from the prop and renders its children inside a region with `hidden={variant !== ExpandableSectionVariant.truncate && !propOrStateIsExpanded}`. The portal uses the default variant. Its controls stay mounted while hidden. The same commit removes the hidden attribute and applies the expanded class. An enabled input can take focus immediately, even before paint. The resize observer belongs to the truncate branch. [PatternFly v6.7.0 source](https://github.com/patternfly/patternfly-react/blob/v6.7.0/packages/react-core/src/components/ExpandableSection/ExpandableSection.tsx#L239-L312)
- The locator API says fill “focuses the element, fills it and triggers an input event after filling.” For these text inputs, the 1.64.1 injected implementation selects the contents and focuses the element, then returns `'needsinput'`. The server awaits that result before calling `await this._page.keyboard.insertText(progress, value)` for a nonempty string. The insert goes to the active control with no second lookup of the locator. A focus change between commands therefore matters. [Locator.fill](https://playwright.dev/docs/api/class-locator#locator-fill) · [Injected implementation](https://github.com/microsoft/playwright/blob/v1.64.1/packages/injected/src/injectedScript.ts) · [Server implementation](https://github.com/microsoft/playwright/blob/v1.64.1/packages/playwright-core/src/server/dom.ts#L573-L596)

## 3. Findings and regression checks

| Severity | Location | Scenario and fix | Regression check in the patch |
| --- | --- | --- | --- |
| Medium | `src/portal/NamespacesTab.tsx:345`, `:491`, `:569` | Open Missing metadata, type an invalid Line of business, run Check, then activate its problem link. The ordinary table cell has become explanatory text. The editable control has an `nsm-` prefix. Head silently leaves focus on the link. Resolve the ID using the same panel membership as the renderer. | `739-focus` asserts that the panel input becomes active. |
| Medium | `src/portal/NamespacesTab.tsx:229`, `:366`, `:462` | Check an empty extra row, then remove it. Head keeps offering a link to the deleted input. Build links from the current draft's validation result and current rows, including when an explicit Check beats the debounce. | First `484-focus` case checks that the row link disappears while the outstanding justification link remains. |
| Medium | `src/portal/NamespacesTab.tsx:309`, `:345`, `:527` | Existing editable labels ending in `on-call` and `on_call` receive the same ID. Following the second error sends a keyboard user to the first label, where typing changes the wrong value. Encode punctuation distinctly, including the escape delimiter. Use the same ID for rendering, errors and navigation. | Second `484-focus` case puts an invalid value in each field and follows each link to its named input. |
| Medium | `src/portal/NewNamespaceTab.tsx:415–420` | While a dry run is pending, focus Justification. A refusal can arrive before text insertion and move focus to the summary, dropping the keystrokes. Preserve the summary focus for an action whose initiating focus is still current. Keep row expansion and rule reloading independent of that decision. Apply the guard to Check and Submit. | `506-focus` holds the dry run, focuses Justification, releases the refusal, waits for the refusal effect's expansion, then checks the active field. Existing check `18 New namespace: a refused` covers the ordinary summary announcement. |

The complete product changes and browser checks appear in the patch appendix. Each assertion targets the head behavior described in its row.

### Low — the frame fixture ignores cancellation

At `tests/api/portal.test.mjs:4895–4899`, the stub returns array lengths as request handles and leaves native cancellation installed. If a component schedules and then cancels work during the hold, release invokes the canceled callback. A synthetic handle can also coincide with an outstanding native handle. This is a harness fidelity risk. The default ExpandableSection is already open before the hold, and the added text inputs render synchronously. I found no dependency on a PatternFly frame for the checked sequence and no observed failure on the fixed build in the supplied logs. Playwright's click actionability runs in its utility world. The page shim affects page-world callbacks, not browser painting. Each case closes its isolated context even on failure.

Report-only replacement for the body of `holdFrames`, including cancellation during release and a single timestamp for the batch:

```js
const holdFrames = (page) => page.evaluate(() => {
  const request = window.requestAnimationFrame;
  const cancel = window.cancelAnimationFrame;
  const held = new Map();
  let next = -1;
  window.requestAnimationFrame = (callback) => {
    const id = next--;
    held.set(id, callback);
    return id;
  };
  window.cancelAnimationFrame = (id) => {
    if (id < 0) held.delete(id);
    else cancel.call(window, id);
  };
  window.releaseFrames = () => {
    window.requestAnimationFrame = request;
    const now = performance.now();
    try {
      for (const [id, callback] of held) {
        held.delete(id);
        callback.call(window, now);
      }
    } finally {
      window.cancelAnimationFrame = cancel;
      delete window.releaseFrames;
    }
  };
});
```

Regression assertion within the existing check on a fresh page. Head produces `["canceled", "live"]`, and the replacement produces `["live"]`.

```js
await holdFrames(page);
assert.deepEqual(await page.evaluate(() => {
  const calls = [];
  const id = requestAnimationFrame(() => calls.push("canceled"));
  cancelAnimationFrame(id);
  requestAnimationFrame(() => calls.push("live"));
  window.releaseFrames();
  return calls;
}), ["live"]);
```

## 4. Caller and timing audit

| Path in head | Result |
| --- | --- |
| `src/components/ui.tsx:302–305` | Synchronous commit, then lookup and focus. Optional chaining makes a missing ID a silent no-op. All five call sites run from button or alert-action click handlers. No call originates in render, an effect, or a class lifecycle. |
| `NewNamespaceTab.tsx:511–514` and `NamespacesTab.tsx:400–403` (both under `src/portal/`) | Each increments its row counter once, appends with a functional setter, and passes the ID produced by the same function as the text input. Both Add buttons are inside the open, permitted table. `ExtraKeysSection.tsx:62–73,92,115–120` renders the enabled key on commit for either kind. |
| `NewNamespaceTab.tsx:460,534,570` | Client problems and mapped refusals target ordinary metadata inputs, including focusable read-only fields, the namespace input, the applicable date input, the section toggle or an existing extra input. Extra IDs start with `ns-xl` or `ns-xa`, so the update reveals a collapsed section before focusing. The toggle itself sits outside the hidden region. Unmapped refusals render as text. See `NewNamespaceTab.tsx:203–240,610–622`, `MetadataFields.tsx:63–99`, `NamespaceNameField.tsx:46` and `ExpiryField.tsx:54–56`. |
| `NamespacesTab.tsx:343–358,462` | Current extra rows use the same reveal path. Justification and the table-level toggle are directly focusable. The Missing metadata, deleted-row and ambiguous-ID cases in §3 refute the universal claim for the other targets. |
| `NamespacesTab.tsx:325–340,557–571` | The alert is offered when Git lacks required keys. The first nonfixed required field is selected from the render's Git/rule data. The setters change draft values, panel visibility and completion status. They do not change that list. `MissingMetadata.tsx:17,44,63–82` renders required fields directly, using the exact prefixed ID. If all are fixed, the fallback panel mounts with `tabIndex={-1}`. Neither target waits for optional “More” to open. |
| `NewNamespaceTab.tsx:469–475` | The frame resolves a promise after requesting expansion. Reaching the await implies a nonempty problem list. The subsequent OR short-circuits before native `reportValidity()`, so resuming this frame cannot focus a field. With no listed problems, reporting native validity can focus an invalid control as part of Check; that branch never awaited this frame. |
| Other scheduling in `src/` | The refusal summary effect is the other explicit focus move (§3). Timer sites debounce validation, search or lookup, or time out pattern checks. None queues a row focus. |

**Behavior against main.** In the submitted PR the five application changes retain the same IDs, state values and setter order. In particular, `openMissing` still applies fixed defaults without overwriting an existing draft choice, opens the panel, then clears the completion status. Moving the pure `find` ahead of those setters reads the same captured array on either version. JSX and request payload construction are identical. Commit and focus timing change, including React's documented ability to flush other pending work. The findings above concern pre-existing behavior now exposed by the stronger claim. The separate review patch intentionally changes those cases.

## 5. Evidence for check 668

At `tests/api/portal.test.mjs:4911–4928` the real click follows expansion. While page callbacks are held, the immediate focus assertion catches a legacy Add before any URL is typed. After a real fill of the key, the test models the value fill with explicit focus, frame release and keyboard insertion. The value starts empty, so the omitted select-all step makes no difference. It verifies the active value input, both strings and the New namespace byte summary.

The evidence directory records **5/5 failures** on main's build with the new test, **20/20 passes** on the fix, and the concatenated key plus empty value when the early assertion was removed. The unforced runs had **0/90** byte-summary failures. The controlled interleaving demonstrates sufficiency. The precise ordering on CI remains inferred. See `check-668-main-build-5-runs.txt`, `check-668-fixed-20-runs.txt`, `old-build-held-frame-symptom.txt`, and the before-loop summaries under `docs/reviews/2026-12-02-issue-668/evidence/`.

At `tests/api/mutants.mjs:141–143` the three replacements restore a deferred focus in the helper, the create-tab Add, and the edit-tab Add respectively. I independently counted exactly one match per replacement on head and in the review copy. Each selects check 668. The helper and create mutant fail on the first tab, and the edit mutant reaches the second. The stored separate-driver log reports those three specific assertion failures after a passing baseline. The normal runner checks *all* source strings before selecting a mutant at lines 371–373. I counted nine other stale entries on head, consistent with #882. The separate-driver evidence does not establish a successful run of the stock runner.

Local execution stopped at the load gate. The sandbox refused `sysctl -n vm.loadavg` with “Operation not permitted”. I ran no tests and did not attempt `npm ci`. All browser counts above come from the supplied evidence. The four added checks have source-level before/after expectations and await browser verification.

The patch applies cleanly against head, reverse-applies against export, and the edited browser suite passes the Node syntax check. The following appendix reproduces the complete machine-applicable patch.

## Appendix. Fixes and regression checks

```diff
--- a/cmapi-portal-ui/src/portal/NamespacesTab.tsx
+++ b/cmapi-portal-ui/src/portal/NamespacesTab.tsx
@@ -226,7 +226,6 @@
   const [blocked, setBlocked] = useState(false);
   const [attempted, setAttempted] = useState(false);
   const [done, setDone] = useState<ChangeRequest | null>(null);
-  const [problems, setProblems] = useState<{ text: string; focus: string }[]>([]);
   // The refusal of the last Submit, until the change or the namespace moves on: a 5xx or a lost answer is sent again as is.
   const [notSent, setNotSent] = useState<{ status: number; code: string; detail: string } | null>(null);
   const plan = usePatchPlan(planned?.draft != null ? planned.change : null);
@@ -306,7 +305,7 @@
   // A refusal's items on the fields they name (errorsByField), the others in the status list.
   const mapped = refusal ? errorsByField(refusal.errors, form) : null;
   const shownError = (r: KeyRow): string | null => errors[r.id] ?? (r.field ? mapped?.byField[r.field.id] : undefined) ?? null;
-  const inputId = (r: KeyRow) => r.field?.id ?? `nsx-${r.kind}-${r.key.replace(/[^A-Za-z0-9]/g, "_")}`;
+  const inputId = (r: KeyRow) => r.field?.id ?? `nsx-${r.kind}-${r.key.replace(/[^A-Za-z0-9]/g, (ch) => `_${ch.charCodeAt(0)}_`)}`;
   const lines = changeLines(rows, draft, added, form.otherKeys);
   const diffLines: (ChangeLine & { source: string })[] = planOk?.metadataDiff
     ? (["label", "annotation"] as const).flatMap((kind) => Object.entries(planOk.metadataDiff![kind === "label" ? "labels" : "annotations"]).map(([key, c]) => ({
@@ -342,7 +341,11 @@
   /** The problems that stop Check before anything is sent, each with the id of the control that it names. */
   const problemsOf = (found: DraftCheck): { text: string; focus: string }[] => {
     const out: { text: string; focus: string }[] = [];
-    for (const r of rows) if (found.rows[r.id]) out.push({ text: `${r.title}: ${found.rows[r.id]}`, focus: inputId(r) });
+    for (const r of rows) {
+      if (!found.rows[r.id]) continue;
+      const focus = r.field && inMissing.has(r.id) ? `nsm-${r.field.id}` : inputId(r);
+      out.push({ text: `${r.title}: ${found.rows[r.id]}`, focus });
+    }
     for (const kind of ["label", "annotation"] as const) {
       const check = found.extras[kind];
       added[kind].forEach((r, i) => {
@@ -355,15 +358,16 @@
     if (!why.trim()) out.push({ text: "Justification: say why this change is needed.", focus: "nsx-why" });
     return out;
   };
+  const problems = blocked && result ? problemsOf(result) : [];
   const focusOn = (id: string) => focusAfter(() => { if (id.startsWith("ns-x")) setAddOpen(true); }, id);
 
   /** Step 4: the form's own checks, then the dry run of exactly this change on the ETag it was made against. */
   const onCheck = async () => {
     setAttempted(true);
-    if (conflicts.length) { setBlocked(true); setProblems([]); return; }
+    if (conflicts.length) { setBlocked(true); return; }
     const found = result ?? await checkDraft(form, ns, rows, draft, added, git);
     const list = problemsOf(found);
-    setProblems(list);
+    if (!result) setChecked({ inputs, result: found });
     if (list.length) {
       if (list.some((p) => p.focus.startsWith("ns-x"))) setAddOpen(true);
       setBlocked(true);
--- a/cmapi-portal-ui/src/portal/NewNamespaceTab.tsx
+++ b/cmapi-portal-ui/src/portal/NewNamespaceTab.tsx
@@ -301,6 +301,7 @@
   const placing = usePlace();
   const plan = usePlan(planned?.cluster ?? "", planned?.body ?? null);
   const formRef = useRef<HTMLFormElement>(null);
+  const refusalFocusOrigin = useRef<Element | null>(null);
   const summaryRef = useRef<HTMLDivElement>(null);
 
   const form: MetaForm | null = rules.state === "ok" ? rules.data.form : null;
@@ -415,7 +416,11 @@
   useEffect(() => {
     if (!refusalKey) return;
     if (Object.keys(refusedAt).length) setExtraOpen(true);  // a refused row shows in the open section
-    summaryRef.current?.focus();                         // the summary of a refusal takes the focus (WCAG 2.2, 3.3.1)
+    // Announce the refusal unless the user has moved to another control while awaiting the answer.
+    if (document.activeElement === refusalFocusOrigin.current) {
+      summaryRef.current?.focus();
+    }
+    refusalFocusOrigin.current = null;
     if (mapped?.unknownKey) rules.reload();              // a key that the form does not show: the rules changed
   }, [refusalKey]);
 
@@ -461,6 +466,7 @@
 
   /** Check (dry run): the form's own checks first, then the browser's (required, the address); then the dry run. */
   const onCheck = async () => {
+    refusalFocusOrigin.current = document.activeElement;
     setAttempted(true);
     const found = await checkNow();
     if (!found) return;
@@ -492,6 +498,7 @@
   const onSubmit = (e: FormEvent) => {
     e.preventDefault();
     if (!canSubmit || !planned) return;
+    refusalFocusOrigin.current = document.activeElement;
     const request = JSON.stringify(planned);
     setSubmitted(JSON.stringify(planned.body));
     setMoved(null);
--- a/cmapi-portal-ui/tests/api/portal.test.mjs
+++ b/cmapi-portal-ui/tests/api/portal.test.mjs
@@ -1628,6 +1628,34 @@
       assert.equal(await page.getByLabel("Expires (optional)").getAttribute("aria-invalid"), "true");
       assert.deepEqual(errors, []);
     } finally { await context.close(); }
+  });
+
+  await check("506-focus a late refusal preserves the field chosen while Check was pending", async () => {
+    const { context, page } = await fresh({ metadataKeys: KEYS_479 });
+    expectedStatus = [422];
+    const held = Promise.withResolvers();
+    try {
+      await newTab(page);
+      await fill479(page);
+      await extraToggle(page).click();
+      await page.getByRole("button", { name: "+ Add annotation" }).click();
+      await page.getByLabel("Key of additional annotation 1").fill("runbook");
+      await extraToggle(page).click();
+      api.state.answers.push(refusedWith([{ code: "reserved_key", key: "runbook" }]));
+      api.state.hold = { match: (c) => c.method === "POST" && c.query.dryRun === "true", until: held.promise };
+      await checkButton(page).click();
+      await page.getByText("Checking with cmapi…", { exact: true }).waitFor();
+      const why = page.getByLabel("Justification", { exact: true });
+      await why.focus();
+      held.resolve();
+      // The refusal Effect reopens the section. Read focus after its update has committed.
+      await page.getByLabel("Key of additional annotation 1").waitFor();
+      assert.equal(await why.evaluate((el) => el === document.activeElement), true);
+    } finally {
+      api.state.hold = null;
+      held.resolve();
+      await context.close();
+    }
   });
 
   await check("506-11 a region picked in one environment does not hide the clusters of another", async () => {
@@ -5619,6 +5647,49 @@
     await context.close();
   });
 
+  await check("739-focus a validation link returns to the field in Missing metadata", async () => {
+    const { context, page } = await nsFresh({ namespaces: [adoptedRecord()] });
+    try {
+      await openMissing(page);
+      const lob = panel(page).getByLabel("Line of business (required)", { exact: true });
+      await lob.fill("invalid label");
+      await nsCheck(page).click();
+      await page.locator("#nsx-status").getByRole("button", { name: /^Line of business:/ }).click();
+      assert.equal(await lob.evaluate((el) => el === document.activeElement), true);
+    } finally { await context.close(); }
+  });
+
+  await check("484-focus a removed row loses its problem link", async () => {
+    const { context, page } = await nsFresh();
+    try {
+      await openNamespace(page);
+      await panel(page).getByRole("button", { name: /^Add labels and annotations/ }).click();
+      await panel(page).getByRole("button", { name: "+ Add label" }).click();
+      await nsCheck(page).click();
+      const link = page.locator("#nsx-status").getByRole("button", { name: /^New label 1:/ });
+      await link.waitFor();
+      await page.getByRole("button", { name: "Remove additional label 1" }).click();
+      await page.locator("#nsx-status").getByRole("button", { name: /^Justification:/ }).waitFor();
+      assert.equal(await link.count(), 0);
+    } finally { await context.close(); }
+  });
+
+  await check("484-focus punctuation in an existing key identifies the correct editable row", async () => {
+    const keys = ["team.company.net/on-call", "team.company.net/on_call"];
+    const record = namespaceRecord({ name: "abc-payments-dev", prefix: "abc", team: "payments",
+      extraLabels: Object.fromEntries(keys.map((key) => [key, "primary"])) });
+    const { context, page } = await nsFresh({ namespaces: [record] });
+    try {
+      await openNamespace(page);
+      for (const key of keys) await page.getByLabel(`Value of label ${key}`, { exact: true }).fill("invalid label");
+      await nsCheck(page).click();
+      for (const key of keys) {
+        await page.locator("#nsx-status").getByRole("button", { name: `${key}:`, exact: false }).click();
+        assert.equal(await page.getByLabel(`Value of label ${key}`, { exact: true }).evaluate((el) => el === document.activeElement), true);
+      }
+    } finally { await context.close(); }
+  });
+
   await check("739-N Add missing metadata: an adopted namespace offers the same fields as a change, its derived and prefix keys with their one value", async () => {
     const { context, page, errors } = await fresh({ user: "requester", clusters: NS_CLUSTERS, metadataKeys: KEYS_479, namespaces: [adoptedRecord(), ...namespacesOfMockup()] });
     await openMissing(page);
```
