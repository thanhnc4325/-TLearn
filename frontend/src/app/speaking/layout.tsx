import { SpeakingEntryGate } from "@/features/training-data/SpeakingEntryGate";

/** Consent & labeling workflow (2026-12-14): the Student programme dialog on the first entry to Speaking (the backend decides whether it is due). */
export default function SpeakingLayout({ children }: { children: React.ReactNode }) {
  return (
    <>
      {children}
      <SpeakingEntryGate />
    </>
  );
}
