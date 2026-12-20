"use client";

import React, { useRef, useState, useEffect, useMemo } from "react";
import { SlidePage } from "@/types/lesson";
import { useLessonStore, DrawStroke } from "@/stores/useLessonStore";
import { newUuid } from "@/lib/uuid";
import { AlertCircle, Quote } from "lucide-react";
import { SlideImage } from "./SlideImage";
import { SlideText } from "./SlideText";

// Keep in sync with backend annotation_service (MAX_POINTS, MAX_TEXT).
const MAX_POINTS = 2000;
const MAX_TEXT = 500;

const clamp01 = (v: number) => Math.min(1, Math.max(0, v));
const textFontPx = (size: number) => 18 + size * 4;

function thin(points: { x: number; y: number }[]) {
  if (points.length <= MAX_POINTS) return points;
  const step = points.length / (MAX_POINTS - 1);
  const out = [];
  for (let i = 0; i < MAX_POINTS - 1; i++) out.push(points[Math.floor(i * step)]);
  out.push(points[points.length - 1]);
  return out;
}

function distanceToSegment(px: number, py: number, a: { x: number; y: number }, b: { x: number; y: number }) {
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  const len2 = dx * dx + dy * dy;
  const t = len2 === 0 ? 0 : Math.max(0, Math.min(1, ((px - a.x) * dx + (py - a.y) * dy) / len2));
  return Math.hypot(px - (a.x + t * dx), py - (a.y + t * dy));
}

interface SlideCanvasProps {
  lessonId: string;
  slide: SlidePage;
  totalSlides?: number;
  courseTitle?: string;
}

