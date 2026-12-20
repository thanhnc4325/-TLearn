"use client";

import React, { useState, useEffect } from "react";
import { lessonsService } from "@/services/lessons.service";
import { ImageOff, Loader2 } from "lucide-react";

interface SlideImageProps {
  lessonId: string;
  pageNumber: number;
}

/**
 * Renders the real rendered PDF/slide page image (PNG) via the authorized
 * backend endpoint GET /lessons/{lesson_id}/slides/{page_number} — the raw
 * bytes are fetched with the Bearer token (an <img> tag can't send one
 * itself) and turned into a local object URL.
 */
export function SlideImage({ lessonId, pageNumber }: SlideImageProps) {
  // The stored result is tagged with the slide it belongs to; "loading" is
  // derived (tag differs from the current slide), so the effect only sets
  // state from the async callbacks.
  const slideKey = `${lessonId}:${pageNumber}`;
  const [loaded, setLoaded] = useState<{ key: string; url: string | null; error: string | null } | null>(
    null
  );

  useEffect(() => {
    let cancelled = false;
    let currentUrl: string | null = null;

    lessonsService
      .getSlideImageBlob(lessonId, pageNumber)
      .then((blob) => {
        if (cancelled) return;
        currentUrl = URL.createObjectURL(blob);
        setLoaded({ key: slideKey, url: currentUrl, error: null });
      })
      .catch((err) => {
        if (!cancelled) {
          setLoaded({
            key: slideKey,
            url: null,
            error: err instanceof Error ? err.message : "Không thể tải hình ảnh slide.",
          });
        }
      });

    return () => {
      cancelled = true;
      if (currentUrl) URL.revokeObjectURL(currentUrl);
    };
  }, [lessonId, pageNumber, slideKey]);

  const current = loaded && loaded.key === slideKey ? loaded : null;
  const isLoading = current === null;
  const error = current?.error ?? null;
  const objectUrl = current?.url ?? null;

  // This component always fills its parent, which must be a positioned
  // (relative) box with a fixed aspect-ratio — see SlideCanvas.tsx. Using
  // `absolute inset-0` + `object-contain` (rather than `w-full` with auto
  // height) is what guarantees the whole slide fits without cropping or
  // needing a scrollbar, regardless of zoom/viewport size.
  if (isLoading) {
    return (
      <div className="absolute inset-0 flex items-center justify-center bg-slate-100">
        <Loader2 className="h-6 w-6 animate-spin text-slate-400" />
      </div>
    );
  }

  if (error || !objectUrl) {
    return (
      <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 bg-slate-100 text-slate-400">
        <ImageOff className="h-6 w-6" />
        <p className="text-xs">{error || "Không có hình ảnh cho trang này."}</p>
      </div>
    );
  }

  return (
    <img
      src={objectUrl}
      alt={`Slide ${pageNumber}`}
      className="absolute inset-0 h-full w-full object-contain"
    />
  );
}
