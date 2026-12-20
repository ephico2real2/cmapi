// Runs axe on a page that has stopped moving (#1059, #221). axe-core counts an element's opacity in its colours
// (axe-core 4.14.0, get-foreground-color.js: "taking into account opacity at each step"), so a tooltip or a colour that is
// still fading is reported as poor contrast, though the page at rest is fine.
import assert from "node:assert/strict";
import { AxeBuilder } from "@axe-core/playwright";

// An animation with no end (a spinner) is not waited for.
const FINITE = "(a) => a.effect?.getComputedTiming().endTime !== Infinity && a.playState !== \"finished\"";
/** How many finite animations and transitions run now. */
export const running = (page) => page.evaluate(`document.getAnimations().filter(${FINITE}).length`);
const settled = (page) => page.evaluate(`Promise.race([
  Promise.all(document.getAnimations().filter(${FINITE}).map((a) => a.finished.catch(() => undefined))),
  new Promise((_, refuse) => setTimeout(() => refuse(new Error("a transition did not end in 5 s")), 5000))])`).then(() => undefined);

/** Waits until each finite animation ended. One that ends can start another, so it looks again. */
export async function animationsEnded(page) {
  for (let round = 0; round < 5 && (round === 0 || await running(page)); round++) await settled(page);
}

/**
 * axe's result for the page at rest. `include` limits the scan to these selectors.
 *
 * The pointer stays where the last click left it, so a scroll or a resize can slide a shortened label under it and open its
 * tooltip, or slide the label away and close it. PatternFly (react-core 6.7.0, Popper.js) waits 300 ms on a timer before
 * each fade, and document.getAnimations() cannot see a fade that has not started. So the pointer first goes to the corner,
 * and the scan waits until no tooltip is in the page. `keepHover` is for a scan of a tooltip that the check opened: the
 * pointer stays, and the scan waits until the tooltip is fully shown.
 */
export async function axeAtRest(page, { include = [], keepHover = false } = {}) {
  if (!keepHover) await page.mouse.move(0, 0);
  await page.waitForFunction((shown) => {
    const tooltips = [...document.querySelectorAll(".pf-v6-c-tooltip")];
    return shown ? tooltips.length > 0 && tooltips.every((t) => getComputedStyle(t).opacity === "1") : tooltips.length === 0;
  }, keepHover);
  await animationsEnded(page);
  assert.equal(await running(page), 0, "no transition still runs when axe reads the page");
  const builder = new AxeBuilder({ page });
  for (const selector of include) builder.include(selector);
  return builder.analyze();
}
