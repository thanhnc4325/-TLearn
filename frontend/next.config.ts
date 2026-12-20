import type { NextConfig } from "next";

// Production Round 2: baseline security headers. A strict Content-Security-Policy
// is intentionally NOT set here (Next.js inline scripts need a nonce-based policy,
// planned with the Round 3 deployment/HTTPS work).
const securityHeaders = [
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "X-Frame-Options", value: "DENY" },
  { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
  // The Speaking Partner needs the microphone on this origin only.
  { key: "Permissions-Policy", value: "camera=(), geolocation=(), microphone=(self)" },
];

const nextConfig: NextConfig = {
  poweredByHeader: false,
  async headers() {
    return [{ source: "/:path*", headers: securityHeaders }];
  },
};

export default nextConfig;
