"""Milestone 6: lecturer course management, class insights and admin account tools."""
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from sqlalchemy import select

from test_foundation import PASSWORD, APITestCase
from test_learning import LearningAPITestCase
from app.models.course import Course, Enrollment
from app.models.document import Document
from app.models.learning import QuizAttempt, QuizAttemptAnswer, QuizQuestion
from app.models.processing_job import ProcessingJob
from app.models.role import Role
from app.models.user import User
from app.services import insights_service


class StaffTestCase(APITestCase):
    def setUp(self):
        super().setUp()
        roles = {r.name: r for r in self.db.scalars(select(Role))}
        self.lecturer = User(full_name="Lecturer", email="lecturer@example.com", hashed_password=self.fixture_hash, role_id=roles["LECTURER"].id)
        self.colleague = User(full_name="Colleague", email="colleague@example.com", hashed_password=self.fixture_hash, role_id=roles["LECTURER"].id)
        self.admin = User(full_name="Admin", email="admin@example.com", hashed_password=self.fixture_hash, role_id=roles["ADMIN"].id)
        self.db.add_all([self.lecturer, self.colleague, self.admin])
        self.db.flush()
        self.course = Course(code="NET101", title="Networking", description="Old", instructor_id=self.lecturer.id)
        self.db.add(self.course)
        self.db.commit()

    async def login(self, email="owner@example.com", password=PASSWORD):
        return await self.client.post("/auth/login", json={"email": email, "password": password})


