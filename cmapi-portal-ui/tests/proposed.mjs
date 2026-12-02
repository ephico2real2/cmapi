// #879: an element of mockups/portal/Main.dc.html that carries data-proposed="<issue>" is proposed for the owner's approval
// and not built (MOCKUP-CONTRACT.md, "Proposed in the mockup, not built"). The checks that hold the page to the mockup leave
// it out, with everything inside it; they hold the page to the rest as before.
//
// The source is read where it stands and cut by offset, so what is left is the source's own bytes: parsing it and writing
// it again would change its whitespace and its {{holes}}. This is not the browser's parser. Inside a marked element it
// needs what Main.dc.html writes anyway (a closing tag for each element that is not void, and no self-closed tag) and it
// throws with the line where that does not hold, rather than guess what a browser would repair and drop built text.

// Elements with no closing tag (the HTML standard's void elements).
const VOID = new Set(["area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"]);
// Elements whose content is text, never a tag: a "<" in the style sheet or in the logic script opens nothing.
const RAW_TEXT = new Set(["script", "style", "title", "textarea", "iframe", "noembed", "noframes", "xmp"]);
// What dc-lite renders as its children alone, or not at all (mockups/portal/runtime/dc-lite.js, compileNode): no attribute
// of these reaches the page that tests/parity-read.mjs reads.
const NOT_RENDERED = new Set(["sc-if", "sc-for", "helmet"]);
const SPACE = "[\\t\\n\\f\\r ]";

const lineOf = (source, offset) => source.slice(0, offset).split("\n").length;

// Each tag of the source in order, with its attributes read as HTML reads them: names in any case, a value in double
// quotes, single quotes or none, and a ">" that ends the tag only outside a quoted value. A comment holds no tag.
function* tags(source) {
  const next = /<!--[\s\S]*?-->|<(\/?)([a-z][^\t\n\f\r />]*)/gi;
  const end = new RegExp(`${SPACE}*(/?)>`, "y");
  const attr = new RegExp(`${SPACE}*([^\\t\\n\\f\\r /=>]+)(?:${SPACE}*=${SPACE}*(?:"([^"]*)"|'([^']*)'|([^\\t\\n\\f\\r >]+)))?`, "y");
  let found;
  while ((found = next.exec(source))) {
    if (!found[2]) continue; // a comment
    const name = found[2].toLowerCase();
    const closing = found[1] === "/";
    const attrs = new Map();
    let at = next.lastIndex;
    let ended;
    for (;;) {
      end.lastIndex = at;
      ended = end.exec(source);
      if (ended) break;
      attr.lastIndex = at;
      const field = attr.exec(source);
      if (!field) throw new Error(`line ${lineOf(source, found.index)}: <${name}> is not a tag this reader can read`);
      const key = field[1].toLowerCase();
      // As in HTML, the first of two attributes with one name stands.
      if (!attrs.has(key)) attrs.set(key, field[2] ?? field[3] ?? field[4] ?? "");
      at = attr.lastIndex;
    }
    next.lastIndex = end.lastIndex;
    yield { name, closing, selfClosed: ended[1] === "/", attrs, start: found.index, end: end.lastIndex };
    if (!closing && RAW_TEXT.has(name)) {
      const close = new RegExp(`</${name}(?=[\\t\\n\\f\\r />])`, "gi");
      close.lastIndex = next.lastIndex;
      const closed = close.exec(source);
      if (!closed) throw new Error(`line ${lineOf(source, found.index)}: <${name}> is never closed`);
      next.lastIndex = closed.index;
    }
  }
}

// The value of each marker in order, and the [start, end) of each outermost marked element.
function readProposed(source) {
  const markers = [];
  const ranges = [];
  const open = []; // the elements open inside the marked element being read, itself first
  let start = -1;
  for (const tag of tags(source)) {
    if (tag.closing) {
      if (start < 0) continue;
      const opened = open.pop();
      if (opened !== tag.name) throw new Error(`line ${lineOf(source, tag.start)}: </${tag.name}> closes <${opened}> inside a data-proposed element`);
      if (!open.length) {
        ranges.push([start, tag.end]);
        start = -1;
      }
      continue;
    }
    const marked = tag.attrs.has("data-proposed");
    if (marked && NOT_RENDERED.has(tag.name)) throw new Error(`line ${lineOf(source, tag.start)}: <${tag.name}> is not an element of the page, so it cannot carry data-proposed; mark an element inside it`);
    if (marked) markers.push(tag.attrs.get("data-proposed"));
    if (start < 0 && !marked) continue;
    const isVoid = VOID.has(tag.name);
    // HTML ignores the "/" of <x-y/>, so the element stays open and takes the closing tag meant for its parent.
    if (tag.selfClosed && !isVoid) throw new Error(`line ${lineOf(source, tag.start)}: <${tag.name}/> is self-closed in a data-proposed element; write its closing tag`);
    if (!isVoid) {
      if (start < 0) start = tag.start;
      open.push(tag.name);
    } else if (start < 0) ranges.push([tag.start, tag.end]);
  }
  if (start >= 0) throw new Error(`line ${lineOf(source, start)}: a data-proposed element is never closed: ${source.slice(start, start + 120)}`);
  return { markers, ranges };
}

/**
 * The template source with each element that carries data-proposed removed, from its opening tag to its closing tag.
 * For the checks that read Main.dc.html as text (tests/api/portal.test.mjs, mockupBlock). The rest is returned byte for
 * byte. Throws on a marked element that is never closed, so a slip in the mockup cannot hide the rest of a tab.
 */
export function withoutProposed(source) {
  let out = "";
  let from = 0;
  for (const [start, end] of readProposed(source).ranges) {
    out += source.slice(from, start);
    from = end;
  }
  return out + source.slice(from);
}

/** The value of each data-proposed attribute in the markup, in order, nested ones too. A marker with no value reads as "". */
export function proposedMarkers(source) {
  return readProposed(source).markers;
}
