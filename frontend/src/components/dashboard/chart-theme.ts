/**
 * Shared chart palette. Recharts takes plain color strings (not Tailwind
 * classes), so the brand scale from globals.css is mirrored here once --
 * every dashboard chart imports from this file instead of hard-coding hex.
 */
export const CHART_COLORS = {
  primary: "#17664f",
  primarySoft: "#7fb098",
  accent: "#d97706",
  info: "#0284c7",
  danger: "#dc2626",
  violet: "#7c3aed",
  grid: "#e5ece8",
  axis: "#71827a",
} as const;

export const CATEGORY_PALETTE = [
  CHART_COLORS.primary,
  CHART_COLORS.info,
  CHART_COLORS.accent,
  CHART_COLORS.violet,
  CHART_COLORS.primarySoft,
  CHART_COLORS.danger,
];

/** "2026-11-03" -> "03/11" (axis label) */
export function formatShortDate(iso: string): string {
  const [, m, d] = iso.split("-");
  return `${d}/${m}`;
}
