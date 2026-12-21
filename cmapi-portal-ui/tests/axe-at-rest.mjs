// Runs axe on a page whose colours have stopped moving (#1059, #221). axe-core counts an element's opacity in its colours
// (axe-core 4.14.0, get-foreground-color.js: "taking into account opacity at each step"), so a tooltip that is still fading
// is reported as poor contrast, though the page at rest is fine.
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
 * Runs `read` while no tooltip can fade. PatternFly (react-core 6.7.0, Popper.js) shows and hides a tooltip on 300 ms
 * timers that set its inline opacity, with an inline opacity transition. This style turns the transition off for the whole
 * read, so a timer that fires during it jumps to its end value, and a transition already running is cancelled (CSS
 * Transitions §3). The pointer, the focus and the tooltips stay as the check left them. `expectedTooltip` is the text of a
 * tooltip that must be shown.
 */
export async function readAtRest(page, read, expectedTooltip = null) {
  const style = await page.addStyleTag({ content: ":root .pf-v6-c-tooltip { transition-property: none !important; }" });
  try {
    await page.waitForFunction((expected) => {
      const tips = [...document.querySelectorAll(".pf-v6-c-tooltip")];
      if (expected !== null && !tips.some((t) => t.textContent === expected)) return false;
      return tips.every((t) => t.style.opacity === "1")
        && !document.getAnimations().some((a) => a.effect?.getComputedTiming().endTime !== Infinity && a.playState !== "finished");
    }, expectedTooltip, { timeout: 8000 });
    // Awaited here, so the style stays until the read ends.
    return await read();
  } finally {
    await style.evaluate((el) => el.remove());
  }
}

/** axe's result for the page at rest. `include` limits the scan to these selectors. */
export function axeAtRest(page, { include = [], expectedTooltip } = {}) {
  const builder = new AxeBuilder({ page });
  for (const selector of include) builder.include(selector);
  return readAtRest(page, () => builder.analyze(), expectedTooltip);
}
