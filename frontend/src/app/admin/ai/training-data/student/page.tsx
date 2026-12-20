"use client";

import { AdminTrainingFrame } from "@/components/training-data/AdminTrainingFrame";
import { Notice } from "@/components/training-data/common";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { SpeakingReviewInbox } from "@/features/speaking-review/AdminInbox";
import { SampleInbox } from "@/features/training-data/SampleInbox";

export default function StudentTrainingDataPage() {
  return (
    <AdminTrainingFrame
      title="Dữ liệu huấn luyện — Học viên"
      subtitle="Theo dõi và duyệt mọi bài Speaking sau khi Giáo viên chấm; mẫu huấn luyện AI chỉ gồm bản ghi mà chính học viên đã đồng ý."
    >
      <Tabs defaultValue="speaking">
        <TabsList>
          <TabsTrigger value="speaking">Bài Speaking</TabsTrigger>
          <TabsTrigger value="samples">Mẫu huấn luyện</TabsTrigger>
        </TabsList>
        <TabsContent value="speaking">
          <SpeakingReviewInbox />
        </TabsContent>
        <TabsContent value="samples" className="space-y-4">
      <Notice kind="info">
        Bản ghi cũ tạo trước khi có tính năng đồng ý sẽ không bao giờ xuất hiện ở đây. Khi học viên rút đồng ý, mẫu bị loại khỏi
        mọi dataset tạo sau đó và âm thanh không còn được phát.
      </Notice>
      <SampleInbox source="student" />
        </TabsContent>
      </Tabs>
    </AdminTrainingFrame>
  );
}
