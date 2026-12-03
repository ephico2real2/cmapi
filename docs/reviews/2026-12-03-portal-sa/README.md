# The Service accounts card in the portal (#23, #24): decisions and their sources

The build of the approved mockup's Service accounts card (`mockups/portal/Main.dc.html`, `saView()`; the owner's round of
2026-12-02, PR #906) in `cmapi-portal-ui`. Implementer: Opus 5.5. The review is recorded here when the coordinator has ruled it.
`cmapi-portal-ui/MOCKUP-CONTRACT.md`, "Where the portal's Service accounts card differs from the mockup", lists each difference
with its reason; this page gives the sources each choice rests on. Every page was read on 2026-12-03; the PatternFly behaviour
was also read in the installed source, `cmapi-portal-ui/node_modules/@patternfly/*` 6.7.0.

## Choices and the sentences they rest on

| # | Choice in the card | Source (URL, read 2026-12-03) | The sentence it rests on |
|---|---|---|---|
| 1 | Each row's actions are a kebab in the last column | https://www.patternfly.org/components/table/design-guidelines | "If an action is restricted to a single row or object, keep the action in the row's kebab/options menu, instead of in the toolbar." / "If a row includes actions (like an options menu), they should always be placed in the final column." |
| 1b | The menu is appended to document.body, so the table's scroll box cannot clip it | https://www.patternfly.org/components/table/ | "If actions menus are getting clipped by other items on the page, such as sticky columns or rows, the ActionsColumn can be passed a menuAppendTo prop to adjust where the actions menu is appended." The card passes `popperProps.appendTo: () => document.body` explicitly (PF 6.7.0 Popper's own default is the same; the doc says Td's menuAppendTo defaults to inline). |
| 2 | The kebab toggle is named "Actions for <sa>" | https://www.patternfly.org/components/menus/menu-toggle/accessibility | "If there is not text within the menu toggle, such as a kebab menu toggle, an aria-label is used on the MenuToggle." (ActionsColumn's own toggle is fixed to "Kebab toggle", so the card passes `actionsToggle`.) |
| 2b | The first item takes the focus when the menu opens | https://www.patternfly.org/components/menus/dropdown | "shouldFocusFirstItemOnOpen … Flag indicating the first menu item should be focused after opening the dropdown." |
| 2c | Escape and Tab close it | https://www.patternfly.org/components/menus/dropdown | "onOpenChangeKeys … Keys that trigger onOpenChange, defaults to tab and escape." Dropdown.js 6.7.0 then calls `toggleRef.current?.focus()`. |
| 3 | Menu button semantics | https://www.w3.org/WAI/ARIA/apg/patterns/menu-button/ | "The element with role button has aria-haspopup set to either menu or true." / "Optionally, the element with role button has a value specified for aria-controls that refers to the element with role menu." / "Enter: opens the menu and places focus on the first menu item." |
| 3b | Escape returns the focus | https://www.w3.org/WAI/ARIA/apg/patterns/menubar/ | "Escape: Close the menu that contains focus and return focus to the element or context, e.g., menu button or parent menuitem, from which the menu was opened." |
| 4 | Create service account is a disclosure of the form (aria-expanded, aria-controls) | https://www.w3.org/WAI/ARIA/apg/patterns/disclosure/ | "When the content is visible, the element with role button has aria-expanded set to true." / "Optionally, the element with role button has a value specified for aria-controls…" |
| 5 | Not PatternFly's ClipboardCopy for the token | https://www.patternfly.org/components/clipboard-copy and node_modules/@patternfly/react-core/dist/esm/components/ClipboardCopy/ClipboardCopy.js (6.7.0) | The docs: "The tooltip on the copy button updates after activating it. This helps notify users that something has been successfully copied." The source: `clipboardCopyFunc` calls `navigator.clipboard.writeText(text.toString())` without awaiting it, and the button's onClick runs `onCopy(...)` then `this.setState({ copied: true })`, so "Successfully copied to clipboard!" shows also when the browser refuses. The mockup must say when the copy is refused, so the card uses a read-only TextInput and a Button in an InputGroup, and a status line. |
| 6 | The copy can fail, and says so | https://developer.mozilla.org/en-US/docs/Web/API/Clipboard/writeText | "…returning a Promise that is resolved once the system clipboard has been updated." / "NotAllowedError DOMException: Thrown if writing to the clipboard is not allowed." / "Writing to the clipboard can only be done in a secure context." |
| 6b | | https://developer.mozilla.org/en-US/docs/Web/API/Clipboard_API | "…the specification expects that the page has been granted the Permissions API clipboard-write permission, and the browser may also require transient user activation." |
| 6c | | https://www.w3.org/TR/clipboard-apis/ (WD 24 June 2026) | writeText: "If r is false, then: Queue a global task … to reject p with "NotAllowedError" DOMException" / §11.2 "this API must not be available unless the script is executing in the context of a document that has focus." |
| 7 | Refusals and answers are inline Alerts | https://www.patternfly.org/components/alert/design-guidelines | "Use bordered inline alerts to return feedback as the result of a user action within a page without blocking the user's workflow." |
| 8 | Field errors and hints | https://www.patternfly.org/components/helper-text/accessibility; https://www.patternfly.org/components/forms/form/design-guidelines | "Give the helper text item an id, and pass that id to the main element's aria-describedby attribute." / "Default to presenting error states on a form using field level errors whenever possible." (TextInput 6.7.0 sets aria-invalid from `validated="error"`.) |
| 9 | Kind of role and Lifetime are toggle groups | https://www.patternfly.org/components/toggle-group/design-guidelines | "Toggle groups can be used when the user must select a single choice from a mutually exclusive set of options…" |
| 10 | A grant is a removable Label | https://www.patternfly.org/components/label | "onClose … Close click callback for removable labels. If present, label will have a close button." / "closeBtnAriaLabel … you should pass in a verb such as "close" or "remove" followed by the content of the label." |
| 11 | Submit request stays focusable while off | https://www.patternfly.org/components/button/accessibility | "Buttons that are aria-disabled are similar to normal disabled buttons, except they can receive focus." |
| 12 | Forbidden and empty states | https://www.patternfly.org/components/empty-state/design-guidelines | "No access empty states appear when the user doesn't have the entitlements or access permissions to view a certain feature or product area." |
| 13 | The token answer is never cached | https://www.rfc-editor.org/rfc/rfc9111#section-5.2.2.5 | "The no-store response directive indicates that a cache MUST NOT store any part of either the immediate request or the response…" The card also keeps the token out of TanStack Query's caches. |
| 14 | admin's risk, said in the plan's check list | https://kubernetes.io/docs/reference/access-authn-authz/rbac/#user-facing-roles | admin: "If used in a RoleBinding, allows read/write access to most resources in a namespace, including the ability to create roles and role bindings within the namespace." |

