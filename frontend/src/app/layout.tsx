import type { Metadata } from "next";
import { Geist, Geist_Mono } from "next/font/google";
import "./globals.css";
import { Navbar } from "@/components/layout/Navbar";
import { SessionExpiredHandler } from "@/components/layout/SessionExpiredHandler";
import { AuthGate } from "@/components/layout/AuthGate";

// "vietnamese" is a real Google Fonts subset for Geist (confirmed against
// next/font's own font-data.json, not assumed) -- without it, Vietnamese
// diacritics are not guaranteed to render from this font's hinted glyph
// set. "latin-ext" is included too, for the handful of Latin-Extended
// combining marks Vietnamese also uses.
const geistSans = Geist({
  variable: "--font-geist-sans",
  subsets: ["latin", "latin-ext", "vietnamese"],
});

const geistMono = Geist_Mono({
  variable: "--font-geist-mono",
  subsets: ["latin", "latin-ext", "vietnamese"],
});

// Brand metadata. `metadataBase` is intentionally NOT set and no absolute
// URL / og:image is declared: the production domain has not been confirmed
// by the project owner, and none is invented here.
export const metadata: Metadata = {
  title: {
    default: "TLearn – Intelligent Learning Platform",
    template: "%s | TLearn",
  },
  description:
    "TLearn is an AI-powered personalized learning platform that combines modern technology with a human-centered approach to support smarter and more effective learning.",
  applicationName: "TLearn",
  icons: {
    icon: [{ url: "/brand/thlearn-favicon.svg", type: "image/svg+xml" }],
  },
  openGraph: {
    type: "website",
    siteName: "TLearn",
    title: "TLearn – Technology & Human Learning",
    description:
      "AI-powered personalized learning platform. Technology empowers. Humans grow.",
  },
  twitter: {
    card: "summary",
    title: "TLearn – Technology & Human Learning",
    description:
      "AI-powered personalized learning platform. Technology empowers. Humans grow.",
  },
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html
      lang="vi"
      className={`${geistSans.variable} ${geistMono.variable} h-full antialiased`}
    >
      <body className="min-h-full flex flex-col bg-slate-50 text-slate-900 font-sans">
        <SessionExpiredHandler />
        <Navbar />
        <div className="flex-1 flex flex-col"><AuthGate>{children}</AuthGate></div>
      </body>
    </html>
  );
}