export function SlideCanvas({ lessonId, slide, totalSlides, courseTitle }: SlideCanvasProps) {
  const {
    zoom,
    activeTool,
    brushColor,
    brushSize,
    annotations,
    addAnnotationStroke,
    removeAnnotation,
    updateAnnotationText,
    highlightedSlide,
  } = useLessonStore();

  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [isDrawing, setIsDrawing] = useState(false);
  const [currentStroke, setCurrentStroke] = useState<{ x: number; y: number }[]>([]);
  // Inline editor of the text tool: a new text (id null) or an existing one.
  const [textEditor, setTextEditor] = useState<{ x: number; y: number; id: string | null; value: string } | null>(null);
  const committedEditor = useRef<typeof textEditor>(null);

  const isCurrentHighlighted = highlightedSlide === slide.pageNumber;
  const pageAnnotations = useMemo(
    () => annotations[slide.pageNumber] || [],
    [annotations, slide.pageNumber]
  );

  // Redraw annotations on canvas whenever page or annotations change
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    ctx.clearRect(0, 0, canvas.width, canvas.height);

    pageAnnotations.forEach((stroke) => {
      if (stroke.tool === "text") {
        if (!stroke.text || textEditor?.id === stroke.id) return;
        ctx.font = `600 ${textFontPx(stroke.size)}px sans-serif`;
        ctx.fillStyle = stroke.color;
        ctx.textBaseline = "top";
        ctx.fillText(stroke.text, stroke.points[0].x * canvas.width, stroke.points[0].y * canvas.height);
        return;
      }
      if (stroke.points.length < 2) return;
      ctx.beginPath();
      ctx.strokeStyle = stroke.tool === "highlighter" ? `${stroke.color}40` : stroke.color;
      ctx.lineWidth = stroke.tool === "highlighter" ? stroke.size * 3 : stroke.size;
      ctx.lineCap = "round";
      ctx.lineJoin = "round";

      ctx.moveTo(stroke.points[0].x * canvas.width, stroke.points[0].y * canvas.height);
      for (let i = 1; i < stroke.points.length; i++) {
        ctx.lineTo(stroke.points[i].x * canvas.width, stroke.points[i].y * canvas.height);
      }
      ctx.stroke();
    });
  }, [pageAnnotations, slide.pageNumber, textEditor?.id]);

  const toPoint = (e: React.PointerEvent<HTMLCanvasElement>) => {
    const canvas = canvasRef.current!;
    const rect = canvas.getBoundingClientRect();
    return {
      x: clamp01((e.clientX - rect.left) / rect.width),
      y: clamp01((e.clientY - rect.top) / rect.height),
    };
  };

  /** Topmost annotation under a point (canvas pixels), or null. */
  const hitTest = (p: { x: number; y: number }): DrawStroke | null => {
    const canvas = canvasRef.current;
    const ctx = canvas?.getContext("2d");
    if (!canvas || !ctx) return null;
    const px = p.x * canvas.width;
    const py = p.y * canvas.height;
    for (let i = pageAnnotations.length - 1; i >= 0; i--) {
      const s = pageAnnotations[i];
      if (s.tool === "text") {
        ctx.font = `600 ${textFontPx(s.size)}px sans-serif`;
        const w = ctx.measureText(s.text || "").width;
        const h = textFontPx(s.size);
        const x0 = s.points[0].x * canvas.width;
        const y0 = s.points[0].y * canvas.height;
        if (px >= x0 - 6 && px <= x0 + w + 6 && py >= y0 - 6 && py <= y0 + h + 6) return s;
        continue;
      }
      const tolerance = Math.max(12, (s.tool === "highlighter" ? s.size * 3 : s.size) / 2 + 8);
      for (let j = 1; j < s.points.length; j++) {
        const a = { x: s.points[j - 1].x * canvas.width, y: s.points[j - 1].y * canvas.height };
        const b = { x: s.points[j].x * canvas.width, y: s.points[j].y * canvas.height };
        if (distanceToSegment(px, py, a, b) <= tolerance) return s;
      }
    }
    return null;
  };

  const commitText = () => {
    // pointerdown on the canvas and the input's blur both commit the same editor: only the first one counts.
    if (!textEditor || committedEditor.current === textEditor) return;
    committedEditor.current = textEditor;
    const value = textEditor.value.trim().slice(0, MAX_TEXT);
    if (textEditor.id) {
      if (!value) removeAnnotation(slide.pageNumber, textEditor.id);
      else updateAnnotationText(slide.pageNumber, textEditor.id, value);
    } else if (value) {
      addAnnotationStroke(slide.pageNumber, {
        id: newUuid(),
        tool: "text",
        color: brushColor,
        size: brushSize,
        points: [{ x: textEditor.x, y: textEditor.y }],
        text: value,
      });
    }
    setTextEditor(null);
  };

  // Handle drawing events
  const handleMouseDown = (e: React.PointerEvent<HTMLCanvasElement>) => {
    if (!canvasRef.current) return;
    const p = toPoint(e);
    if (activeTool === "eraser") {
      const hit = hitTest(p);
      if (hit) removeAnnotation(slide.pageNumber, hit.id);
      return;
    }
    if (activeTool === "text") {
      // Without this the browser's default mousedown action moves focus away from the input that is opened
      // below (autoFocus), its onBlur commits the still-empty value and the editor closes immediately.
      e.preventDefault();
      if (textEditor) {
        commitText();
        return;
      }
      const hit = hitTest(p);
      if (hit && hit.tool === "text") {
        setTextEditor({ x: hit.points[0].x, y: hit.points[0].y, id: hit.id, value: hit.text || "" });
      } else {
        setTextEditor({ x: p.x, y: p.y, id: null, value: "" });
      }
      return;
    }
    if (activeTool !== "pen" && activeTool !== "highlighter") return;
    e.currentTarget.setPointerCapture?.(e.pointerId);
    setIsDrawing(true);
    setCurrentStroke([p]);
  };

  const handleMouseMove = (e: React.PointerEvent<HTMLCanvasElement>) => {
    if (!isDrawing) return;
    const canvas = canvasRef.current;
    if (!canvas) return;
    const { x, y } = toPoint(e);

    const newPoints = [...currentStroke, { x, y }];
    setCurrentStroke(newPoints);

    // Live preview
    const ctx = canvas.getContext("2d");
    if (!ctx || newPoints.length < 2) return;
    ctx.beginPath();
    ctx.strokeStyle = activeTool === "highlighter" ? `${brushColor}40` : brushColor;
    ctx.lineWidth = activeTool === "highlighter" ? brushSize * 3 : brushSize;
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    const p1 = newPoints[newPoints.length - 2];
    const p2 = newPoints[newPoints.length - 1];
    ctx.moveTo(p1.x * canvas.width, p1.y * canvas.height);
    ctx.lineTo(p2.x * canvas.width, p2.y * canvas.height);
    ctx.stroke();
  };

  const handleMouseUp = () => {
    if (!isDrawing || currentStroke.length === 0) return;
    setIsDrawing(false);

    if (activeTool !== "pen" && activeTool !== "highlighter") return;
    // A click without movement is a dot (two equal points); very long strokes are thinned to the server's limit.
    const points = thin(currentStroke.length === 1 ? [currentStroke[0], currentStroke[0]] : currentStroke);
    const newStroke: DrawStroke = {
      id: newUuid(),
      tool: activeTool,
      color: brushColor,
      size: brushSize,
      points,
    };
    addAnnotationStroke(slide.pageNumber, newStroke);
    setCurrentStroke([]);
  };

  return (
    <div className="mx-auto w-full" style={{ maxWidth: `${Math.round(1080 * (zoom / 100))}px` }}>
      {/* Slide header — lives OUTSIDE the aspect-ratio image box, so it
          never competes with the image for vertical space (that was the
          cause of the crop/scroll bug: header+image+footer previously
          shared one fixed-height 16:9 box). */}
      <div className="flex items-start justify-between px-1 pb-2">
        <div>
          <div className="flex items-center gap-2 mb-1">
            {courseTitle && (
              <>
                <span className="text-xs font-bold uppercase tracking-wider text-indigo-600 bg-indigo-50 px-2 py-0.5 rounded">
                  {courseTitle}
                </span>
                <span className="text-xs text-slate-400">|</span>
              </>
            )}
            <span className="text-xs font-semibold text-slate-500">
              Slide {slide.pageNumber}
              {totalSlides ? ` / ${totalSlides}` : ""}
            </span>
          </div>
          <h2 className="text-base sm:text-lg font-bold tracking-tight text-slate-900">
            {slide.title}
          </h2>
        </div>
        <div className="hidden sm:flex items-center gap-2">
          <span className="text-xs font-semibold text-slate-400">TLearn</span>
        </div>
      </div>

      {/* Image box: the ONLY element with the fixed 16:9 aspect ratio.
          overflow-hidden + object-contain inside guarantees the whole
          slide is always visible, scaled to fit, no cropping, no
          scrollbar — regardless of zoom level or viewport size. */}
      <div
        ref={containerRef}
        className={`relative w-full overflow-hidden rounded-xl shadow-md bg-white border transition-all duration-300 ${
          isCurrentHighlighted
            ? "ring-4 ring-indigo-500 ring-offset-2 border-indigo-400 scale-[1.01]"
            : "border-slate-200"
        }`}
        style={{ aspectRatio: "16 / 9" }}
      >
        {/* Real rendered PDF page image — the actual slide content.
            extractedText is intentionally NOT rendered here: it exists
            only to feed RAG chunking/embeddings on the backend, it is not
            meant to be the visual slide. */}
        {/* PDF pages have a rendered image. PPTX and Markdown decks have none (slide_processing.py), so their
            pages are shown as text; before Round 16 (R16-D06) they displayed only "no image" and the lesson
            content was invisible to students. */}
        {slide.imagePlaceholder ? (
          <SlideImage lessonId={lessonId} pageNumber={slide.pageNumber} />
        ) : (
          <SlideText title={slide.title} text={slide.extractedText} />
        )}

        {/* Transparent Overlay HTML5 Canvas for User Annotations */}
        <canvas
          ref={canvasRef}
          width={1920}
          height={1080}
          data-testid={`annotation-canvas-${slide.pageNumber}`}
          data-annotation-count={pageAnnotations.length}
          onPointerDown={handleMouseDown}
          onPointerMove={handleMouseMove}
          onPointerUp={handleMouseUp}
          onPointerLeave={handleMouseUp}
          className={`absolute inset-0 h-full w-full touch-none ${
            activeTool === "cursor" || activeTool === "notes"
              ? "pointer-events-none"
              : activeTool === "text"
                ? "cursor-text pointer-events-auto"
                : "cursor-crosshair pointer-events-auto"
          }`}
        />

        {textEditor && (
          <input
            autoFocus
            data-testid="annotation-text-input"
            value={textEditor.value}
            maxLength={MAX_TEXT}
            placeholder="Nhập chú thích, Enter để lưu"
            onChange={(e) => setTextEditor({ ...textEditor, value: e.target.value })}
            onKeyDown={(e) => {
              if (e.key === "Enter") commitText();
              if (e.key === "Escape") {
                committedEditor.current = textEditor; // cancelled: a following blur must not save it
                setTextEditor(null);
              }
            }}
            onBlur={commitText}
            style={{ left: `${textEditor.x * 100}%`, top: `${textEditor.y * 100}%`, color: brushColor }}
            className="absolute z-10 min-w-40 max-w-[60%] rounded border border-indigo-400 bg-white/90 px-1.5 py-0.5 text-sm font-semibold shadow-sm focus:outline-none"
          />
        )}
      </div>

      {/* Supplementary structured content — only rendered when the backend
          actually populated these fields (currently always empty for real
          ingested PDFs, kept for forward-compatibility); lives in normal
          document flow below the image, never inside its fixed-ratio box. */}
      {(slide.bulletPoints?.length ||
        slide.dialogueExample?.length ||
        slide.keyVocabulary?.length ||
        slide.grammarFocus) && (
        <div className="mt-4 space-y-4 rounded-xl border border-slate-200 bg-white p-4 sm:p-6">
          {slide.bulletPoints && slide.bulletPoints.length > 0 && (
            <ul className="space-y-2.5">
              {slide.bulletPoints.map((bp, idx) => (
                <li key={idx} className="flex items-start gap-3 text-sm sm:text-base text-slate-800">
                  <span className="mt-1.5 h-2 w-2 shrink-0 rounded-full bg-indigo-600" />
                  <span className="leading-relaxed">{bp}</span>
                </li>
              ))}
            </ul>
          )}

          {slide.dialogueExample && slide.dialogueExample.length > 0 && (
            <div className="space-y-2.5 rounded-xl border border-indigo-100 bg-indigo-50/40 p-4">
              <div className="flex items-center gap-1.5 text-xs font-bold uppercase tracking-wider text-indigo-700">
                <Quote className="h-4 w-4" /> Kịch bản hội thoại thực tế
              </div>
              <div className="space-y-2">
                {slide.dialogueExample.map((d, idx) => (
                  <div key={idx} className="text-xs sm:text-sm">
                    <span className="font-bold text-slate-900">{d.speaker}: </span>
                    <span className="italic text-slate-800 font-medium">&quot;{d.text}&quot;</span>
                    <p className="text-xs text-slate-500 mt-0.5">↳ {d.translation}</p>
                  </div>
                ))}
              </div>
            </div>
          )}

          {slide.keyVocabulary && slide.keyVocabulary.length > 0 && (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              {slide.keyVocabulary.map((v, idx) => (
                <div key={idx} className="rounded-lg border border-slate-200 bg-white p-3 shadow-2xs">
                  <div className="flex items-center justify-between">
                    <span className="text-sm font-bold text-indigo-600">{v.word}</span>
                    <span className="text-xs font-mono text-slate-500">{v.phonetics}</span>
                  </div>
                  <p className="mt-1 text-xs text-slate-700">{v.definition}</p>
                  <p className="mt-1 text-xs text-slate-500 italic">Ví dụ: &quot;{v.example}&quot;</p>
                </div>
              ))}
            </div>
          )}

          {slide.grammarFocus && (
            <div className="rounded-lg border border-amber-200 bg-amber-50/60 p-3.5 text-xs sm:text-sm">
              <div className="flex items-center gap-1.5 font-bold text-amber-900">
                <AlertCircle className="h-4 w-4 text-amber-600" />
                <span>Trọng tâm ngữ pháp: {slide.grammarFocus.rule}</span>
              </div>
              <p className="mt-1 text-xs text-amber-800 leading-relaxed">
                {slide.grammarFocus.explanation}
              </p>
              <div className="mt-2 space-y-1">
                {slide.grammarFocus.examples.map((ex, i) => (
                  <div key={i} className="text-xs text-amber-950 font-medium">
                    • {ex}
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      )}

      {/* Slide Footer */}
      <div className="mt-2 flex items-center justify-between px-1 text-xs text-slate-400">
        <span>{courseTitle ? `Khóa học: ${courseTitle}` : ""}</span>
        <span>© TLearn Presentation Engine</span>
      </div>
    </div>
  );
}

