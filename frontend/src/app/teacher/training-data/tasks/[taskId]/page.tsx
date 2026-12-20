"use client";

import { use, useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { Mic, Square, Upload } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Gate, Notice, StatusBadge, TeacherTrainingShell, errMsg, fmtDate, useLoad } from "@/components/training-data/common";
import { trainingDataTeacher } from "@/services/training-data.service";

/** Records with the browser microphone (MediaRecorder) or takes a file; shows a preview before anything is sent. */
function Recorder({ onSend, disabled }: { onSend: (blob: Blob, name: string) => Promise<void>; disabled: boolean }) {
  const [recording, setRecording] = useState(false);
  const [blob, setBlob] = useState<{ data: Blob; name: string; url: string } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const recorder = useRef<MediaRecorder | null>(null);
  const chunks = useRef<Blob[]>([]);
  const urlRef = useRef<string | null>(null);

  useEffect(
    () => () => {
      if (urlRef.current) URL.revokeObjectURL(urlRef.current);
      recorder.current?.stream.getTracks().forEach((t) => t.stop());
    },
    []
  );

  const keep = (data: Blob, name: string) => {
    if (urlRef.current) URL.revokeObjectURL(urlRef.current);
    const url = URL.createObjectURL(data);
    urlRef.current = url;
    setBlob({ data, name, url });
  };

  const start = async () => {
    setError(null);
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const mr = new MediaRecorder(stream);
      chunks.current = [];
      mr.ondataavailable = (e) => e.data.size > 0 && chunks.current.push(e.data);
      mr.onstop = () => {
        stream.getTracks().forEach((t) => t.stop());
        const type = mr.mimeType || "audio/webm";
        keep(new Blob(chunks.current, { type }), `recording.${type.includes("ogg") ? "ogg" : "webm"}`);
      };
      recorder.current = mr;
      mr.start();
      setRecording(true);
    } catch {
      setError("Không truy cập được microphone. Hãy cấp quyền cho trình duyệt hoặc chọn một file âm thanh.");
    }
  };
  const stop = () => {
    recorder.current?.stop();
    setRecording(false);
  };

  const send = async () => {
    if (!blob) return;
    setSending(true);
    setError(null);
    try {
      await onSend(blob.data, blob.name);
      setBlob(null);
    } catch (e) {
      setError(errMsg(e));
    } finally {
      setSending(false);
    }
  };

  return (
    <div className="space-y-3 rounded-xl border border-slate-200 bg-white p-4">
      <div className="flex flex-wrap items-center gap-2">
        {!recording ? (
          <Button size="sm" disabled={disabled || sending} onClick={start}>
            <Mic className="h-4 w-4" />
            Bắt đầu ghi âm
          </Button>
        ) : (
          <Button size="sm" variant="destructive" onClick={stop}>
            <Square className="h-4 w-4" />
            Dừng
          </Button>
        )}
        <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm font-semibold text-slate-700 hover:bg-slate-50">
          <Upload className="h-4 w-4" />
          Chọn file
          <input
            type="file"
            accept=".wav,.webm,.ogg,.mp3,.flac,audio/*"
            className="sr-only"
            disabled={disabled || sending || recording}
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) keep(f, f.name);
              e.target.value = "";
            }}
          />
        </label>
        {recording && <span className="text-xs font-medium text-red-600" role="status">● Đang ghi âm…</span>}
      </div>
      {blob && (
        <div className="space-y-2">
          <audio controls src={blob.url} className="w-full" />
          <div className="flex gap-2">
            <Button size="sm" disabled={sending || disabled} onClick={send}>
              {sending ? "Đang gửi..." : "Gửi bản ghi"}
            </Button>
            <Button size="sm" variant="outline" disabled={sending} onClick={() => setBlob(null)}>
              Bỏ bản này
            </Button>
          </div>
        </div>
      )}
      {error && <Notice kind="error">{error}</Notice>}
    </div>
  );
}

export default function MyTaskPage({ params }: { params: Promise<{ taskId: string }> }) {
  const { taskId } = use(params);
  const load = useCallback(() => trainingDataTeacher.myTask(taskId), [taskId]);
  const state = useLoad(load);
  const [ok, setOk] = useState<string | null>(null);
  // snapshot at mount: only used to explain a closed form; the backend enforces the real deadline
  const [now] = useState(() => Date.now());

  return (
    <TeacherTrainingShell title="Nhiệm vụ ghi âm" back={{ href: "/teacher/training-data/tasks", label: "Danh sách nhiệm vụ" }}>
      <Gate state={state}>
        {(t) => {
          const left = t.required_recordings - t.recordings.length;
          const expired = t.deadline !== null && new Date(t.deadline).getTime() < now;
          const open = t.status === "published" && !expired && left > 0;
          return (
            <>
              <section className="space-y-3 rounded-xl border border-slate-200 bg-white p-5">
                <div className="flex flex-wrap items-center gap-2">
                  <h2 className="text-base font-bold text-slate-900">{t.title}</h2>
                  <StatusBadge status={t.status} />
                </div>
                <p className="whitespace-pre-wrap text-sm text-slate-700">{t.instructions}</p>
                {t.reference_text && (
                  <div className="rounded-lg bg-indigo-50/50 p-4">
                    <p className="mb-1 text-xs font-semibold text-indigo-800">Nội dung cần đọc</p>
                    <p className="whitespace-pre-wrap text-base text-slate-900">{t.reference_text}</p>
                  </div>
                )}
                {t.evaluation_requirements && <p className="text-xs text-slate-600"><b>Tiêu chí:</b> {t.evaluation_requirements}</p>}
                <p className="text-xs text-slate-500">
                  Hạn nộp: {fmtDate(t.deadline)} · Đã gửi {t.recordings.length}/{t.required_recordings} bản ghi
                </p>
              </section>
              {!open ? (
                <Notice kind="info">
                  {left <= 0 ? "Bạn đã gửi đủ số bản ghi yêu cầu." : expired ? "Đã quá hạn nộp." : `Nhiệm vụ đang ở trạng thái “${t.status}”, chưa nhận bản ghi.`}
                </Notice>
              ) : (
                <Recorder
                  disabled={false}
                  onSend={async (blob, name) => {
                    const r = await trainingDataTeacher.submitRecording(taskId, blob, name);
                    setOk(`Đã gửi bản ghi #${r.recording_no}.`);
                    state.reload();
                  }}
                />
              )}
              {ok && <Notice kind="success">{ok}</Notice>}
              <section className="space-y-2 rounded-xl border border-slate-200 bg-white p-5">
                <h3 className="text-sm font-bold text-slate-900">Bản ghi của tôi</h3>
                {t.recordings.length === 0 ? (
                  <p className="text-xs text-slate-400">Chưa có bản ghi nào.</p>
                ) : (
                  <ul className="divide-y divide-slate-100">
                    {t.recordings.map((r) => (
                      <li key={r.sample_id} className="flex flex-wrap items-center justify-between gap-2 py-2 text-xs text-slate-700">
                        <span>#{r.recording_no} · {fmtDate(r.created_at)}</span>
                        <span className="flex items-center gap-3">
                          <StatusBadge status={r.status} />
                          <Link href={`/teacher/training-data/review/${r.sample_id}`} className="font-medium text-indigo-700 hover:underline">Review</Link>
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
                <p className="text-xs text-slate-400">Sau khi gửi, bạn nghe lại, sửa transcript và chấm điểm độc lập ở trang Review rồi nộp cho Admin.</p>
              </section>
            </>
          );
        }}
      </Gate>
    </TeacherTrainingShell>
  );
}
