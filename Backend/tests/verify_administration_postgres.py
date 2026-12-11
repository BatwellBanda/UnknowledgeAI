"""Opt-in PostgreSQL check for lecturer and admin features (milestone 6).

Run from Backend: python tests/verify_administration_postgres.py
In a fresh, transaction-scoped schema it:
- migrates to a3d9e6f1c204, adds a legacy account, then upgrades to head and checks the account stays active;
- compares the user model with the migrated schema;
- through the API: searches and filters users, suspends and restores an account, reads the overview,
  edits and reassigns a course, and reads class insights built from PostgreSQL JSON answers;
- downgrades and re-upgrades.
Everything is rolled back; development data is unchanged.
"""
import asyncio
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import inspect, text
from sqlalchemy.orm import Session
from app.core.security import create_access_token, hash_password
from app.main import app
from app.models.course import Course, Enrollment
from app.models.document import Document
from app.models.learning import QuizAttempt, QuizAttemptAnswer, QuizQuestion, Topic
from app.models.role import Role
from app.models.user import User
from app.services import insights_service
from database.connection import Base, engine, get_db

ACCOUNT_COLUMNS = {"is_active", "suspended_at"}
PASSWORD = "a long verification passphrase"


def user_differences(connection):
    context = MigrationContext.configure(connection, opts={"include_schemas": False, "compare_type": True})
    differences = []
    for difference in compare_metadata(context, Base.metadata):
        flat = difference if isinstance(difference, tuple) else difference[0]
        names = {getattr(item, "name", None) for item in flat if item is not None}
        names |= {getattr(getattr(item, "table", None), "name", None) for item in flat if item is not None}
        if "users" in names:
            differences.append(difference)
    return differences


def bearer(user):
    return {"Authorization": f"Bearer {create_access_token({'sub': str(user.id), 'ver': user.token_version or 0})}"}


async def staff_loop(connection):
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    app.dependency_overrides[get_db] = lambda: session
    try:
        roles = {r.name: r for r in session.query(Role).all()}
        hashed = hash_password(PASSWORD)
        admin = User(full_name="Admin", email="admin@verify.example.com", hashed_password=hashed, role_id=roles["ADMIN"].id)
        lecturer = User(full_name="Lecturer", email="lecturer@verify.example.com", hashed_password=hashed, role_id=roles["LECTURER"].id)
        colleague = User(full_name="Colleague", email="colleague@verify.example.com", hashed_password=hashed, role_id=roles["LECTURER"].id)
        students = [User(full_name=f"Student {n}", email=f"student{n}_x@verify.example.com", hashed_password=hashed, role_id=roles["STUDENT"].id) for n in range(3)]
        session.add_all([admin, lecturer, colleague, *students])
        session.flush()
        course = Course(code="VER101", title="Verification", instructor_id=lecturer.id)
        session.add(course)
        session.flush()
        document = Document(owner_id=lecturer.id, course_id=course.id, visibility="course", original_filename="notes.txt",
                            stored_filename=f"{uuid.uuid4()}.txt", file_type="txt", file_size_bytes=10, processing_status="embedded")
        topic = Topic(course_id=course.id, name="Subnetting")
        session.add_all([document, topic, *[Enrollment(course_id=course.id, user_id=s.id) for s in students]])
        session.flush()
        question = QuizQuestion(owner_id=lecturer.id, course_id=course.id, topic_id=topic.id, document_id=document.id, source_quote="q",
                                stem="S?", options=["a", "b", "c"], correct_index=0, explanation="e", reviewed=True, visibility="course")
        session.add(question)
        session.flush()
        now = datetime.now(timezone.utc)
        for student, choices in zip(students, ([0, 0, 0, 0], [0, 0, 2, 0], [None, 1, 1, 0])):
            attempt = QuizAttempt(user_id=student.id, course_id=course.id, status="submitted", total_count=4, submitted_at=now)
            for position, choice in enumerate(choices):
                attempt.answers.append(QuizAttemptAnswer(position=position, question_id=question.id, topic_id=topic.id, stem="S?",
                    options=["a", "b", "c"], correct_index=0, explanation="e", source_quote="q", chosen_index=choice,
                    is_correct=choice == 0, answered_at=now - timedelta(hours=position)))
            session.add(attempt)
        session.commit()

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            # "_" must match literally: as a LIKE wildcard, "t_x" would match "student0_x".
            assert (await client.get("/admin/users", params={"q": "t_x"}, headers=bearer(admin))).json() == []
            found = await client.get("/admin/users", params={"q": "0_X@"}, headers=bearer(admin))
            assert found.status_code == 200, found.text
            assert [u["full_name"] for u in found.json()] == ["Student 0"], found.json()
            assert (await client.get("/admin/users", params={"q": "t%x"}, headers=bearer(admin))).json() == []
            listed = await client.get("/admin/users", params={"role": "LECTURER", "active": "true"}, headers=bearer(admin))
            assert {u["full_name"] for u in listed.json()} == {"Lecturer", "Colleague"}

            login = await client.post("/auth/login", json={"email": students[0].email, "password": PASSWORD})
            old = {"Authorization": f"Bearer {login.json()['access_token']}"}
            suspended = await client.patch(f"/admin/users/{students[0].id}/status", headers=bearer(admin), json={"active": False})
            assert suspended.status_code == 200 and not suspended.json()["is_active"], suspended.text
            assert (await client.get("/users/me", headers=old)).status_code == 401
            assert (await client.post("/auth/login", json={"email": students[0].email, "password": PASSWORD})).status_code == 403
            overview = (await client.get("/admin/overview", headers=bearer(admin))).json()
            assert overview["accounts"]["suspended"] == 1 and overview["materials"]["published"] == 1, overview
            assert (await client.patch(f"/admin/users/{students[0].id}/status", headers=bearer(admin), json={"active": True})).json()["is_active"]

            with patch.object(insights_service.settings, "INSIGHTS_MIN_GROUP_SIZE", 3):
                insights = await client.get(f"/courses/{course.id}/insights", headers=bearer(lecturer))
            assert insights.status_code == 200, insights.text
            data = insights.json()
            topic_view = data["topics"][0]
            assert topic_view["reported"] and topic_view["answers"] == 12, topic_view
            assert topic_view["levels"] == {"weak": 1, "developing": 1, "strong": 1, "not_enough_evidence": 0}, topic_view
            item = data["questions"][0]
            assert item["option_counts"] == [8, 2, 1] and item["skipped"] == 1, item
            assert not any(s.full_name in insights.text or s.email in insights.text or str(s.id) in insights.text for s in students)

            edited = await client.patch(f"/courses/{course.id}", headers=bearer(lecturer), json={"title": "Verified"})
            assert edited.status_code == 200 and edited.json()["title"] == "Verified", edited.text
            moved = await client.patch(f"/courses/{course.id}", headers=bearer(admin), json={"instructor_id": str(colleague.id)})
            assert moved.status_code == 200, moved.text
            assert (await client.get(f"/courses/{course.id}/insights", headers=bearer(lecturer))).status_code == 403
            assert (await client.get(f"/courses/{course.id}/insights", headers=bearer(colleague))).status_code == 200
    finally:
        app.dependency_overrides.clear()
        session.close()