## Decisions that are not PatternFly's

- **One renderer for the portal and the demo.** `src/components/serviceAccounts.tsx` takes view models (the rows, a write's
  panel, the token panel). The portal builds them from the API (`src/portal/ServiceAccountsCard.tsx`), the demo from the mockup's
  `qsa` (`src/tabs/Quotas.tsx`). The parity test then holds the portal's markup to the mockup too, which separate components
  would not (the skill's "components take view-model props").
- **The token is not a Query mutation.** A mutation's `data` stays in TanStack Query's MutationCache until its `gcTime`; the
  skill says "Do not keep it in the Query cache". `useIssueToken` holds the answer in the panel's state, which closing the panel
  drops; checks 24-T and 24-C prove it is in no storage, address or log, and gone from the page after Done or another panel.
- **What the dry run checked.** The page names the checks that a 200 plan implies (the routes refuse otherwise:
  `core/access_plan.py`, `create_service_account`, `check_role`, `check_scc`), lists the plan's `metadata`, approval, warnings
  (`binding-kept`) and files. It computes no approval of its own.
- **Mockup glyphs.** The mockup's ⋮ and ✕ are text inside buttons that `aria-label` names; this pull request marks them
  `aria-hidden` in `Main.dc.html`, which changes neither its look nor its names, so the parity reads them as the decoration they
  are and PatternFly's icons stand for them.
- **The menu's row.** The mockup opens a row's menu in a table row of its own; PatternFly appends its Dropdown to the body. The
  parity reader (`tests/parity-read.mjs`) reads an open menu that a menu button controls as text, as it reads a combobox's list
  (#535), and leaves the mockup's menu row out of the table's rows.
