// Pure active-item rule for the top navigation (no React) so it can be unit-tested with the Node test runner.

export interface ActiveNavCandidate {
  href: string;
  /** Optional exact rule (Admin items use one); otherwise the item matches its href and everything below it. */
  match?: (path: string) => boolean;
}

const matches = (path: string, item: ActiveNavCandidate) =>
  typeof item.match === "function" ? item.match(path) : path === item.href || path.startsWith(item.href + "/");

/**
 * Index of the ONE item to mark active for `path`, or -1.
 * Among matching items the most specific href wins (longest); on a tie (two items with the same href) the first item in
 * display order wins, so at most one item is ever active.
 */
export function activeNavIndex(path: string, items: readonly ActiveNavCandidate[]): number {
  let best = -1;
  items.forEach((item, i) => {
    if (!matches(path, item)) return;
    if (best === -1 || item.href.length > items[best].href.length) best = i;
  });
  return best;
}
