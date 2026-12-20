// Fallback descriptions for Speaking Practice categories whose `description`
// field is null in the real data (confirmed via the live API: both
// "Daily Conversation" and "IELTS-style" currently have description=null).
// Shared between /speaking/practice and /speaking/practice/[categoryId] so
// the two pages never drift out of sync with two separate copies.
export const CATEGORY_DESCRIPTIONS: Record<string, string> = {
  daily_conversation: "Từ vựng, câu mẫu và câu hỏi cho các tình huống giao tiếp hàng ngày.",
  ielts_generated: "Nội dung luyện nói theo phong cách đề thi IELTS Speaking.",
};
