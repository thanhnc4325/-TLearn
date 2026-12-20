import { ChatMessage, ChatSession, SourceChunk } from "@/types/chat";

export const mockInitialSourcesLesson6: SourceChunk[] = [
  {
    id: "source-chunk-slide-7",
    pageNumber: 7,
    slideTitle: "Slide 7: Natural Standup Dialogue: Realistic Case Study",
    chunkText:
      "Alex (Frontend Dev): 'Morning team! Yesterday I wrapped up the responsive layout for the Lesson Viewer and resolved the layout bug on mobile screens. Today, I am wiring up the AI Chat Assistant panel and testing citation badge jumps. No hard blockers, but I need 10 minutes with Minh after standup to sync on the SSE stream payload schema.'",
    similarityScore: 0.94,
  },
  {
    id: "source-chunk-slide-2",
    pageNumber: 2,
    slideTitle: "Slide 2: The 3 Golden Questions of Daily Standup",
    chunkText:
      "Tense consistency across standup questions: Use Past Simple for completed actions ('Yesterday I finalized...'), Present Continuous for active tasks ('Today I am integrating...'), and Present Simple for blockers.",
    similarityScore: 0.88,
  },
];

export const mockInitialMessages: ChatMessage[] = [
  {
    id: "msg-1",
    sessionId: "session-agile-01",
    role: "user",
    content: "Làm sao để báo cáo tiến độ công việc trong buổi Daily Standup tự nhiên bằng tiếng Anh?",
    createdAt: "2026-02-21T09:30:00Z",
  },
  {
    id: "msg-2",
    sessionId: "session-agile-01",
    role: "assistant",
    content: `Chào bạn! Để báo cáo tiến độ tự nhiên trong buổi Daily Standup tiếng Anh, bạn nên tuân thủ cấu trúc **3 câu hỏi vàng** [trang 2] kết hợp với các mẫu câu thực tế sau:

### 1. Việc đã hoàn thành hôm qua
* Sử dụng **Quá khứ Đơn (Past Simple)** hoặc các phrasal verbs tự nhiên như **"wrapped up"** [trang 7] thay vì chỉ dùng từ *finished*.
* *Ví dụ:* "Yesterday, I **wrapped up** the responsive layout for the Lesson Viewer."

### 2. Việc đang tập trung làm hôm nay
* Dùng thì **Hiện tại Tiếp diễn (Present Continuous)** để nhấn mạnh bạn đang tích cực xử lý [trang 7].
* *Ví dụ:* "Today, I **am wiring up** the AI Chat Assistant panel and testing citation jumps."

### 3. Vấn đề phát sinh (Blockers/Impediments)
* Nếu không bị kẹt: "No hard blockers on my end."
* Nếu cần họp riêng: Dùng cụm từ chuyên nghiệp **"sync on something"** [trang 7] để hẹn đồng nghiệp ngoài giờ họp chính.
* *Ví dụ:* "I need 10 minutes with Minh after standup to **sync on** the SSE stream payload schema."

---
> **Tóm tắt:** Luôn giữ bản báo cáo dưới 90 giây, tập trung vào giá trị đã bàn giao và nêu rõ blocker sớm nhất có thể.`,
    citedPages: [2, 7],
    sources: mockInitialSourcesLesson6,
    suggestedQuestions: [
      "Sự khác biệt giữa 'blocker' và 'impediment' là gì?",
      "Khi nào dùng Thì Hiện Tại Hoàn Thành trong Daily Standup?",
      "Giải thích cấu trúc câu ở slide 7",
    ],
    rating: "like",
    createdAt: "2026-02-21T09:30:04Z",
  },
];

export const mockChatSessions: ChatSession[] = [
  {
    id: "session-agile-01",
    lessonId: "lesson-agile-06",
    userId: "usr-student-01",
    title: "Cách báo cáo Daily Standup tự nhiên",
    createdAt: "2026-02-21T09:29:00Z",
    updatedAt: "2026-02-21T09:30:04Z",
    messages: mockInitialMessages,
  },
  {
    id: "session-agile-02",
    lessonId: "lesson-agile-06",
    userId: "usr-student-01",
    title: "Thảo luận về Slide 3 (Blocker vs Impediment)",
    createdAt: "2026-02-20T15:10:00Z",
    updatedAt: "2026-02-20T15:12:30Z",
    messages: [
      {
        id: "msg-prev-1",
        sessionId: "session-agile-02",
        role: "user",
        content: "Trong slide 3 có nói về Impediment, nó khác gì so với Blocker?",
        createdAt: "2026-02-20T15:10:00Z",
      },
      {
        id: "msg-prev-2",
        sessionId: "session-agile-02",
        role: "assistant",
        content: `Trong ngữ cảnh Agile Scrum [trang 3]:

* **Blocker (Vật cản dừng hoàn toàn):** Sự cố khiến bạn không thể tiếp tục công việc (ví dụ database server sập, thiếu quyền truy cập API).
* **Impediment (Trở ngại làm chậm tiến độ):** Yếu tố làm giảm tốc độ (velocity) nhưng bạn vẫn tiếp tục làm được (ví dụ mạng chập chờn, máy tính chạy chậm).

Cả hai đều cần được nêu ra trong Standup để Scrum Master hỗ trợ tháo gỡ!`,
        citedPages: [3],
        sources: [
          {
            id: "src-3",
            pageNumber: 3,
            slideTitle: "Slide 3: Vocab Focus: Blocker vs. Impediment",
            chunkText: "A blocker completely halts your progress (stop work). An impediment slows you down or reduces velocity without completely stopping you.",
          },
        ],
        suggestedQuestions: [
          "Lấy thêm ví dụ về dependency trong dự án phần mềm?",
          "Cách diễn đạt xin lỗi khi làm trễ sprint?",
        ],
        createdAt: "2026-02-20T15:10:05Z",
      },
    ],
  },
];