class AdminAccountTests(StaffTestCase):
    async def test_only_admins_list_users_with_search_and_filters(self):
        for user in (self.owner, self.lecturer):
            self.assertEqual((await self.client.get("/admin/users", headers=self.headers(user))).status_code, 403)
        listed = await self.client.get("/admin/users", headers=self.headers(self.admin))
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual([u["full_name"] for u in listed.json()], ["Admin", "Colleague", "Lecturer", "Other", "Owner"])
        self.assertTrue(all(u["is_active"] for u in listed.json()))
        found = await self.client.get("/admin/users", params={"q": "LECT"}, headers=self.headers(self.admin))
        self.assertEqual([u["email"] for u in found.json()], ["lecturer@example.com"])
        lecturers = await self.client.get("/admin/users", params={"role": "LECTURER"}, headers=self.headers(self.admin))
        self.assertEqual({u["full_name"] for u in lecturers.json()}, {"Lecturer", "Colleague"})
        # LIKE wildcards in a search are literal characters.
        wildcard = await self.client.get("/admin/users", params={"q": "%"}, headers=self.headers(self.admin))
        self.assertEqual(wildcard.json(), [])
        paged = await self.client.get("/admin/users", params={"limit": 2, "offset": 2}, headers=self.headers(self.admin))
        self.assertEqual([u["full_name"] for u in paged.json()], ["Lecturer", "Other"])

    async def test_suspension_revokes_sessions_blocks_sign_in_and_can_be_lifted(self):
        old = {"Authorization": f"Bearer {(await self.login()).json()['access_token']}"}
        path = f"/admin/users/{self.owner.id}/status"
        self.assertEqual((await self.client.patch(path, headers=self.headers(self.lecturer), json={"active": False})).status_code, 403)
        suspended = await self.client.patch(path, headers=self.headers(self.admin), json={"active": False})
        self.assertEqual(suspended.status_code, 200, suspended.text)
        self.assertFalse(suspended.json()["is_active"])
        self.assertIsNotNone(suspended.json()["suspended_at"])
        self.assertEqual((await self.client.get("/users/me", headers=old)).status_code, 401)
        # Even a freshly minted token for the right version is refused while suspended.
        self.assertEqual((await self.client.get("/users/me", headers=self.headers(self.owner, ver=self.owner.token_version))).status_code, 401)
        # A wrong password still looks like any failed sign-in; only the right one learns of the suspension.
        self.assertEqual((await self.login(password="wrong guess")).status_code, 401)
        blocked = await self.login()
        self.assertEqual(blocked.status_code, 403)
        self.assertIn("suspended", blocked.json()["detail"])
        restored = await self.client.patch(path, headers=self.headers(self.admin), json={"active": True})
        self.assertTrue(restored.json()["is_active"])
        self.assertIsNone(restored.json()["suspended_at"])
        self.assertEqual((await self.login()).status_code, 200)
        # Data was kept throughout.
        self.assertIsNotNone(self.db.get(Document, self.document.id))

    async def test_admin_cannot_suspend_self_and_unknown_users_are_404(self):
        own = await self.client.patch(f"/admin/users/{self.admin.id}/status", headers=self.headers(self.admin), json={"active": False})
        self.assertEqual(own.status_code, 400)
        missing = await self.client.patch(f"/admin/users/{uuid.uuid4()}/status", headers=self.headers(self.admin), json={"active": False})
        self.assertEqual(missing.status_code, 404)

    async def test_suspended_admin_loses_admin_access(self):
        self.admin.is_active = False
        self.db.commit()
        self.assertEqual((await self.client.get("/admin/overview", headers=self.headers(self.admin))).status_code, 401)

    async def test_teaching_users_cannot_be_demoted_until_their_courses_move(self):
        path = f"/users/{self.lecturer.id}/role"
        blocked = await self.client.patch(path, headers=self.headers(self.admin), json={"role": "STUDENT"})
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual((await self.client.patch(path, headers=self.headers(self.admin), json={"role": "ADMIN"})).status_code, 200)
        moved = await self.client.patch(f"/courses/{self.course.id}", headers=self.headers(self.admin), json={"instructor_id": str(self.colleague.id)})
        self.assertEqual(moved.status_code, 200, moved.text)
        self.assertEqual((await self.client.patch(path, headers=self.headers(self.admin), json={"role": "STUDENT"})).status_code, 200)

    async def test_overview_reports_counts_but_no_names_or_content(self):
        self.db.add_all([
            Document(owner_id=self.lecturer.id, course_id=self.course.id, visibility="course", original_filename="published-secret.pdf",
                     stored_filename="p.pdf", file_type="pdf", file_size_bytes=90, processing_status="embedded"),
            Document(owner_id=self.other.id, original_filename="lecture.mp3", stored_filename="l.mp3", file_type="mp3",
                     file_size_bytes=900, processing_status="failed"),
            Enrollment(course_id=self.course.id, user_id=self.owner.id),
        ])
        self.db.flush()
        now = datetime.now(timezone.utc)
        self.db.add_all([
            ProcessingJob(document_id=self.document.id, status="queued", created_at=now - timedelta(minutes=5)),
            ProcessingJob(document_id=self.document.id, status="failed", created_at=now - timedelta(days=1)),
            ProcessingJob(document_id=self.document.id, status="failed", created_at=now - timedelta(days=9)),
        ])
        self.other.is_active = False
        self.db.commit()
        self.assertEqual((await self.client.get("/admin/overview", headers=self.headers(self.lecturer))).status_code, 403)
        response = await self.client.get("/admin/overview", headers=self.headers(self.admin))
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["accounts"], {"total": 5, "suspended": 1, "by_role": {"STUDENT": 2, "LECTURER": 2, "ADMIN": 1}})
        self.assertEqual((data["courses"], data["enrolments"]), (1, 1))
        self.assertEqual(data["materials"]["total"], 3)
        self.assertEqual(data["materials"]["published"], 1)
        self.assertEqual(data["materials"]["recordings"], 1)
        self.assertEqual(data["materials"]["storage_bytes"], 1000)
        self.assertEqual(data["materials"]["by_status"], {"uploaded": 1, "embedded": 1, "failed": 1})
        self.assertEqual((data["processing"]["queued"], data["processing"]["failed_last_7_days"]), (1, 1))
        self.assertGreaterEqual(data["processing"]["oldest_queued_wait_seconds"], 290)
        for private in ("published-secret", "lecture.mp3", "private.txt", "owner@example.com"):
            self.assertNotIn(private, response.text)