def verify():
    schema = "administration_test_" + uuid.uuid4().hex
    assert schema.isidentifier()
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
            connection.execute(text(f'SET LOCAL search_path TO "{schema}", public'))
            config = Config("alembic.ini")
            config.attributes["connection"] = connection
            config.attributes["version_table_schema"] = schema
            command.upgrade(config, "a3d9e6f1c204")
            for name in ["STUDENT", "LECTURER", "ADMIN"]:
                connection.execute(text("INSERT INTO roles (id, name) VALUES (:id, :name)"), {"id": uuid.uuid4(), "name": name})
            connection.execute(text(
                "INSERT INTO users (id, full_name, email, hashed_password, role_id) "
                "SELECT :id, 'Legacy', 'legacy@verify.example.com', 'x', id FROM roles WHERE name = 'STUDENT'"), {"id": uuid.uuid4()})
            command.upgrade(config, "head")
            assert ACCOUNT_COLUMNS <= {c["name"] for c in inspect(connection).get_columns("users", schema=schema)}
            assert connection.scalar(text("SELECT is_active FROM users WHERE email = 'legacy@verify.example.com'")) is True
            differences = user_differences(connection)
            assert not differences, f"Models and migration differ: {differences}"
            print("Migration b6e4f2a9c815 applied; existing accounts stay active; user model matches the migrated schema")
            asyncio.run(staff_loop(connection))
            print("API loop on PostgreSQL: literal user search, suspension and sign-in refusal, overview, "
                  "course edit and reassignment, class insights with group levels and option counts: passed")
            command.downgrade(config, "a3d9e6f1c204")
            assert not ACCOUNT_COLUMNS & {c["name"] for c in inspect(connection).get_columns("users", schema=schema)}
            assert connection.scalar(text("SELECT count(*) FROM users")) == 7
            command.upgrade(config, "head")
            print("Downgrade to a3d9e6f1c204 keeps accounts; re-upgrade succeeds")
        finally:
            transaction.rollback()
            print("Temporary schema rolled back; development records unchanged")


if __name__ == "__main__":
    verify()
