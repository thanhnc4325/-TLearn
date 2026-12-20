import React from "react";
import Link from "next/link";
import { Heart } from "lucide-react";
import { BrandGlyph, BrandWordmark } from "@/components/brand/Brand";

export function Footer() {
  return (
    <footer className="border-t border-slate-200 bg-slate-50 py-12 text-slate-600">
      <div className="mx-auto max-w-7xl px-4 sm:px-6 lg:px-8">
        <div className="grid grid-cols-1 gap-8 md:grid-cols-4">
          <div className="space-y-3">
            <div className="flex items-center gap-2">
              <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-indigo-600 text-white">
                <BrandGlyph className="h-5 w-5" />
              </div>
              <span className="text-lg font-bold text-slate-900">
                <BrandWordmark />
              </span>
            </div>
            <p className="text-xs text-slate-500 leading-relaxed">
              Nền tảng học tiếng Anh trực tuyến tích hợp Trợ giảng AI theo ngữ cảnh bài giảng,
              phân tích tiến độ học tập thông minh và chấm điểm tự động.
            </p>
          </div>

          <div>
            <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-900">Tính năng chính</h4>
            <ul className="mt-3 space-y-2 text-xs">
              <li><Link href="/courses" className="hover:text-indigo-600">Trình xem bài giảng 3 cột</Link></li>
              <li><Link href="/courses" className="hover:text-indigo-600">Trợ giảng AI trích dẫn slide</Link></li>
              <li><Link href="/assignments" className="hover:text-indigo-600">Chấm bài viết & bài nói AI</Link></li>
              <li><Link href="/analytics" className="hover:text-indigo-600">Báo cáo phân tích điểm yếu</Link></li>
            </ul>
          </div>

          <div>
            <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-900">Khóa học</h4>
            <ul className="mt-3 space-y-2 text-xs">
              <li><Link href="/courses" className="hover:text-indigo-600">Xem tất cả khóa học</Link></li>
            </ul>
          </div>

          <div>
            <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-900">Kiến trúc kỹ thuật</h4>
            <p className="mt-3 text-xs text-slate-500 leading-relaxed">
              Frontend Next.js đã tích hợp với FastAPI backend qua REST APIs.
            </p>
            <div className="mt-4 flex items-center gap-1 text-xs text-slate-400">
              <span>Được xây dựng cho TLearn</span>
            </div>
          </div>
        </div>

        <div className="mt-8 border-t border-slate-200 pt-6 flex flex-col sm:flex-row items-center justify-between text-xs text-slate-400">
          <p>© 2026 TLearn. All rights reserved.</p>
          <p className="flex items-center gap-1 mt-2 sm:mt-0">
            Dựa trên mô hình trải nghiệm bài giảng VLearn
          </p>
        </div>
      </div>
    </footer>
  );
}

