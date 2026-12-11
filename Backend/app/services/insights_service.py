"""Class-level results for a course's instructor (see app.schemas.insights for the privacy rules).

Evidence is limited to answers to questions currently published to the class, given by
students currently enrolled. Students' own practice on private questions is never included,
so these levels can differ from what each student sees for themselves.
"""
from collections import defaultdict
from datetime import datetime, timezone
from sqlalchemy.orm import Session
from app.core.config import settings
from app.models.course import Enrollment
from app.models.document import Document
from app.models.learning import QuizAttempt, QuizAttemptAnswer, QuizQuestion, Topic
from app.models.user import User
from app.schemas.insights import CourseInsights, LevelCounts, MaterialSummary, QuestionInsight, TopicInsight
from app.services import course_service
from app.services.mastery_service import Evidence, assess


def rate(correct: int, total: int) -> float | None:
    return round(correct / total, 3) if total else None


def course_insights(db: Session, course_id, user: User, now: datetime | None = None) -> CourseInsights:
    course = course_service.require_management(db, course_id, user)
    now = now or datetime.now(timezone.utc)
    minimum = settings.INSIGHTS_MIN_GROUP_SIZE

    enrolled = {row[0] for row in db.query(Enrollment.user_id).filter(Enrollment.course_id == course.id).all()}
    topics = db.query(Topic).filter(Topic.course_id == course.id).order_by(Topic.name, Topic.id).all()
    topic_names = {t.id: t.name for t in topics}
    published = db.query(QuizQuestion).filter(
        QuizQuestion.course_id == course.id, QuizQuestion.visibility == "course",
    ).order_by(QuizQuestion.created_at, QuizQuestion.id).all()
    by_id = {q.id: q for q in published}

    rows = []
    if published and enrolled:
        rows = db.query(QuizAttemptAnswer, QuizAttempt.user_id).join(
            QuizAttempt, QuizAttempt.id == QuizAttemptAnswer.attempt_id,
        ).filter(
            QuizAttempt.course_id == course.id, QuizAttempt.status == "submitted",
            QuizAttempt.user_id.in_(enrolled), QuizAttemptAnswer.question_id.in_(list(by_id)),
            QuizAttemptAnswer.answered_at.is_not(None),
        ).all()

    topic_evidence = defaultdict(lambda: defaultdict(list))  # topic -> student -> evidence
    question_answers = defaultdict(list)  # question -> [(student, answer)]
    for answer, student_id in rows:
        # Attribute each answer to the question's current topic, as the instructor sees it now.
        topic_id = by_id[answer.question_id].topic_id
        topic_evidence[topic_id][student_id].append(Evidence(answer.answered_at, bool(answer.is_correct), answer.attempt_id))
        question_answers[answer.question_id].append((student_id, answer))

    topic_views = []
    for topic in topics:
        students = topic_evidence.get(topic.id, {})
        evidence = [e for items in students.values() for e in items]
        view = TopicInsight(topic_id=topic.id, name=topic.name, students=len(students), answers=len(evidence),
                            published_questions=sum(q.topic_id == topic.id for q in published), reported=len(students) >= minimum)
        if view.reported:
            levels = defaultdict(int)
            for items in students.values():
                levels[assess(items, now).level] += 1
            view.correct_rate = rate(sum(e.correct for e in evidence), len(evidence))
            view.levels = LevelCounts(**{key: levels.get(key, 0) for key in LevelCounts.model_fields})
        topic_views.append(view)

    question_views = []
    for question in published:
        answers = question_answers.get(question.id, [])
        # Only answers to the current wording and options can be compared option by option.
        current = [(s, a) for s, a in answers if a.options == question.options and a.correct_index == question.correct_index]
        students = {s for s, _ in current}
        view = QuestionInsight(
            question_id=question.id, topic_id=question.topic_id, topic_name=topic_names.get(question.topic_id, ""),
            stem=question.stem, options=question.options, correct_index=question.correct_index,
            students=len(students), answers=len(current), reported=len(students) >= minimum,
            earlier_version_answers=len(answers) - len(current),
        )
        if view.reported:
            counts = [0] * len(question.options)
            for _, a in current:
                if a.chosen_index is not None and 0 <= a.chosen_index < len(counts):
                    counts[a.chosen_index] += 1
            view.option_counts = counts
            view.skipped = len(current) - sum(counts)
            view.correct_rate = rate(sum(bool(a.is_correct) for _, a in current), len(current))
        question_views.append(view)

    statuses = [status for (status,) in db.query(Document.processing_status).filter(
        Document.course_id == course.id, Document.visibility == "course").all()]
    materials = MaterialSummary(
        published=len(statuses), searchable=statuses.count("embedded"), failed=statuses.count("failed"),
        not_ready=sum(s not in {"embedded", "failed"} for s in statuses),
    )
    practising = {student for students in topic_evidence.values() for student in students}
    return CourseInsights(course_id=course.id, generated_at=now, min_group_size=minimum, enrolled_students=len(enrolled),
                          practising_students=len(practising), materials=materials, topics=topic_views, questions=question_views)
