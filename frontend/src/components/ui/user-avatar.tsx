"use client";

import * as React from "react";
import { cn } from "@/lib/utils";
import { getAvatarLabel, getAvatarRoleStyle, getInitials, hasAvatarPhoto } from "@/lib/avatar";

/**
 * The one avatar used everywhere a user is shown.
 *  - avatarUrl set  -> the uploaded photo, unchanged (the URL is never rewritten);
 *  - otherwise, or if the photo fails to load -> a circle with the user's initials,
 *    tinted by role (student blue, teacher teal, admin purple).
 * The role is also in the accessible label/tooltip, so colour is not the only signal.
 */
const SIZES = {
  xs: "h-6 w-6 text-[10px]",
  sm: "h-9 w-9 text-sm",
  md: "h-10 w-10 text-sm",
  lg: "h-12 w-12 text-base",
  xl: "h-24 w-24 text-3xl",
} as const;

export interface UserAvatarProps {
  name?: string | null;
  role?: string | null;
  avatarUrl?: string | null;
  size?: keyof typeof SIZES;
  className?: string;
  /** Set when a visible name sits right next to the avatar, so screen readers do not read it twice. */
  decorative?: boolean;
}

export function UserAvatar({ name, role, avatarUrl, size = "md", className, decorative = false }: UserAvatarProps) {
  const [failedUrl, setFailedUrl] = React.useState<string | null>(null);
  const label = getAvatarLabel(name, role);
  const a11y = decorative ? { "aria-hidden": true as const } : { role: "img" as const, "aria-label": label };
  const base = cn("inline-flex shrink-0 select-none items-center justify-center overflow-hidden rounded-full", SIZES[size], className);

  if (hasAvatarPhoto(avatarUrl) && failedUrl !== avatarUrl) {
    return (
      // eslint-disable-next-line @next/next/no-img-element -- user-uploaded URL of any host; next/image would need every host whitelisted
      <img
        src={avatarUrl}
        alt={decorative ? "" : label}
        title={label}
        data-avatar="photo"
        onError={() => setFailedUrl(avatarUrl)}
        className={cn(base, "object-cover ring-1 ring-slate-200")}
      />
    );
  }

  return (
    <span
      {...a11y}
      title={label}
      data-avatar="initials"
      className={cn(base, "font-semibold leading-none tracking-wide ring-1", getAvatarRoleStyle(role).className)}
    >
      {getInitials(name)}
    </span>
  );
}
