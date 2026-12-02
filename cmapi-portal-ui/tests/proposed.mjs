// #879: an element of mockups/portal/Main.dc.html that carries data-proposed="<issue>" is proposed for the owner's approval
// and not built (MOCKUP-CONTRACT.md, "Proposed in the mockup, not built"). The checks that hold the page to the mockup leave
// it out, with everything inside it; they hold the page to the rest as before.

// Elements with no closing tag (the HTML standard's void elements).
const VOID = new Set(["area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"]);
// A tag, read as HTML reads it: a ">" inside a quoted attribute does not end it.
const TAG = /<(\/?)([a-zA-Z][\w-]*)((?:[^>"']|"[^"]*"|'[^']*')*)>/g;
const MARKED = /\sdata-proposed(?:\s*=|[\s/>]|$)/;

/**
 * The template source with each element that carries data-proposed removed, from its opening tag to its closing tag.
 * For the checks that read Main.dc.html as text (tests/api/portal.test.mjs, mockupBlock). Throws on a marked element
 * that is never closed, so a slip in the mockup cannot hide the rest of a tab.
 */
export function withoutProposed(source) {
  // Only the markup is read: the logic script that follows it holds "<" in code, which is no tag.
  const script = source.search(/<script\b[^>]*\sdata-dc-script/i);
  const tail = script < 0 ? "" : source.slice(script);
  const html = (script < 0 ? source : source.slice(0, script)).replace(/<!--[\s\S]*?-->/g, "");
  let out = "";
  let from = 0;
  let start = -1;
  let depth = 0;
  for (const m of html.matchAll(TAG)) {
    const [whole, closing, name, attrs] = m;
    // As in HTML, a "/" before ">" does not close an element that is not void.
    const opens = !closing && !VOID.has(name.toLowerCase());
    if (start < 0) {
      if (!closing && MARKED.test(attrs)) {
        out += html.slice(from, m.index);
        if (!opens) from = m.index + whole.length;
        else { start = m.index; depth = 1; }
      }
      continue;
    }
    if (opens) depth++;
    else if (closing) depth--;
    if (depth === 0) {
      from = m.index + whole.length;
      start = -1;
    }
  }
  if (start >= 0) throw new Error(`a data-proposed element is never closed: ${html.slice(start, start + 120)}`);
  return out + html.slice(from) + tail;
}

/** The value of each data-proposed attribute in the markup, in order. A marker with no value reads as "". */
export function proposedMarkers(source) {
  const script = source.search(/<script\b[^>]*\sdata-dc-script/i);
  const html = (script < 0 ? source : source.slice(0, script)).replace(/<!--[\s\S]*?-->/g, "");
  const values = [];
  for (const [, closing, , attrs] of html.matchAll(TAG)) {
    if (closing) continue;
    const m = /\sdata-proposed(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+)))?/.exec(attrs);
    if (m) values.push(m[1] ?? m[2] ?? m[3] ?? "");
  }
  return values;
}
