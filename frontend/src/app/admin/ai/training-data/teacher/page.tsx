"use client";

import { useCallback, useState } from "react";
import { Plus } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { DataTable, type Column } from "@/components/dashboard/DataTable";
import { AdminTrainingFrame } from "@/components/training-data/AdminTrainingFrame";
import { Gate, Notice, SELECT_CLASS, StatusBadge, TASK_LABEL, errMsg, fmtDate, useLoad } from "@/components/training-data/common";
import { SampleInbox } from "@/features/training-data/SampleInbox";
import { trainingDataAdmin } from "@/services/training-data.service";
import type { TaskRow, TeacherTaskKind, TrainingTask } from "@/types/training-data";

const KINDS: { value: TeacherTaskKind; label: string }[] = [
  { value: "word", label: "Từ đơn" },
  { value: "sentence", label: "Câu" },
  { value: "dialogue", label: "Hội thoại" },
  { value: "passage", label: "Đoạn nói ngắn" },
  { value: "pronunciation", label: "Bài phát âm" },
  { value: "other", label: "Khác" },
];
const KINDS_NEEDING_TEXT: TeacherTaskKind[] = ["word", "sentence", "dialogue", "passage", "pronunciation"];

function CreateTaskDialog({ open, onClose, onCreated }: { open: boolean; onClose: () => void; onCreated: () => void }) {
  const [f, setF] = useState({
    title: "",
    instructions: "",
    kind: "sentence" as TeacherTaskKind,
    language: "en",
    task: "speaking_scoring" as TrainingTask,
    required: 3,
    referenceText: "",
    difficulty: "",
    requirements: "",
    deadline: "",
  });
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const needsText = KINDS_NEEDING_TEXT.includes(f.kind);
  const valid = f.title.trim() && f.instructions.trim() && (!needsText || f.referenceText.trim()) && f.required >= 1 && f.required <= 500;

  const submit = async () => {
    setBusy(true);
    setErr(null);
    try {
      await trainingDataAdmin.createTask({
        title: f.title.trim(),
        instructions: f.instructions.trim(),
        taskKind: f.kind,
        language: f.language.trim(),
        trainingTaskType: f.task,
        requiredRecordings: f.required,
        referenceText: f.referenceText.trim() || undefined,
        difficulty: f.difficulty.trim() || undefined,
        evaluationRequirements: f.requirements.trim() || undefined,
        deadline: f.deadline ? new Date(f.deadline).toISOString() : undefined,
      });
      onCreated();
      onClose();
    } catch (e) {
      setErr(errMsg(e));
    } finally {
      setBusy(false);
    }
  };

  const set = <K extends keyof typeof f>(k: K, v: (typeof f)[K]) => setF((p) => ({ ...p, [k]: v }));
  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-h-[90vh] max-w-xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Tạo nhiệm vụ ghi âm</DialogTitle>
          <DialogDescription>Nhiệm vụ ở trạng thái nháp cho tới khi bạn giao cho giáo viên và xuất bản.</DialogDescription>
        </DialogHeader>
        <div className="space-y-3">
          <Input aria-label="Tiêu đề" placeholder="Tiêu đề" value={f.title} onChange={(e) => set("title", e.target.value)} maxLength={255} />
          <Textarea aria-label="Hướng dẫn" placeholder="Hướng dẫn cho giáo viên" value={f.instructions} onChange={(e) => set("instructions", e.target.value)} maxLength={8000} />
          <div className="grid grid-cols-2 gap-3">
            <label className="text-xs font-medium text-slate-600">
              Loại nhiệm vụ
              <select className={SELECT_CLASS} value={f.kind} onChange={(e) => set("kind", e.target.value as TeacherTaskKind)}>
                {KINDS.map((k) => (
                  <option key={k.value} value={k.value}>
                    {k.label}
                  </option>
                ))}
              </select>
            </label>
            <label className="text-xs font-medium text-slate-600">
              Dùng cho task huấn luyện
              <select className={SELECT_CLASS} value={f.task} onChange={(e) => set("task", e.target.value as TrainingTask)}>
                {Object.entries(TASK_LABEL).map(([v, l]) => (
                  <option key={v} value={v}>
                    {l}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <Textarea
            aria-label="Văn bản yêu cầu"
            placeholder={needsText ? "Văn bản / hội thoại giáo viên phải đọc (bắt buộc)" : "Văn bản yêu cầu (tùy chọn)"}
            value={f.referenceText}
            onChange={(e) => set("referenceText", e.target.value)}
            maxLength={8000}
          />
          <div className="grid grid-cols-2 gap-3">
            <label className="text-xs font-medium text-slate-600">
              Ngôn ngữ
              <Input value={f.language} onChange={(e) => set("language", e.target.value)} maxLength={16} />
            </label>
            <label className="text-xs font-medium text-slate-600">
              Độ khó (tùy chọn)
              <Input value={f.difficulty} onChange={(e) => set("difficulty", e.target.value)} maxLength={32} />
            </label>
            <label className="text-xs font-medium text-slate-600">
              Số bản ghi yêu cầu (1–500)
              <Input type="number" min={1} max={500} value={f.required} onChange={(e) => set("required", Number(e.target.value))} />
            </label>
            <label className="text-xs font-medium text-slate-600">
              Hạn nộp (tùy chọn)
              <Input type="datetime-local" value={f.deadline} onChange={(e) => set("deadline", e.target.value)} />
            </label>
          </div>
          <Textarea aria-label="Tiêu chí đánh giá" placeholder="Tiêu chí / yêu cầu đánh giá (tùy chọn)" value={f.requirements} onChange={(e) => set("requirements", e.target.value)} maxLength={4000} />
          {err && <Notice kind="error">{err}</Notice>}
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Hủy
          </Button>
          <Button disabled={!valid || busy} onClick={submit}>
            {busy ? "Đang tạo..." : "Tạo nhiệm vụ"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function TaskDetail({ id, onChanged }: { id: string; onChanged: () => void }) {
  const load = useCallback(() => trainingDataAdmin.getTask(id), [id]);
  const state = useLoad(load);
  const teachers = useLoad(trainingDataAdmin.listTeachers);
  const [picked, setPicked] = useState<string[]>([]);
  const [group, setGroup] = useState("");
  const [msg, setMsg] = useState<{ kind: "error" | "success"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  const run = async (fn: () => Promise<unknown>, ok: string) => {
    setBusy(true);
    setMsg(null);
    try {
      await fn();
      setMsg({ kind: "success", text: ok });
      state.reload();
      onChanged();
    } catch (e) {
      setMsg({ kind: "error", text: errMsg(e) });
    } finally {
      setBusy(false);
    }
  };

  return (
    <Gate state={state}>
      {(t) => (
        <div className="space-y-4 text-sm">
          <div className="flex flex-wrap items-center gap-2">
            <StatusBadge status={t.status} />
            <span className="text-xs text-slate-500">
              {TASK_LABEL[t.training_task]} · {t.language} · cần {t.required_recordings} bản ghi · hạn {fmtDate(t.deadline)}
            </span>
          </div>
          <p className="whitespace-pre-wrap text-xs text-slate-700">{t.instructions}</p>
          {t.reference_text && <p className="rounded-lg bg-slate-50 p-3 text-xs text-slate-700">{t.reference_text}</p>}
          <div className="rounded-lg border border-slate-200 p-3">
            <h4 className="mb-2 text-xs font-bold text-slate-800">Tiến độ theo giáo viên</h4>
            {t.progress.teachers.length === 0 ? (
              <p className="text-xs text-slate-400">Chưa giao cho ai.</p>
            ) : (
              <ul className="space-y-1 text-xs text-slate-700">
                {t.progress.teachers.map((p) => (
                  <li key={p.teacher_id}>
                    {p.teacher_id.slice(0, 8)}… {p.group ? `(${p.group})` : ""}: {p.recorded}/{p.required} bản ghi · chờ giáo viên {p.pending_teacher_review} · chờ Admin {p.pending_admin} · đã duyệt {p.approved}
                    {p.complete ? " ✔" : ""} {p.assignment === "withdrawn" ? "(đã rút)" : ""}
                  </li>
                ))}
              </ul>
            )}
          </div>
          {t.status !== "closed" && t.status !== "cancelled" && (
            <div className="space-y-2 rounded-lg border border-slate-200 p-3">
              <h4 className="text-xs font-bold text-slate-800">Giao cho giáo viên</h4>
              <Gate state={teachers}>
                {(list) => (
                  <div className="max-h-40 space-y-1 overflow-y-auto">
                    {list.length === 0 && <p className="text-xs text-slate-400">Chưa có giáo viên đang hoạt động.</p>}
                    {list.map((u) => (
                      <label key={u.id} className="flex items-center gap-2 text-xs text-slate-700">
                        <input
                          type="checkbox"
                          checked={picked.includes(u.id)}
                          onChange={(e) => setPicked((p) => (e.target.checked ? [...p, u.id] : p.filter((x) => x !== u.id)))}
                        />
                        {u.full_name} <span className="text-slate-400">{u.email}</span>
                      </label>
                    ))}
                  </div>
                )}
              </Gate>
              <Input aria-label="Nhãn nhóm" placeholder="Nhãn nhóm (tùy chọn)" value={group} onChange={(e) => setGroup(e.target.value)} maxLength={100} />
              <Button size="sm" disabled={busy || picked.length === 0} onClick={() => run(() => trainingDataAdmin.assign(id, picked, group.trim() || undefined), "Đã giao nhiệm vụ.")}>
                Giao ({picked.length})
              </Button>
            </div>
          )}
          <div className="flex flex-wrap gap-2">
            {t.status === "draft" && (
              <Button size="sm" disabled={busy} onClick={() => run(() => trainingDataAdmin.taskAction(id, "publish"), "Đã xuất bản.")}>
                Xuất bản
              </Button>
            )}
            {t.status === "published" && (
              <Button size="sm" variant="outline" disabled={busy} onClick={() => run(() => trainingDataAdmin.taskAction(id, "close"), "Đã đóng nhiệm vụ.")}>
                Đóng nhận bản ghi
              </Button>
            )}
            {(t.status === "draft" || t.status === "published") && (
              <Button size="sm" variant="destructive" disabled={busy} onClick={() => run(() => trainingDataAdmin.taskAction(id, "cancel"), "Đã hủy nhiệm vụ.")}>
                Hủy
              </Button>
            )}
          </div>
          {msg && <Notice kind={msg.kind}>{msg.text}</Notice>}
        </div>
      )}
    </Gate>
  );
}

function TasksPanel() {
  const [page, setPage] = useState(1);
  const [creating, setCreating] = useState(false);
  const [open, setOpen] = useState<string | null>(null);
  const load = useCallback(() => trainingDataAdmin.listTasks({ page }), [page]);
  const state = useLoad(load);
  const columns: Column<TaskRow>[] = [
    { key: "title", header: "Nhiệm vụ", render: (r) => <span className="text-xs font-medium text-slate-800">{r.title}</span> },
    { key: "task", header: "Task", render: (r) => <span className="text-xs">{TASK_LABEL[r.training_task]}</span>, hideBelow: "md" },
    { key: "req", header: "Số bản ghi", render: (r) => <span className="text-xs">{r.required_recordings}</span>, hideBelow: "sm" },
    { key: "deadline", header: "Hạn", render: (r) => <span className="text-xs">{fmtDate(r.deadline)}</span>, hideBelow: "lg" },
    { key: "status", header: "Trạng thái", render: (r) => <StatusBadge status={r.status} /> },
    { key: "open", header: "", align: "right", render: (r) => <Button size="sm" variant="outline" onClick={() => setOpen(r.id)}>Quản lý</Button> },
  ];
  return (
    <div className="space-y-4">
      <div className="flex justify-end">
        <Button size="sm" onClick={() => setCreating(true)}>
          <Plus className="h-4 w-4" />
          Tạo nhiệm vụ
        </Button>
      </div>
      <Gate state={state}>
        {(data) => (
          <>
            <div className="rounded-xl border border-slate-200 bg-white">
              <DataTable columns={columns} rows={data.items} rowKey={(r) => r.id} emptyTitle="Chưa có nhiệm vụ" emptyDescription="Tạo nhiệm vụ đầu tiên và giao cho giáo viên." />
            </div>
            <div className="flex items-center justify-between text-xs text-slate-500">
              <span>{data.total} nhiệm vụ</span>
              <div className="flex gap-2">
                <Button size="sm" variant="outline" disabled={page <= 1} onClick={() => setPage((p) => p - 1)}>Trước</Button>
                <Button size="sm" variant="outline" disabled={page * data.page_size >= data.total} onClick={() => setPage((p) => p + 1)}>Sau</Button>
              </div>
            </div>
          </>
        )}
      </Gate>
      <CreateTaskDialog open={creating} onClose={() => setCreating(false)} onCreated={state.reload} />
      <Dialog open={open !== null} onOpenChange={(o) => !o && setOpen(null)}>
        <DialogContent className="max-h-[90vh] max-w-2xl overflow-y-auto">
          <DialogHeader>
            <DialogTitle>Quản lý nhiệm vụ</DialogTitle>
            <DialogDescription>Giao việc, theo dõi tiến độ, xuất bản hoặc đóng nhiệm vụ.</DialogDescription>
          </DialogHeader>
          {open && <TaskDetail id={open} onChanged={state.reload} />}
        </DialogContent>
      </Dialog>
    </div>
  );
}

export default function TeacherTrainingDataPage() {
  return (
    <AdminTrainingFrame
      title="Dữ liệu huấn luyện — Giáo viên"
      subtitle="Admin giao nhiệm vụ ghi âm; bản ghi của giáo viên là dữ liệu tham chiếu riêng, không trộn với dữ liệu học viên."
    >
      <Tabs defaultValue="tasks">
        <TabsList>
          <TabsTrigger value="tasks">Nhiệm vụ</TabsTrigger>
          <TabsTrigger value="inbox">Bản ghi chờ duyệt</TabsTrigger>
        </TabsList>
        <TabsContent value="tasks">
          <TasksPanel />
        </TabsContent>
        <TabsContent value="inbox">
          <SampleInbox source="teacher" />
        </TabsContent>
      </Tabs>
    </AdminTrainingFrame>
  );
}