class CourseManagementTests(StaffTestCase):
    async def test_instructor_and_admin_edit_course_details(self):
        path = f"/courses/{self.course.id}"
        for outsider in (self.owner, self.colleague):
            self.assertEqual((await self.client.patch(path, headers=self.headers(outsider), json={"title": "Hijacked"})).status_code, 403)
        edited = await self.client.patch(path, headers=self.headers(self.lecturer), json={"title": " Computer Networks ", "description": "  "})
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertEqual((edited.json()["title"], edited.json()["description"]), ("Computer Networks", None))
        self.assertEqual(edited.json()["join_code"], self.course.join_code)
        self.assertEqual((await self.client.patch(path, headers=self.headers(self.lecturer), json={"title": ""})).status_code, 422)
        self.assertEqual((await self.client.patch(path, headers=self.headers(self.lecturer), json={"title": None})).status_code, 422)
        by_admin = await self.client.patch(path, headers=self.headers(self.admin), json={"description": "Layers and addressing"})
        self.assertEqual(by_admin.json()["description"], "Layers and addressing")
        self.assertEqual(by_admin.json()["title"], "Computer Networks")

    async def test_only_admin_reassigns_and_only_to_an_active_lecturer_or_admin(self):
        path = f"/courses/{self.course.id}"
        self.assertEqual((await self.client.patch(path, headers=self.headers(self.lecturer), json={"instructor_id": str(self.colleague.id)})).status_code, 403)
        # Restating the current instructor is not a reassignment.
        self.assertEqual((await self.client.patch(path, headers=self.headers(self.lecturer), json={"instructor_id": str(self.lecturer.id)})).status_code, 200)
        for target in (self.owner.id, uuid.uuid4()):
            self.assertEqual((await self.client.patch(path, headers=self.headers(self.admin), json={"instructor_id": str(target)})).status_code, 400)
        self.colleague.is_active = False
        self.db.commit()
        self.assertEqual((await self.client.patch(path, headers=self.headers(self.admin), json={"instructor_id": str(self.colleague.id)})).status_code, 400)
        self.colleague.is_active = True
        self.db.add(Enrollment(course_id=self.course.id, user_id=self.colleague.id))
        self.db.commit()
        moved = await self.client.patch(path, headers=self.headers(self.admin), json={"instructor_id": str(self.colleague.id)})
        self.assertEqual(moved.status_code, 200, moved.text)
        self.assertEqual(moved.json()["instructor_id"], str(self.colleague.id))
        self.assertIsNone(self.db.query(Enrollment).filter(Enrollment.user_id == self.colleague.id).first())
        # Management follows the instructor.
        self.assertIsNone((await self.client.get(path, headers=self.headers(self.lecturer))).json()["join_code"])
        self.assertIsNotNone((await self.client.get(path, headers=self.headers(self.colleague))).json()["join_code"])
        self.assertEqual((await self.client.get(f"{path}/students", headers=self.headers(self.lecturer))).status_code, 403)


