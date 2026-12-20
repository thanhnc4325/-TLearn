import React from "react";

/**
 * TLearn brand primitives (tagline: Technology & Human Learning).
 *
 * Concept B "Human Knowledge": an open book (the "arms" of a reader) with a
 * head node above it, linked to two side nodes -- a person, knowledge and a
 * small network in one mark. The glyph uses `currentColor`, so the colour
 * comes from the surrounding Tailwind classes; the project's existing green
 * palette (the `indigo-*` / `slate-*` tokens in globals.css) is reused as-is,
 * nothing new is introduced.
 *
 * Static exports of the same artwork (square mark, horizontal lockup,
 * mono light/dark, favicon) live in `public/brand/`.
 */

export const BRAND_NAME = "TLearn";
export const BRAND_DESCRIPTOR = "TECHNOLOGY & HUMAN LEARNING";

export function BrandGlyph({ className }: { className?: string }) {
  return (
    <svg
      viewBox="10 9 44 41"
      className={className}
      fill="currentColor"
      aria-hidden="true"
      focusable="false"
    >
      <path d="M30.8 48.2C25.5 44 18 43.2 12 45.2V26C18 24 25.5 24.8 30.8 29Z" />
      <path d="M33.2 48.2C38.5 44 46 43.2 52 45.2V26C46 24 38.5 24.8 33.2 29Z" />
      <circle cx="32" cy="15" r="4.2" />
      <circle cx="19" cy="17" r="2.2" />
      <circle cx="45" cy="17" r="2.2" />
      <path
        d="M27.8 15.6 21 17M36.2 15.6 43 17"
        stroke="currentColor"
        strokeWidth="1.6"
        strokeLinecap="round"
        fill="none"
        opacity=".85"
      />
    </svg>
  );
}

/** "TLearn" -- exactly this spelling; `T` carries the brand accent. */
export function BrandWordmark({
  accentClassName = "text-indigo-600",
  className,
}: {
  accentClassName?: string;
  className?: string;
}) {
  return (
    <span className={className}>
      <span className={accentClassName}>T</span>Learn
    </span>
  );
}
