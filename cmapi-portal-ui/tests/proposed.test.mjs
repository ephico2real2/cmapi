#!/usr/bin/env node
// #879, from the review of #880: what tests/proposed.mjs leaves out of the mockup's source is exactly each marked element.
// Each case below was read wrongly, and silently, by a reader that counted tags with one regular expression.
import assert from "node:assert/strict";
import { proposedMarkers, withoutProposed } from "./proposed.mjs";

// Nothing here is a marker: a comment, the style sheet's and a script's text, names that only hold "data-proposed", an
// attribute's value that holds it, and a {{hole}}.
const built = `<!-- <script data-dc-script> <p data-proposed=1>old</p> -->
<style>.tag::after { content: "<i data-proposed=7>" }</style>
<script>const html = "<p data-proposed=8>built</p>"</script>
<div data-proposed-x="3" xdata-proposed="4" title=" data-proposed=5">visible {{e.label}}</div>
<x-y/><svg><path d="M0 0"/></svg>`;
// A marker in capitals, a ">" in a quoted value, a marked void element inside, another void one alone.
const future = `<template DATA-PROPOSED=150><p title="x>y">future<input data-proposed="840"></p></template>`;
const tail = `<script data-dc-script>if (a<b) log("<i data-proposed=9>");</script>`;
const source = built + future + "<br data-proposed=840>kept" + tail;
assert.equal(withoutProposed(source), built + "kept" + tail, "the rest comes back byte for byte, comments too");
assert.deepEqual(proposedMarkers(source), ["150", "840", "840"], "each marker once, the nested one too");
assert.deepEqual(proposedMarkers('<p data-proposed-x="150" xdata-proposed="840">ok</p>'), []);
assert.equal(withoutProposed('<p title=" data-proposed=150">kept</p>'), '<p title=" data-proposed=150">kept</p>');
assert.equal(withoutProposed("<div title=a>b data-proposed=1</div>"), "<div title=a>b data-proposed=1</div>");
assert.equal(withoutProposed("<p data-proposed=1>x>y</p>z"), "z");
assert.equal(withoutProposed("<div data-proposed=1>{{e.label}}<div>{{e.msg}}</div></div>{{built}}"), "{{built}}");
assert.equal(withoutProposed("<template><input data-proposed><span>kept</span></template>"), "<template><span>kept</span></template>");
// An unquoted value runs to the next space or ">", so it takes the "/".
assert.deepEqual(proposedMarkers("<br data-proposed=150/>"), ["150/"]);
for (const raw of ["style", "script", "textarea", "title"]) {
  const text = `<${raw}>"<em data-proposed=1>literal</em>"</${raw}>`;
  assert.equal(withoutProposed(text + "<i data-proposed=2>x</i>"), text, `<${raw}> holds text`);
  assert.deepEqual(proposedMarkers(text), []);
}

// A marked element the reader cannot bound fails, with the line, rather than take built text with it.
for (const [malformed, why] of [
  ["<main>\n<p data-proposed=150><x-y/></p>built</main>", /^line 2: <x-y\/> is self-closed/],
  ['<div data-proposed="150"/>built</div>', /^line 1: <div\/> is self-closed/],
  ["<main><p data-proposed=150><b></p>built</main>", /^line 1: <\/p> closes <b>/],
  ["<ul data-proposed=150><li>a<li>b</ul>built", /^line 1: <\/ul> closes <li>/],
  ["a\nb\n<p data-proposed=150><b>open", /^line 3: a data-proposed element is never closed/],
  // dc-lite renders <sc-if> as its children alone, so the page would not carry this marker and would be read with the region.
  ['<p>built</p>\n<sc-if value="{{a}}" data-proposed="150"><p>future</p></sc-if>', /^line 2: <sc-if> is not an element of the page/]
]) {
  assert.throws(() => withoutProposed(malformed), (e) => why.test(e.message), malformed);
  assert.throws(() => proposedMarkers(malformed), (e) => why.test(e.message), malformed);
}
console.log("ok - the text reader leaves out exactly each marked element, and fails on one it cannot bound");