export const mockDefaultAIResponses: Record<string, { content: string; citedPages: number[]; sources: SourceChunk[]; suggestions: string[] }> = {
  "default": {
    content: `Dựa trên nội dung bài giảng hiện tại [trang 7], điểm mấu chốt bạn cần lưu ý là:

1. **Từ vựng thực tế:** Ưu tiên dùng các phrasal verbs chuyên ngành như *wrap up*, *ship*, *sync on* [trang 7].
2. **Ngữ pháp:** Giữ tính nhất quán về thì giữa hôm qua (Past Simple) và hôm nay (Present Continuous) [trang 2].
3. **Thái độ hợp tác:** Luôn chủ động hẹn trao đổi riêng (breakout room hoặc 1-on-1) thay vì chiếm dụng thời gian chung của cả nhóm.

Nếu bạn muốn luyện tập thêm, hãy tham khảo các mẫu câu hội thoại mẫu ở [trang 7] nhé!`,
    citedPages: [2, 7],
    sources: mockInitialSourcesLesson6,
    suggestions: [
      "Giải thích cấu trúc câu ở slide 7",
      "Sự khác biệt giữa 'blocker' và 'impediment' là gì?",
      "Xem lại ghi chú của giảng viên",
    ],
  },
  "slide-7": {
    content: `Ở **Slide 7 [trang 7]**, bài giảng cung cấp một kịch bản hội thoại thực tế rất tiêu biểu trong một Tech Team:

* **Alex** bắt đầu bằng lời chào thân thiện: *"Morning team!"*
* Báo cáo hôm qua: *"Yesterday I wrapped up the responsive layout for the Lesson Viewer and resolved the layout bug on mobile screens."* (Dùng động từ *wrapped up* thể hiện sự chỉn chu, hoàn tất).
* Báo cáo hôm nay: *"Today, I am wiring up the AI Chat Assistant panel and testing citation badge jumps."* [trang 7] (Dùng thì Hiện tại Tiếp diễn *am wiring up*).
* Đề xuất hỗ trợ: *"No hard blockers, but I need 10 minutes with Minh after standup to sync on the SSE stream payload schema."*

Bạn có thể click vào nhãn **[trang 7]** để di chuyển trực tiếp đến slide này trong Lesson Viewer!`,
    citedPages: [7],
    sources: [mockInitialSourcesLesson6[0]],
    suggestions: [
      "Cách phát âm từ 'Architecture' và 'Cache'?",
      "Làm sao để báo cáo deadline bị trễ một cách chuyên nghiệp?",
    ],
  },
  "blocker": {
    content: `Theo nội dung giải thích chi tiết tại **Slide 3 [trang 3]**:

* **Blocker:** Là rào cản ngăn chặn hoàn toàn công việc, khiến bạn phải dừng task lại.
  * *Ví dụ:* "The 3rd party payment gateway is down, which is a hard blocker."
* **Impediment:** Là trở ngại gây ma sát, làm giảm vận tốc (velocity) nhưng không làm bạn dừng hẳn.
  * *Ví dụ:* "Slow CI/CD test runners are an impediment to our daily deployment cycle."

Học viên nên nắm vững để báo cáo chính xác mức độ khẩn cấp trong buổi họp sáng!`,
    citedPages: [3],
    sources: [
      {
        id: "src-3-b",
        pageNumber: 3,
        slideTitle: "Slide 3: Vocab Focus: Blocker vs. Impediment",
        chunkText: "A blocker completely halts your progress. An impediment slows you down without completely stopping you.",
      },
    ],
    suggestions: [
      "Nêu ví dụ về Dependency?",
      "Cách chuyển tiếp mượt mà giữa các ý khi nói?",
    ],
  },
};

