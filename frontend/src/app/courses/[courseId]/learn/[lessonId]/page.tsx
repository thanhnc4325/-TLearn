"use client";

import React, { useCallback, useEffect, useState } from "react";
import { useAsyncLoad } from "@/hooks/useAsyncLoad";
import { useParams } from "next/navigation";
import { lessonsService } from "@/services/lessons.service";
import { coursesService } from "@/services/courses.service";
import { Lesson, StudentNote, TeacherNote } from "@/types/lesson";
import { Course } from "@/types/course";
import { useLessonStore, LESSON_AI_INLINE_QUERY, LESSON_OUTLINE_INLINE_QUERY } from "@/stores/useLessonStore";
import { useAuthStore } from "@/stores/useAuthStore";
import { LessonHeader } from "@/features/lesson-viewer/LessonHeader";
import { LessonOutlineSidebar } from "@/features/lesson-viewer/LessonOutlineSidebar";
import { AnnotationToolbar } from "@/features/lesson-viewer/AnnotationToolbar";
import { SlideCanvas } from "@/features/lesson-viewer/SlideCanvas";
import { SlideNavigationBar } from "@/features/lesson-viewer/SlideNavigationBar";
import { TeacherNoteCard } from "@/features/lesson-viewer/TeacherNoteCard";
import { StudentNoteCard } from "@/features/lesson-viewer/StudentNoteCard";
import { SlideActionFooter } from "@/features/lesson-viewer/SlideActionFooter";
import { AIChatDrawer } from "@/features/ai-assistant/AIChatDrawer";

