import uuid

from app.schemas.common import CamelModel


class SpeakingCategoryOut(CamelModel):
    id: uuid.UUID
    code: str
    name: str
    description: str | None = None
    topic_count: int


class SpeakingTopicSummaryOut(CamelModel):
    id: uuid.UUID
    category_id: uuid.UUID
    external_code: str
    title: str
    vocabulary_count: int
    sentence_count: int
    question_count: int


class SpeakingTopicDetailOut(CamelModel):
    id: uuid.UUID
    category_id: uuid.UUID
    category_code: str
    external_code: str
    title: str
    vocabulary_count: int
    sentence_count: int
    question_count: int


class SpeakingVocabularyItemOut(CamelModel):
    id: uuid.UUID
    english_word: str
    vietnamese_meaning: str | None = None
    ipa: str | None = None
    example_sentence: str | None = None
    example_translation: str | None = None
    image_link: str | None = None
    difficulty_tier: str | None = None
    cefr_level: str | None = None


class SpeakingReferenceSentenceOut(CamelModel):
    id: uuid.UUID
    sentence_text: str
    ipa: str | None = None
    vietnamese_translation: str | None = None
    source_page: str | None = None
    difficulty_tier: str | None = None
    cefr_level: str | None = None
    image_link: str | None = None


class SpeakingQuestionOut(CamelModel):
    id: uuid.UUID
    question_text: str
    source_type: str | None = None
    source_page: str | None = None
    difficulty_tier: str | None = None
    cefr_level: str | None = None


class PageInfoOut(CamelModel):
    page: int
    page_size: int
    total_items: int
    total_pages: int


class SpeakingVocabularyPageOut(CamelModel):
    items: list[SpeakingVocabularyItemOut]
    page_info: PageInfoOut


class SpeakingReferenceSentencePageOut(CamelModel):
    items: list[SpeakingReferenceSentenceOut]
    page_info: PageInfoOut


class SpeakingQuestionPageOut(CamelModel):
    items: list[SpeakingQuestionOut]
    page_info: PageInfoOut
