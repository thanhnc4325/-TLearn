/** Score display: at most 2 decimals, no trailing zeros (31.25, 12.5, 81). The stored values keep full precision; only the display is rounded. */
export function formatScore(n: number): string {
  if (!Number.isFinite(n)) return "-";
  return String(Math.round(n * 100) / 100);
}
