/**
 * Speaking Practice content catalog — read-only (SpeakUp CSV import).
 * Backend: api/v1/speaking_content.py.
 */

import { apiClient } from "./api-client";
import type {
  SpeakingCategory,
  SpeakingQuestionPage,
  SpeakingReferenceSentencePage,
  SpeakingTopicDetail,
  SpeakingTopicSummary,
  SpeakingVocabularyPage,
} from "@/types/speaking";

export const speakingContentService = {
  async getCategories(): Promise<SpeakingCategory[]> {
    return apiClient<SpeakingCategory[]>("/speaking/categories");
  },

  async getTopics(categoryId: string): Promise<SpeakingTopicSummary[]> {
    return apiClient<SpeakingTopicSummary[]>(`/speaking/categories/${categoryId}/topics`);
  },

  async getTopic(topicId: string): Promise<SpeakingTopicDetail> {
    return apiClient<SpeakingTopicDetail>(`/speaking/topics/${topicId}`);
  },

  async getVocabulary(
    topicId: string,
    page = 1,
    pageSize = 20
  ): Promise<SpeakingVocabularyPage> {
    return apiClient<SpeakingVocabularyPage>(
      `/speaking/topics/${topicId}/vocabulary?page=${page}&page_size=${pageSize}`
    );
  },

  async getSentences(
    topicId: string,
    page = 1,
    pageSize = 20
  ): Promise<SpeakingReferenceSentencePage> {
    return apiClient<SpeakingReferenceSentencePage>(
      `/speaking/topics/${topicId}/sentences?page=${page}&page_size=${pageSize}`
    );
  },

  async getQuestions(
    topicId: string,
    page = 1,
    pageSize = 20
  ): Promise<SpeakingQuestionPage> {
    return apiClient<SpeakingQuestionPage>(
      `/speaking/topics/${topicId}/questions?page=${page}&page_size=${pageSize}`
    );
  },
};
