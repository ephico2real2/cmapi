// Where focus goes when a confirmation dialog closes.
import { useEffect, useRef } from "react";

/**
 * PatternFly's Modal gives focus back to the control that opened the dialog. An answer can remove that control (a cancelled
 * request has no menu, a retried one no Retry, a requested delete no "Delete namespace"), and focus would then fall to the
 * page's body, where a keyboard or a screen reader starts again from the top. `next` names the element of the next step for
 * that case. WAI-ARIA APG, Dialog (Modal), read 2026-12-03: "When a dialog closes, focus returns to the element that invoked the
 * dialog unless either: The invoking element no longer exists. Then, focus is set on another element that provides logical
 * work flow." (https://www.w3.org/WAI/ARIA/apg/patterns/dialog-modal/)
 */
export function useFocusAfterDialog(open: boolean, next: () => HTMLElement | null | undefined): void {
  const wasOpen = useRef(false);
  useEffect(() => {
    // The Modal's own return of focus ran when it unmounted, before this effect: a body in focus says its control is gone.
    if (wasOpen.current && !open && (!document.activeElement || document.activeElement === document.body)) next()?.focus();
    wasOpen.current = open;
  }, [open]);
}
