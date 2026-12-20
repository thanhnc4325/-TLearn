"use client";

// Text rendering of a slide page that has no rendered image (PPTX / Markdown decks). The content is the
// page's extracted text from the server, rendered as Markdown WITHOUT raw HTML (react-markdown's default),
// so uploaded content cannot inject markup or scripts.
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

export function SlideText({ title, text }: { title: string; text: string }) {
  const body = (text || "").trim();
  // Markdown pages usually repeat their heading as the first line; do not print it twice.
  const firstLine = body.split("\n", 1)[0].replace(/^#+\s*/, "").trim();
  const content = firstLine && firstLine === (title || "").trim() ? body.split("\n").slice(1).join("\n").trim() : body;
  return (
    <div className="absolute inset-0 overflow-auto bg-white p-6 sm:p-10" data-testid="slide-text">
      {title && <h2 className="mb-4 text-xl font-bold text-slate-900 sm:text-2xl">{title}</h2>}
      {content ? (
        <div className="prose prose-slate max-w-none text-sm sm:text-base [&_li]:my-1 [&_p]:my-2">
          <ReactMarkdown remarkPlugins={[remarkGfm]}>{content}</ReactMarkdown>
        </div>
      ) : (
        <p className="text-sm text-slate-400">Trang này không có nội dung văn bản.</p>
      )}
    </div>
  );
}
