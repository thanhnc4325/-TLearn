import type { ReactNode } from "react";
import { ModelAiNav } from "@/components/admin/ModelAiNav";

/** Model AI section: one shared secondary navigation above every /admin/ai/* page. Access control is unchanged (AuthGate + backend). */
export default function ModelAiLayout({ children }: { children: ReactNode }) {
  return (
    <>
      <ModelAiNav />
      {children}
    </>
  );
}
