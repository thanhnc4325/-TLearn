import { Lesson, SlidePage, TeacherNote } from "@/types/lesson";

export const mockSlidesLesson6: SlidePage[] = [
  {
    id: "slide-1",
    slideDeckId: "deck-agile-06",
    pageNumber: 1,
    title: "Agile Workflow & Daily Standup Mastery",
    extractedText: "Day 06: Agile Workflow & Daily Standup Mastery. Objectives: Understand Scrum team roles, Master the 3 golden questions of Daily Standups, Learn natural transitions and professional phrasing in English.",
    bulletPoints: [
      "Overview of the Agile Sprint lifecycle",
      "Key communication rituals: Standup, Planning, Review, Retrospective",
      "Essential verbs and idioms used in daily syncs",
    ],
  },
  {
    id: "slide-2",
    slideDeckId: "deck-agile-06",
    pageNumber: 2,
    title: "The 3 Golden Questions of Daily Standup",
    extractedText: "The 3 Questions: 1. What did you accomplish yesterday? 2. What are you working on today? 3. Are there any impediments or blockers in your way?",
    bulletPoints: [
      "1. What did you complete / ship yesterday?",
      "2. What are you focusing on today?",
      "3. Are you facing any blockers or dependencies?",
    ],
    grammarFocus: {
      rule: "Tense Consistency across the 3 questions",
      explanation: "Use Past Simple / Present Perfect for yesterday, Present Continuous for today, and Present Simple for blockers.",
      examples: [
        "Yesterday, I finalized the auth API endpoints.",
        "Today, I am integrating the chat drawer with WebSocket.",
        "I have a blocker with the staging database credentials.",
      ],
    },
  },
  {
    id: "slide-3",
    slideDeckId: "deck-agile-06",
    pageNumber: 3,
    title: "Vocab Focus: Blocker vs. Impediment",
    extractedText: "Blocker vs Impediment: A blocker completely halts your progress (stop work). An impediment slows you down or reduces velocity without completely stopping you.",
    keyVocabulary: [
      {
        word: "Blocker",
        phonetics: "/ˈblɑː.kɚ/",
        definition: "An obstacle that completely prevents you from making progress.",
        example: "The 3rd party payment gateway is down, which is a hard blocker for testing checkout.",
      },
      {
        word: "Impediment",
        phonetics: "/ɪmˈped.ə.mənt/",
        definition: "Anything that slows down the team's velocity or causes friction.",
        example: "Slow CI/CD test runners are an impediment to our daily deployment cycle.",
      },
      {
        word: "Dependency",
        phonetics: "/dɪˈpen.dən.si/",
        definition: "A task that cannot start or finish until another task is delivered.",
        example: "Our UI branch has a dependency on the backend PR #42.",
      },
    ],
  },
  {
    id: "slide-4",
    slideDeckId: "deck-agile-06",
    pageNumber: 4,
    title: "Transition Phrases for Standup Reports",
    extractedText: "How to smoothly transition between your update items: Moving on to today..., On another note..., To wrap up..., Quick shout-out to...",
    bulletPoints: [
      "Starting: 'Morning everyone, quick update from frontend...'",
      "Shifting focus: 'Moving on to what's on my plate today...'",
      "Highlighting issues: 'As for obstacles, I'm currently blocked on...'",
      "Closing: 'That wraps it up for me, passing the mic over to Linh.'",
    ],
  },
  {
    id: "slide-5",
    slideDeckId: "deck-agile-06",
    pageNumber: 5,
    title: "Common Mispronunciations in Tech Meetings",
    extractedText: "Watch your pronunciation: Scrum /skrʌm/ (not sc-rum), Feature /ˈfiː.tʃɚ/ (ch sound, not t sound), Architecture /ˈɑːr.kə.tek.tʃɚ/ (k sound, not ch).",
    bulletPoints: [
      "Architecture /ˈɑːr.kə.tek.tʃɚ/ -> 'ch' sounds like 'k'",
      "Cache /kæʃ/ -> rhymes with 'cash', not 'catch' or 'kay-sh'",
      "Synchronous /ˈsɪŋ.krə.nəs/ -> stress on the first syllable",
    ],
  },
  {
    id: "slide-6",
    slideDeckId: "deck-agile-06",
    pageNumber: 6,
    title: "Annotation Lifecycle: Documenting Code Reviews",
    extractedText: "Annotation lifecycle: Draft -> In Review -> Changes Requested -> Approved -> Merged. Communicating during PR reviews with polite assertiveness.",
    bulletPoints: [
      "Draft: Work in progress, do not merge yet",
      "In Review: Ready for peer feedback",
      "Changes Requested: Clarifications or refactoring needed before approval",
      "Approved & Merged: Ready for release staging",
    ],
  },
  {
    id: "slide-7",
    slideDeckId: "deck-agile-06",
    pageNumber: 7,
    title: "Natural Standup Dialogue: Realistic Case Study",
    extractedText: "Case Study Transcript: Alex: 'Morning team! Yesterday I wrapped up the responsive layout for the Lesson Viewer and resolved the layout bug on mobile screens. Today, I am wiring up the AI Chat Assistant panel and testing citation badge jumps. No hard blockers, but I need 10 minutes with Minh after standup to sync on the SSE stream payload schema. That's all from my side!'",
    dialogueExample: [
      {
        speaker: "Alex (Frontend Dev)",
        text: "Morning team! Yesterday I wrapped up the responsive layout for the Lesson Viewer and resolved the CSS bug on tablets.",
        translation: "Chào cả team! Hôm qua mình đã hoàn thiện layout responsive cho Lesson Viewer và fix xong lỗi CSS trên tablet.",
      },
      {
        speaker: "Alex",
        text: "Today, I am wiring up the AI Chat Assistant panel and testing citation badge jumps [trang 7].",
        translation: "Hôm nay, mình đang nối giao diện panel Trợ giảng AI và test tính năng click nhãn trích dẫn nhảy trang.",
      },
      {
        speaker: "Alex",
        text: "No hard blockers, but I need 10 minutes with Minh after standup to sync on the SSE stream payload schema.",
        translation: "Hiện tại không bị kẹt việc gì lớn, nhưng mình xin 10 phút sau standup với Minh để thống nhất schema SSE stream.",
      },
      {
        speaker: "Scrum Master",
        text: "Sounds great Alex. Let's do a quick breakout room right after this call.",
        translation: "Rất tốt Alex. Chúng ta sẽ vào breakout room ngay sau cuộc họp này nhé.",
      },
    ],
    grammarFocus: {
      rule: "Present Continuous for Current Tasks",
      explanation: "Using 'I am wiring up...' or 'I'm currently working on...' emphasizes active engagement today rather than a finished fact.",
      examples: [
        "Today I am hooking up the state management.",
        "I'm currently debugging the token refresh loop.",
      ],
    },
  },
  {
    id: "slide-8",
    slideDeckId: "deck-agile-06",
    pageNumber: 8,
    title: "Asking for Help Politely & Effectively",
    extractedText: "Phrases for asking for help without sounding demanding: Could you spare 5 minutes? Would you mind taking a quick look? I'd appreciate your eyes on this PR.",
    bulletPoints: [
      "Casual: 'Hey Lan, got a quick minute to look at this error?'",
      "Professional: 'Would you mind reviewing my pull request when you get a chance?'",
      "Expressing urgency: 'This is holding up the deployment, could someone jump on a quick huddle?'",
    ],
  },
  {
    id: "slide-9",
    slideDeckId: "deck-agile-06",
    pageNumber: 9,
    title: "Handling Delays and Slipping Deadlines",
    extractedText: "How to announce a delay professionally: 'We ran into unexpected complexity with...', 'To ensure stability, I'm proposing we push deployment by one day.'",
    bulletPoints: [
      "Be proactive: notify the team before the sprint ends, not after",
      "Explain the 'why': technical debt, edge cases, external API downtime",
      "Propose a solution: 'I recommend we descope feature Y to hit our milestone.'",
    ],
  },
  {
    id: "slide-10",
    slideDeckId: "deck-agile-06",
    pageNumber: 10,
    title: "Vocabulary Review: Sprint Retrospective Terms",
    extractedText: "Retrospective categories: What went well? What could be improved? Action items. Shout-outs and team kudos.",
    keyVocabulary: [
      {
        word: "Action Item",
        phonetics: "/ˈæk.ʃən ˌaɪ.t̬əm/",
        definition: "A specific documented task assigned to a person to resolve an issue.",
        example: "We assigned an action item to improve our unit test coverage above 80%.",
      },
      {
        word: "Root Cause",
        phonetics: "/ruːt kɑːz/",
        definition: "The fundamental underlying reason for a problem or defect.",
        example: "The root cause of the memory leak was an unclosed database session.",
      },
    ],
  },
  {
    id: "slide-11",
    slideDeckId: "deck-agile-06",
    pageNumber: 11,
    title: "Practice Exercise: Spot the Mistake",
    extractedText: "Spot the grammar mistake: 'Yesterday I have finished the ticket and today I work on backend.' What is the natural correction?",
    bulletPoints: [
      "Incorrect: 'Yesterday I have finished...'",
      "Correction: 'Yesterday I finished...' (Past Simple with specific past time 'yesterday')",
      "Incorrect: 'today I work...'",
      "Correction: 'today I am working on...' (Present continuous for current sprint progress)",
    ],
  },
  {
    id: "slide-12",
    slideDeckId: "deck-agile-06",
    pageNumber: 12,
    title: "Speaking Drill: 60-Second Standup Template",
    extractedText: "Your turn to speak! Use the structured template: 1. Greeting & Yesterday's achievement. 2. Today's focus. 3. Blocker or collaboration request.",
    bulletPoints: [
      "Step 1: 'Good morning, on my end yesterday I completed...'",
      "Step 2: 'For today, my primary objective is to deliver...'",
      "Step 3: 'In terms of blockers, everything is green / I need help with...'",
      "Step 4: 'Thanks, handing off to...' ",
    ],
  },
  {
    id: "slide-13",
    slideDeckId: "deck-agile-06",
    pageNumber: 13,
    title: "Written Communication: Async Slack Standups",
    extractedText: "Writing async standup updates in Slack / Teams: Use emojis, bullet points, and ticket IDs to make your message easily scannable.",
    bulletPoints: [
      "✅ Yesterday: Closed #304, reviewed PR #310",
      "🎯 Today: Implementing citation jump in Lesson Viewer (#315)",
      "🚧 Blockers: Awaiting Figma design sign-off for Dark Mode",
    ],
  },
  {
    id: "slide-14",
    slideDeckId: "deck-agile-06",
    pageNumber: 14,
    title: "Key Takeaways: Communication Etiquette",
    extractedText: "Three principles: 1. Keep it concise (< 90 seconds). 2. Focus on value delivered, not just time spent. 3. Take technical deep-dives offline after the standup.",
    bulletPoints: [
      "1. Be succinct: Daily standup is not a status interrogation",
      "2. Highlight blockers early: Don't wait until sprint end",
      "3. Use Parking Lot: Discuss technical nuances after the main standup",
    ],
  },
  {
    id: "slide-15",
    slideDeckId: "deck-agile-06",
    pageNumber: 15,
    title: "Next Steps & Homework Assignment",
    extractedText: "Homework: 1. Complete the Quiz on Agile collocations. 2. Submit a 150-word Sprint Retro summary in the Writing tab. 3. Record your 60-second Standup speech in the Speaking tab.",
    bulletPoints: [
      "Writing Assignment: Sprint Retrospective reflection",
      "Speaking Assignment: Record your voice in the browser recorder",
      "Vocabulary Quiz: 4 multiple-choice questions with instant AI explanation",
    ],
  },
];