export default function LessonViewerPage() {
  const params = useParams();
  const courseId = params?.courseId as string;
  const lessonId = params?.lessonId as string;

  // Notes saved in this session, layered over the loaded lesson (keyed by
  // lesson id so they never leak into another lesson).
  const [savedNotes, setSavedNotes] = useState<{
    lessonId: string;
    teacher: Record<number, TeacherNote>;
    student: Record<number, StudentNote>;
  }>({ lessonId: "", teacher: {}, student: {} });

  const { user } = useAuthStore();
  const canEditTeacherNotes = user?.role === "teacher" || user?.role === "admin";
  const isStudent = user?.role === "student";

  const handleTeacherNoteSaved = (pageNumber: number, note: TeacherNote) => {
    setSavedNotes((prev) => {
      const base = prev.lessonId === lessonId ? prev : { lessonId, teacher: {}, student: {} };
      return { ...base, teacher: { ...base.teacher, [pageNumber]: note } };
    });
  };

  const handleStudentNoteSaved = (pageNumber: number, note: StudentNote) => {
    setSavedNotes((prev) => {
      const base = prev.lessonId === lessonId ? prev : { lessonId, teacher: {}, student: {} };
      return { ...base, student: { ...base.student, [pageNumber]: note } };
    });
  };

  const {
    currentPage,
    viewMode,
    isOutlineOpen,
    toggleOutline,
    isAIPanelOpen,
    toggleAIPanel,
    setTotalPages,
  } = useLessonStore();

  const [isFullscreen, setIsFullscreen] = useState(false);

  // Per-lesson viewer state (page, slide feedback, drawings) is keyed by page number only, so it must start
  // fresh for every lesson; otherwise "Bài tiếp theo" opened the next lesson at the previous lesson's page.
  useEffect(() => {
    useLessonStore.setState({ currentPage: 1, highlightedSlide: null, slideFeedback: {}, annotations: {} });
  }, [lessonId]);

  // R-01/R-02: open each side panel on arrival only where it fits inline next to the slide; below that width it
  // would be an overlay drawer covering the slide, so it starts closed and the header buttons open it on demand.
  // After this the user's own toggles are never overridden, except that a panel whose inline area disappears while
  // the window shrinks is closed rather than turning into an overlay over the slide.
  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
    const outlineMq = window.matchMedia(LESSON_OUTLINE_INLINE_QUERY);
    const aiMq = window.matchMedia(LESSON_AI_INLINE_QUERY);
    useLessonStore.setState({ isOutlineOpen: outlineMq.matches, isAIPanelOpen: aiMq.matches });
    const onOutlineChange = (e: MediaQueryListEvent) => {
      if (!e.matches) useLessonStore.getState().toggleOutline(false);
    };
    const onAiChange = (e: MediaQueryListEvent) => {
      if (!e.matches) useLessonStore.getState().toggleAIPanel(false);
    };
    outlineMq.addEventListener("change", onOutlineChange);
    aiMq.addEventListener("change", onAiChange);
    return () => {
      outlineMq.removeEventListener("change", onOutlineChange);
      aiMq.removeEventListener("change", onAiChange);
    };
  }, []);

  // Round 17: a Student's annotations are saved on the server (per slide page) and reloaded here; for any other
  // role the drawing tools stay local-only (shown as such in the toolbar).
  const loadAnnotations = useLessonStore((s) => s.loadAnnotations);
  const userRole = user?.role;
  useEffect(() => {
    if (lessonId && userRole) loadAnnotations(lessonId, userRole === "student");
  }, [lessonId, userRole, loadAnnotations]);

  const fetchLesson = useCallback(
    () =>
      Promise.all([
        lessonsService.getLessonById(lessonId),
        courseId ? coursesService.getCourseById(courseId) : Promise.resolve(null),
      ]).then((result) => {
        const lessonResult = result[0];
        setTotalPages(lessonResult.totalSlides || lessonResult.slides.length || 1);
        return result;
      }),
    [lessonId, courseId, setTotalPages]
  );
  const { data: loaded, error, loading: isLoading } = useAsyncLoad(
    fetchLesson,
    "Không thể tải bài học.",
    !!lessonId
  );
  const loadedLesson: Lesson | null = loaded ? loaded[0] : null;
  const course: Course | null = loaded ? loaded[1] : null;
  const lesson: Lesson | null =
    loadedLesson && savedNotes.lessonId === loadedLesson.id
      ? {
          ...loadedLesson,
          teacherNotes: { ...loadedLesson.teacherNotes, ...savedNotes.teacher },
          studentNotes: { ...loadedLesson.studentNotes, ...savedNotes.student },
        }
      : loadedLesson;

  if (isLoading) {
    return (
      <div className="flex h-dvh w-full items-center justify-center bg-slate-100">
        <p className="text-sm text-slate-500">Đang tải bài học...</p>
      </div>
    );
  }

  if (error || !lesson) {
    return (
      <div className="flex h-dvh w-full items-center justify-center bg-slate-100">
        <p className="text-sm text-red-600">{error || "Không tìm thấy bài học."}</p>
      </div>
    );
  }

  if (lesson.slides.length === 0) {
    return (
      <div className="flex h-dvh w-full flex-col items-center justify-center gap-2 bg-slate-100">
        <p className="text-sm text-slate-600 font-medium">{lesson.title}</p>
        <p className="text-xs text-slate-500">Bài học này chưa có slide nào sẵn sàng.</p>
        <SlideActionFooter courseId={courseId} lessonId={lesson.id} initialStatus={lesson.status} isStudent={isStudent} hasSlides={false} />
      </div>
    );
  }

  const toggleFullscreen = () => {
    if (!document.fullscreenElement) {
      document.documentElement.requestFullscreen().catch(() => {});
      setIsFullscreen(true);
    } else {
      document.exitFullscreen().catch(() => {});
      setIsFullscreen(false);
    }
  };

  const currentSlide =
    lesson.slides.find((s) => s.pageNumber === currentPage) || lesson.slides[0];

  return (
    <div className="flex h-dvh w-full flex-col overflow-hidden bg-slate-100 font-sans">
      {/* 1. Top Header */}
      <LessonHeader
        courseId={courseId}
        lessonId={lesson.id}
        courseTitle={course?.title || ""}
        lessonTitle={lesson.title}
      />

      {/* 2. Main 3-Column Coordinated Workspace */}
      <div className="relative flex flex-1 overflow-hidden">
        {/* ============================================================== */}
        {/* COLUMN 1: LEFT - Lesson Outline Sidebar (Desktop & Mobile)     */}
        {/* ============================================================== */}
        {isOutlineOpen && (
          <div className="hidden xl:flex w-72 shrink-0 flex-col h-full bg-white z-10 transition-all duration-200 shadow-xs">
            <LessonOutlineSidebar lesson={lesson} />
          </div>
        )}

        {/* Mobile Left Drawer Backdrop */}
        {isOutlineOpen && (
          <div className="xl:hidden fixed inset-0 z-50 flex">
            <div
              className="fixed inset-0 bg-black/50 backdrop-blur-xs"
              onClick={() => toggleOutline(false)}
            />
            <div className="relative z-10 w-72 max-w-[85vw] h-full bg-white shadow-2xl">
              <LessonOutlineSidebar
                lesson={lesson}
                onCloseMobile={() => toggleOutline(false)}
              />
            </div>
          </div>
        )}

        {/* ============================================================== */}
        {/* COLUMN 2: CENTER - Slide Viewer Workspace                      */}
        {/* ============================================================== */}
        <main className="flex flex-1 flex-col overflow-hidden bg-slate-100/80">
          {/* Top Annotation Toolbar */}
          <AnnotationToolbar
            onToggleFullscreen={toggleFullscreen}
            isFullscreen={isFullscreen}
          />

          {/* Slide Stage Area (Scrollable Canvas Area) */}
          <div className="flex-1 overflow-y-auto p-3 sm:p-6 flex flex-col items-center">
            {viewMode === "single" ? (
              // Single Page Mode
              <div className="w-full flex flex-col items-center">
                <SlideCanvas
                  lessonId={lesson.id}
                  slide={currentSlide}
                  totalSlides={lesson.totalSlides}
                  courseTitle={course?.title}
                />
                <TeacherNoteCard
                  lessonId={lesson.id}
                  teacherNotes={lesson.teacherNotes}
                  pageNumber={currentSlide.pageNumber}
                  canEdit={canEditTeacherNotes}
                  onSaved={handleTeacherNoteSaved}
                />
                {isStudent && (
                  <StudentNoteCard
                    key={currentSlide.pageNumber}
                    lessonId={lesson.id}
                    studentNotes={lesson.studentNotes}
                    pageNumber={currentSlide.pageNumber}
                    onSaved={handleStudentNoteSaved}
                  />
                )}
                <SlideActionFooter courseId={courseId} lessonId={lesson.id} slidePageId={currentSlide.id} initialStatus={lesson.status} isStudent={isStudent} />
              </div>
            ) : (
              // Continuous Scroll Mode
              <div className="w-full space-y-10 max-w-5xl flex flex-col items-center">
                {lesson.slides.map((s) => (
                  <div key={s.id} className="w-full flex flex-col items-center">
                    <SlideCanvas
                      lessonId={lesson.id}
                      slide={s}
                      totalSlides={lesson.totalSlides}
                      courseTitle={course?.title}
                    />
                    <TeacherNoteCard
                      lessonId={lesson.id}
                      teacherNotes={lesson.teacherNotes}
                      pageNumber={s.pageNumber}
                      canEdit={canEditTeacherNotes}
                      onSaved={handleTeacherNoteSaved}
                    />
                    {isStudent && (
                      <StudentNoteCard
                        lessonId={lesson.id}
                        studentNotes={lesson.studentNotes}
                        pageNumber={s.pageNumber}
                        onSaved={handleStudentNoteSaved}
                      />
                    )}
                  </div>
                ))}
                <SlideActionFooter courseId={courseId} lessonId={lesson.id} slidePageId={currentSlide.id} initialStatus={lesson.status} isStudent={isStudent} />
              </div>
            )}
          </div>

          {/* Bottom Slide Navigation Bar */}
          <SlideNavigationBar />
        </main>

        {/* ============================================================== */}
        {/* COLUMN 3: RIGHT - AI Teaching Assistant Panel                  */}
        {/* ============================================================== */}
        {isAIPanelOpen && (
          <div className="hidden 2xl:flex w-96 shrink-0 flex-col h-full bg-white z-10 transition-all duration-200 shadow-xs">
            <AIChatDrawer lessonId={lesson.id} />
          </div>
        )}

        {/* Mobile / Tablet Right Drawer Sheet */}
        {isAIPanelOpen && (
          <div className="2xl:hidden fixed inset-0 z-50 flex justify-end">
            <div
              className="fixed inset-0 bg-black/50 backdrop-blur-xs"
              onClick={() => toggleAIPanel(false)}
            />
            <div className="relative z-10 w-full sm:w-[420px] h-full bg-white shadow-2xl">
              <AIChatDrawer lessonId={lesson.id} onCloseMobile={() => toggleAIPanel(false)} />
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

