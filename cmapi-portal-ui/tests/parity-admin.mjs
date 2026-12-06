// The walk of the Admin tab, the KPIs tab's Reports card and the Policies tab's bundle card (#26, #27) for tests/parity.test.mjs:
// the same clicks on the mockup and on the demo build, a comparison after each (tests/parity-read.mjs). Each person of the
// mockup's "Signed in as" sees the cards and actions that their roles give; every action is walked to its confirmation, the
// portal's own check, the answer and the mockup's other answer.
import assert from "node:assert/strict";

/**
 * `h` holds parity.test.mjs's helpers: both(action), press(name), tab(label), instance(name), who(name), compare(name) and the
 * two pages (mock, real).
 */
export async function walkAdmin(h) {
  const { both, press, tab, instance, who, compare, mock, real } = h;
  const inPanel = (title, name) => both((page) => page.getByRole("group", { name: title }).getByRole("button", { name, exact: true }).click());
  const fill = (label, text) => both((page) => page.getByLabel(label, { exact: true }).fill(text));

  for (const name of ["staging", "prod", "nonprod"]) {
    await instance(name);
    await tab("Admin");
    await compare(`admin ${name}`);
  }
  await who("ola");
  await compare("admin as ola, a requester");

  await who("platform-operator");
  await compare("admin as the operator");
  assert.equal(await real.page.getByRole("button", { name: "reconcile", exact: true }).getAttribute("aria-disabled"), "true", "reconcile is off for the operator");
  await press(/^tiers-rerender$/);
  await compare("admin start asked");
  await fill("tier (required)", "medium");
  await compare("admin start one field");
  await fill("environments (required)", "dev, rnd");
  await compare("admin start filled");
  await inPanel(/^Start tiers-rerender/, "Start the operation");
  await compare("admin start answered");
  await press(/^Mockup only: show the 503/);
  await compare("admin start refused");
  await press(/^Close$/);
  await press(/^Open op-20261103-r3c1/);
  await compare("admin another operation");
  await press(/^Open op-20261103-0c4f/);
  await press(/^Cancel operation$/);
  await compare("admin cancel asked");
  await inPanel(/^Cancel op-/, "Cancel operation");
  await compare("admin cancel answered");
  await press(/^Mockup only: show the 409/);
  await compare("admin cancel refused");
  await press(/^Close$/);

  await who("ada");
  await compare("admin as the admin");
  await press(/^Reload rules$/);
  await compare("admin reload asked");
  await inPanel(/^Reload the/, "Reload rules");
  await compare("admin reloaded");
  await press(/^Mockup only: show the 409/);
  await compare("admin reload refused");
  await press(/^Close$/);
  await press(/^Pause auto-approval$/);
  await compare("admin pause asked");
  await fill("Reason (required)", "incident 1234");
  await compare("admin pause reason");
  await inPanel(/^Pause auto-approval on/, "Pause auto-approval");
  await compare("admin paused");
  await press(/^Close$/);
  await compare("admin paused card");
  await press(/^Resume auto-approval$/);
  await fill("Reason (required)", "incident 1234 closed");
  await inPanel(/^Resume auto-approval on/, "Resume auto-approval");
  await compare("admin resumed");
  await press(/^Close$/);
  await press(/^reconcile$/);
  await compare("admin reconcile asked");
  await inPanel(/^Start reconcile/, "Start the operation");
  await compare("admin reconcile started");
  await press(/^Close$/);
  await compare("admin reconcile in the list");

  // #27: the KPIs tab's Reports card, as the admin and as a person without reports:read; #26: the Policies tab's bundle card.
  await tab("KPIs");
  await compare("kpis reports");
  await both((page, which) => (which === "mock" ? page.locator(".chips[aria-label=Month]") : page.getByRole("group", { name: "Month" })).getByRole("button", { name: "2026-09" }).click());
  await compare("kpis reports another month");
  await who("ola");
  await compare("kpis reports not granted");
  await tab("Policies");
  await press(/^Bundle on each cluster/);
  await compare("policies bundle open");
  await instance("prod");
  await compare("policies bundle prod");
  await instance("nonprod");
}
