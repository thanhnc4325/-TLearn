/**
 * Citation markers in AI Tutor answers (frontend half of D3).
 *
 * The backend already removes invalid `[trang N]` markers from new answers, but the chat
 * history also holds older answers saved before that fix, and the page-jump button must
 * never depend on the model having been well behaved. A marker becomes a button ONLY when
 * N is one of the answer's own verified pages (`citedPages`); any other marker is removed
 * from the displayed text. (`jumpToPage` clamps to the deck, so an invented `[trang 99]`
 * used to send the user to the last slide.)
 *
 * Pure functions, no imports: unit-tested with `node --test src/lib/citations.test.mts`.
 */

/** The strict form the renderer understands: [trang 8], [Trang 8], [page 8], [trang8]. */
const MARKER = /\[\s*(?:trang|page)\s*(\d{1,4})\s*\]/gi;

/**
 * Turns markers for verified pages into markdown links `[trang N](#page-N)` and deletes
 * every other marker (invented page, page the answer never used, page outside the deck).
 */
export function linkifyCitations(text: string, validPages: readonly number[]): string {
  const valid = new Set(validPages);
  let removed = false;
  const out = text.replace(MARKER, (_marker: string, digits: string) => {
    const page = Number(digits);
    if (valid.has(page)) return `[trang ${page}](#page-${page})`;
    removed = true;
    return "";
  });
  if (!removed) return out;
  // Tidy only what a removal can leave behind.
  return out
    .replace(/[ \t]+([.,;:!?)])/g, "$1")
    .replace(/(\S)[ \t]{2,}(?=\S)/g, "$1 ")
    .replace(/[ \t]+$/gm, "");
}

/**
 * The page a `#page-N` link may jump to, or null when the link is not a citation of a
 * verified page. Used by the renderer as a second line of defence against hand-written
 * `[x](#page-9)` links in the model's output.
 */
export function citedPageFromHref(href: string | undefined, validPages: readonly number[]): number | null {
  if (!href || !href.startsWith("#page-")) return null;
  const digits = href.slice("#page-".length);
  if (!/^\d{1,4}$/.test(digits)) return null;
  const page = Number(digits);
  return validPages.includes(page) ? page : null;
}
