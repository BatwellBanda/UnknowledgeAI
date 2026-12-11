"""Class-level results for a course's instructor.

Built only from answers to questions currently published to the class, by currently enrolled
students. Groups smaller than the minimum size report counts only, so no one student's
results can be read off. No response names or identifies a student.
"""
import uuid
from datetime import datetime
from pydantic import BaseModel


class MaterialSummary(BaseModel):
    published: int
    searchable: int
    not_ready: int
    failed: int


class LevelCounts(BaseModel):
    weak: int
    developing: int
    strong: int
    not_enough_evidence: int


class TopicInsight(BaseModel):
    topic_id: uuid.UUID
    name: str
    published_questions: int
    students: int
    answers: int
    reported: bool
    correct_rate: float | None = None
    levels: LevelCounts | None = None


class QuestionInsight(BaseModel):
    question_id: uuid.UUID
    topic_id: uuid.UUID
    topic_name: str
    stem: str
    options: list[str]
    correct_index: int
    students: int
    answers: int
    reported: bool
    correct_rate: float | None = None
    option_counts: list[int] | None = None
    skipped: int | None = None
    # Answers given before the question's wording or options were last changed.
    earlier_version_answers: int


class CourseInsights(BaseModel):
    course_id: uuid.UUID
    generated_at: datetime
    min_group_size: int
    enrolled_students: int
    practising_students: int
    materials: MaterialSummary
    topics: list[TopicInsight]
    questions: list[QuestionInsight]
