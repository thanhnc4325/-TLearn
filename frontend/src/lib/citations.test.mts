// Run with: node --test src/lib/citations.test.mts   (Node >= 22.18 strips the types itself)
import assert from "node:assert/strict";
import { test } from "node:test";
// @ts-expect-error TS5097: Node's test runner needs the explicit extension; the app build never imports this file.
import { citedPageFromHref, linkifyCitations } from "./citations.ts";

const VALID = [8, 9];

test("a marker for a verified page becomes a link to that page", () => {
  assert.equal(linkifyCitations("Use am with I [trang 8].", VALID), "Use am with I [trang 8](#page-8).");
});

test("case, 'page' and missing-space variants of a verified page are still links", () => {
  assert.equal(linkifyCitations("[Trang 9] [page 9] [trang8]", VALID), "[trang 9](#page-9) [trang 9](#page-9) [trang 8](#page-8)");
});

test("a marker for a page that does not exist is removed, not linked", () => {
  assert.equal(linkifyCitations("Slides say so [trang 17].", VALID), "Slides say so.");
  assert.equal(linkifyCitations("Look [trang 99] here", VALID), "Look here");
});

test("a page outside the deck or never cited by this answer produces no link at all", () => {
  const out = linkifyCitations("A [trang 2] B [trang 99] C [trang 0]", VALID);
  assert.ok(!out.includes("#page-"), out);
  assert.ok(!out.includes("[trang"), out);
});

test("valid and invalid markers in one answer: only the valid one stays a link", () => {
  const out = linkifyCitations("Rule [trang 8], invented [trang 17], again [trang 9].", VALID);
  assert.equal(out, "Rule [trang 8](#page-8), invented, again [trang 9](#page-9).");
  assert.equal([...out.matchAll(/#page-(\d+)/g)].length, 2);
});

test("no verified pages (cited_pages empty) means no marker survives", () => {
  assert.equal(linkifyCitations("Fake [trang 8] and [trang 9]", []), "Fake and");
});

test("duplicated verified markers each stay a working link", () => {
  assert.equal(linkifyCitations("A [trang 8] B [trang 8]", VALID), "A [trang 8](#page-8) B [trang 8](#page-8)");
});

test("malformed markers are not turned into links", () => {
  for (const raw of ["[trang abc]", "[trang]", "[trang 8 - 9]", "(trang 8)", "[trang 8"]) {
    assert.ok(!linkifyCitations(`Rule ${raw} here`, VALID).includes("#page-"), raw);
  }
});

test("text without markers is returned exactly as is", () => {
  const raw = "**Bold**\n  - nested  item\n\nLast  line.";
  assert.equal(linkifyCitations(raw, VALID), raw);
});

test("a #page link only navigates to a verified page", () => {
  assert.equal(citedPageFromHref("#page-8", VALID), 8);
  assert.equal(citedPageFromHref("#page-9", VALID), 9);
  assert.equal(citedPageFromHref("#page-17", VALID), null); // not one of this answer's pages
  assert.equal(citedPageFromHref("#page-99", VALID), null);
  assert.equal(citedPageFromHref("#page-abc", VALID), null);
  assert.equal(citedPageFromHref("#page-8x", VALID), null);
  assert.equal(citedPageFromHref("https://example.com", VALID), null);
  assert.equal(citedPageFromHref(undefined, VALID), null);
});

test("the page a valid link opens is exactly the page in the marker (no off-by-one, no clamping)", () => {
  for (const page of VALID) {
    const link = linkifyCitations(`x [trang ${page}]`, VALID);
    const href = /\(#page-(\d+)\)/.exec(link)?.[1];
    assert.equal(citedPageFromHref(`#page-${href}`, VALID), page);
  }
});
