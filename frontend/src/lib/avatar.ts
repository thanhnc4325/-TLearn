/**
 * Default-avatar logic (pure, no React) shared by the UserAvatar component.
 *
 * A user without an uploaded photo gets a circle with their initials instead of
 * a stock portrait. Rules:
 *  - two or more words: first letter of the FIRST and of the LAST word
 *    ("Nguyễn Văn An" -> "NA"); if two or more words are capitalised, only those
 *    count, so "Học viên Thử nghiệm" -> "HT" (lower-case words continue a word);
 *  - one word: its first two letters ("Thành" -> "TH");
 *  - empty / null / no letters or digits at all: "U".
 * Letters are whole grapheme clusters, so Vietnamese diacritics survive even when
 * the name arrives decomposed (NFD), and are upper-cased with the Vietnamese locale.
 */
import type { UserRole } from "@/types/user";

export const AVATAR_FALLBACK_INITIALS = "U";

const segmenter =
  typeof Intl !== "undefined" && "Segmenter" in Intl
    ? new Intl.Segmenter("vi", { granularity: "grapheme" })
    : null;

function graphemes(word: string): string[] {
  if (segmenter) return Array.from(segmenter.segment(word), (s) => s.segment);
  return Array.from(word);
}

/** Grapheme clusters of a word, starting at its first letter or digit (leading "(", "'", "-" etc. are skipped). */
function letterGraphemes(word: string): string[] {
  const g = graphemes(word);
  const start = g.findIndex((c) => /[\p{L}\p{N}]/u.test(c));
  return start < 0 ? [] : g.slice(start).filter((c) => /[\p{L}\p{N}]/u.test(c));
}

export function getInitials(name: string | null | undefined): string {
  if (typeof name !== "string") return AVATAR_FALLBACK_INITIALS;
  const words = name
    .normalize("NFC")
    .split(/\s+/u)
    .map(letterGraphemes)
    .filter((g) => g.length > 0);
  if (words.length === 0) return AVATAR_FALLBACK_INITIALS;
  if (words.length === 1) return words[0].slice(0, 2).join("").toLocaleUpperCase("vi");
  // When the name is written with capitals, a lower-case word continues the previous
  // word ("Học viên Thử nghiệm" = "Học viên" + "Thử nghiệm" -> "HT"), so only the
  // capitalised words count. Otherwise (all lower case, or a single capital) use
  // every word.
  const capitalised = words.filter((g) => /\p{Lu}/u.test(g[0]));
  const pool = capitalised.length >= 2 ? capitalised : words;
  const picked = [pool[0][0], pool[pool.length - 1][0]];
  return picked.join("").toLocaleUpperCase("vi");
}

/** True when the user has a usable uploaded photo URL (non-empty after trimming). */
export function hasAvatarPhoto(avatarUrl: string | null | undefined): avatarUrl is string {
  return typeof avatarUrl === "string" && avatarUrl.trim().length > 0;
}

export interface AvatarRoleStyle {
  /** Tailwind classes for the initials circle (soft background, dark text, thin ring). */
  className: string;
  /** Vietnamese role name, used in the accessible label so role is not conveyed by colour alone. */
  label: string;
}

const ROLE_STYLES: Record<UserRole, AvatarRoleStyle> = {
  student: { className: "bg-sky-100 text-sky-800 ring-sky-200", label: "Học viên" },
  teacher: { className: "bg-teal-100 text-teal-800 ring-teal-200", label: "Giáo viên" },
  admin: { className: "bg-violet-100 text-violet-800 ring-violet-200", label: "Quản trị viên" },
};

const NEUTRAL_STYLE: AvatarRoleStyle = { className: "bg-slate-100 text-slate-700 ring-slate-200", label: "" };

export function getAvatarRoleStyle(role: string | null | undefined): AvatarRoleStyle {
  return role && Object.prototype.hasOwnProperty.call(ROLE_STYLES, role) ? ROLE_STYLES[role as UserRole] : NEUTRAL_STYLE;
}

/** Accessible name for the avatar: "Nguyễn Văn An (Học viên)", or just the name, or "Người dùng". */
export function getAvatarLabel(name: string | null | undefined, role: string | null | undefined): string {
  const n = typeof name === "string" && name.trim() ? name.trim() : "Người dùng";
  const r = getAvatarRoleStyle(role).label;
  return r ? `${n} (${r})` : n;
}