export const mockTeacherNotesLesson6: Record<number, TeacherNote> = {
  2: {
    id: "tn-2",
    slidePageId: "slide-2",
    pageNumber: 2,
    content: "Giảng viên lưu ý: Học viên Việt Nam rất hay nhầm lẫn giữa Thì Hiện Tại Hoàn Thành và Quá Khứ Đơn khi có từ 'yesterday'. Hãy nhấn mạnh rằng 'yesterday' bắt buộc đi với Past Simple.",
    updatedAt: "2026-02-18T10:00:00Z",
  },
  7: {
    id: "tn-7",
    slidePageId: "slide-7",
    pageNumber: 7,
    content: "Ghi chú của giảng viên cho Slide 7: Đây là mẫu hội thoại chuẩn nhất cho buổi họp Standup hàng ngày. Chú ý cách Alex dùng cụm từ 'wrapped up' (hoàn thành) thay vì lặp lại từ 'finished', và cách xin 10 phút họp riêng bằng cụm 'sync on something'. Học viên nên luyện đọc to đoạn này 3 lần để quen ngữ điệu tự nhiên.",
    updatedAt: "2026-02-20T14:30:00Z",
  },
  10: {
    id: "tn-10",
    slidePageId: "slide-10",
    pageNumber: 10,
    content: "Phần Retrospective rất quan trọng trong văn hóa Agile phương Tây. Hãy khuyến khích học viên ghi nhớ cụm 'action items' và 'root cause analysis'.",
    updatedAt: "2026-02-21T09:15:00Z",
  },
};

export const mockLessonAgile06: Lesson = {
  id: "lesson-agile-06",
  courseId: "course-agile-tech",
  title: "Day 06: Agile Standups & Life Cycle Workflow",
  orderIndex: 6,
  description: "Làm chủ kỹ năng giao tiếp trong buổi họp Daily Standup tiếng Anh, phân biệt Blocker vs Impediment, và chuẩn hóa ngữ pháp khi báo cáo tiến độ công việc.",
  durationMinutes: 45,
  totalSlides: 15,
  status: "in_progress",
  sections: [
    {
      id: "sec-workflow",
      title: "day06-workflow",
      startPage: 1,
      endPage: 5,
      isCompleted: true,
    },
    {
      id: "sec-lifecycle",
      title: "day06-annotation-lifecycle",
      startPage: 6,
      endPage: 10,
      isCompleted: false,
    },
    {
      id: "sec-practice",
      title: "day06-practice-dialogue",
      startPage: 11,
      endPage: 15,
      isCompleted: false,
    },
  ],
  slides: mockSlidesLesson6,
  teacherNotes: mockTeacherNotesLesson6,
  studentNotes: {},
};