class InsightTests(LearningAPITestCase):
    def setUp(self):
        super().setUp()
        student_role = self.db.scalar(select(Role).where(Role.name == "STUDENT"))
        self.third = User(full_name="Third Student", email="third@example.com", hashed_password=self.fixture_hash, role_id=student_role.id)
        self.db.add(self.third)
        self.db.commit()
        self.enrol(self.other)
        self.enrol(self.third)

    async def answer_quiz(self, user, chosen: dict):
        """Take a quiz and answer by option text; unlisted stems are skipped."""
        quiz = (await self.start_quiz(user)).json()
        answers = {item["position"]: item["options"].index(chosen[item["stem"]]) if item["stem"] in chosen else None
                   for item in quiz["items"]}
        response = await self.client.post(f"/quizzes/{quiz['id']}/submit", headers=self.headers(user), json={"answers": answers})
        self.assertEqual(response.status_code, 200, response.text)

    async def insights(self, user=None):
        response = await self.client.get(f"/courses/{self.course.id}/insights", headers=self.headers(user or self.instructor))
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    async def test_only_course_managers_see_insights(self):
        admin_role = self.db.scalar(select(Role).where(Role.name == "ADMIN"))
        lecturer_role = self.db.scalar(select(Role).where(Role.name == "LECTURER"))
        admin = User(full_name="Admin", email="admin@example.com", hashed_password=self.fixture_hash, role_id=admin_role.id)
        colleague = User(full_name="Colleague", email="colleague@example.com", hashed_password=self.fixture_hash, role_id=lecturer_role.id)
        self.db.add_all([admin, colleague])
        self.db.commit()
        for outsider in (self.owner, colleague):
            response = await self.client.get(f"/courses/{self.course.id}/insights", headers=self.headers(outsider))
            self.assertEqual(response.status_code, 403)
        self.assertEqual((await self.insights(admin))["enrolled_students"], 3)

    async def test_small_groups_report_counts_without_results(self):
        await self.published_question()
        await self.answer_quiz(self.owner, {"What does a subnet mask separate?": "Two routers"})
        data = await self.insights()
        self.assertEqual((data["enrolled_students"], data["practising_students"], data["min_group_size"]), (3, 1, 3))
        topic = next(t for t in data["topics"] if t["name"] == "Subnetting")
        self.assertEqual((topic["students"], topic["answers"], topic["published_questions"]), (1, 1, 1))
        self.assertFalse(topic["reported"])
        self.assertIsNone(topic["correct_rate"])
        self.assertIsNone(topic["levels"])
        question = data["questions"][0]
        self.assertFalse(question["reported"])
        self.assertIsNone(question["option_counts"])
        self.assertIsNone(question["correct_rate"])

    async def test_class_results_use_published_questions_and_name_no_one(self):
        published = await self.published_question()
        stem = published["stem"]
        # A student's own private question on the same topic stays out of the class view.
        await self.create_question(self.owner, stem="My private check?")
        await self.answer_quiz(self.owner, {stem: "Network and host portions", "My private check?": "Two routers"})
        await self.answer_quiz(self.other, {stem: "Two routers"})
        await self.answer_quiz(self.third, {})
        data = await self.insights()
        self.assertEqual(data["practising_students"], 3)
        topic = next(t for t in data["topics"] if t["name"] == "Subnetting")
        self.assertTrue(topic["reported"])
        self.assertEqual((topic["students"], topic["answers"], topic["published_questions"]), (3, 3, 1))
        self.assertAlmostEqual(topic["correct_rate"], 0.333)
        self.assertEqual(topic["levels"], {"weak": 0, "developing": 0, "strong": 0, "not_enough_evidence": 3})
        routing = next(t for t in data["topics"] if t["name"] == "Routing")
        self.assertEqual((routing["students"], routing["reported"]), (0, False))
        self.assertEqual(len(data["questions"]), 1)
        question = data["questions"][0]
        self.assertEqual((question["option_counts"], question["skipped"], question["correct_rate"]), ([1, 1, 0, 0], 1, 0.333))
        self.assertEqual(question["earlier_version_answers"], 0)
        self.assertEqual(data["materials"], {"published": 1, "searchable": 1, "not_ready": 0, "failed": 0})
        raw = (await self.client.get(f"/courses/{self.course.id}/insights", headers=self.headers(self.instructor))).text
        for private in ("Owner", "owner@example.com", "Third Student", "My private check", str(self.owner.id), "draft.pdf"):
            self.assertNotIn(private, raw)

    async def test_removed_students_unpublished_and_edited_questions_drop_out(self):
        published = await self.published_question()
        for user in (self.owner, self.other, self.third):
            await self.answer_quiz(user, {published["stem"]: "Network and host portions"})
        with patch.object(insights_service.settings, "INSIGHTS_MIN_GROUP_SIZE", 2):
            self.assertEqual((await self.insights())["questions"][0]["correct_rate"], 1.0)
            # Editing the options separates earlier answers from the item analysis, not from the topic.
            await self.client.patch(f"/questions/{published['id']}", headers=self.headers(self.instructor),
                                    json={"options": ["Network and host portions", "Two routers", "Ports and sockets", "MAC addresses"]})
            data = await self.insights()
            question = data["questions"][0]
            self.assertEqual((question["answers"], question["earlier_version_answers"], question["reported"]), (0, 3, False))
            self.assertEqual(next(t for t in data["topics"] if t["name"] == "Subnetting")["answers"], 3)
            await self.client.delete(f"/courses/{self.course.id}/students/{self.third.id}", headers=self.headers(self.instructor))
            topic = next(t for t in (await self.insights())["topics"] if t["name"] == "Subnetting")
            self.assertEqual((topic["students"], topic["reported"]), (2, True))
            await self.client.delete(f"/questions/{published['id']}/publish", headers=self.headers(self.instructor))
            data = await self.insights()
        self.assertEqual((data["questions"], data["practising_students"]), ([], 0))

    async def test_class_levels_use_recency_weighted_mastery(self):
        question = QuizQuestion(owner_id=self.instructor.id, course_id=self.course.id, topic_id=self.subnetting.id, document_id=self.shared.id,
                                source_quote="q", stem="S", options=["a", "b"], correct_index=0, explanation="e", reviewed=True, visibility="course")
        self.db.add(question)
        self.db.flush()
        now = datetime.now(timezone.utc)
        for user, marks in ((self.owner, [1, 1, 1, 1]), (self.other, [1, 0, 1, 0, 1]), (self.third, [0, 0, 0, 1])):
            attempt = QuizAttempt(user_id=user.id, course_id=self.course.id, status="submitted", total_count=len(marks), submitted_at=now)
            for position, mark in enumerate(marks):
                attempt.answers.append(QuizAttemptAnswer(position=position, question_id=question.id, topic_id=self.subnetting.id, stem="S",
                    options=["a", "b"], correct_index=0, explanation="e", source_quote="q", chosen_index=0 if mark else 1,
                    is_correct=bool(mark), answered_at=now - timedelta(hours=position)))
            self.db.add(attempt)
        self.db.commit()
        data = await self.insights()
        topic = next(t for t in data["topics"] if t["name"] == "Subnetting")
        self.assertEqual(topic["levels"], {"weak": 1, "developing": 1, "strong": 1, "not_enough_evidence": 0})
        self.assertEqual(data["questions"][0]["option_counts"], [8, 5])


if __name__ == "__main__":
    unittest.main()
