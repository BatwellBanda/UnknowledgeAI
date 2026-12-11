import hmac
from fastapi import HTTPException
from sqlalchemy import select, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from app.models.course import Course, Enrollment, new_join_code
from app.models.user import User
from app.schemas.course import CourseCreate, CourseUpdate


def accessible_course_ids(user_id):
    """Courses taught by or enrolled in by this user; usable inside document queries."""
    enrolled = select(Enrollment.course_id).where(Enrollment.user_id == user_id)
    return select(Course.id).where(or_(Course.instructor_id == user_id, Course.id.in_(enrolled)))


def get_course(db: Session, course_id) -> Course:
    course = db.get(Course, course_id)
    if course is None:
        raise HTTPException(status_code=404, detail="Course not found")
    return course


def require_course_membership(db: Session, course_id, user: User) -> Course:
    course = get_course(db, course_id)
    if course.instructor_id != user.id and db.query(Enrollment).filter(
        Enrollment.course_id == course_id, Enrollment.user_id == user.id,
    ).first() is None:
        raise HTTPException(status_code=403, detail="Course enrolment is required")
    return course


def create_course(db: Session, data: CourseCreate, instructor: User) -> Course:
    if instructor.role.name not in {"LECTURER", "ADMIN"}:
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    course = Course(**data.model_dump(), instructor_id=instructor.id)
    db.add(course)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if db.query(Course).filter(Course.code == data.code).first():
            raise HTTPException(status_code=409, detail="Course code already exists")
        raise
    db.refresh(course)
    return course


def can_manage(course: Course, user: User) -> bool:
    return course.instructor_id == user.id or user.role.name == "ADMIN"


def require_management(db: Session, course_id, user: User) -> Course:
    course = get_course(db, course_id)
    if not can_manage(course, user):
        raise HTTPException(status_code=403, detail="Only the course instructor can manage this course")
    return course


def update_course(db: Session, course_id, data: CourseUpdate, user: User) -> Course:
    course = require_management(db, course_id, user)
    changes = data.model_dump(exclude_unset=True)
    if "title" in changes:
        if not changes["title"]:
            raise HTTPException(status_code=422, detail="A course needs a title")
        course.title = changes["title"]
    if "description" in changes:
        course.description = changes["description"] or None
    if changes.get("instructor_id") is not None and changes["instructor_id"] != course.instructor_id:
        if user.role.name != "ADMIN":
            raise HTTPException(status_code=403, detail="Only an admin can hand a course to another instructor")
        instructor = db.get(User, changes["instructor_id"])
        if instructor is None or not instructor.is_active or instructor.role.name not in {"LECTURER", "ADMIN"}:
            raise HTTPException(status_code=400, detail="The new instructor must be an active lecturer or admin")
        # Instructors reach their course as its instructor, not as an enrolled student.
        db.query(Enrollment).filter(Enrollment.course_id == course.id, Enrollment.user_id == instructor.id).delete()
        course.instructor_id = instructor.id
    db.commit()
    db.refresh(course)
    return course


def rotate_join_code(db: Session, course_id, user: User) -> Course:
    course = require_management(db, course_id, user)
    course.join_code = new_join_code()
    db.commit()
    db.refresh(course)
    return course


def roster(db: Session, course_id, user: User):
    require_management(db, course_id, user)
    return db.query(Enrollment, User).join(User, User.id == Enrollment.user_id).filter(
        Enrollment.course_id == course_id,
    ).order_by(User.full_name, User.id).all()


def remove_student(db: Session, course_id, student_id, user: User):
    require_management(db, course_id, user)
    enrollment = db.query(Enrollment).filter(Enrollment.course_id == course_id, Enrollment.user_id == student_id).first()
    if enrollment:
        db.delete(enrollment)
        db.commit()


def enroll(db: Session, course_id, student: User, join_code: str) -> Enrollment:
    if student.role.name != "STUDENT":
        raise HTTPException(status_code=403, detail="Only students can self-enrol")
    course = get_course(db, course_id)
    existing = db.query(Enrollment).filter(Enrollment.course_id == course_id, Enrollment.user_id == student.id).first()
    if existing:
        return existing
    if not hmac.compare_digest(join_code.encode(), course.join_code.encode()):
        raise HTTPException(status_code=403, detail="Invalid course join code")
    enrollment = Enrollment(course_id=course_id, user_id=student.id)
    db.add(enrollment)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.query(Enrollment).filter(Enrollment.course_id == course_id, Enrollment.user_id == student.id).first()
        if existing:
            return existing
        raise
    db.refresh(enrollment)
    return enrollment


def unenroll(db: Session, course_id, student: User):
    get_course(db, course_id)
    enrollment = db.query(Enrollment).filter(Enrollment.course_id == course_id, Enrollment.user_id == student.id).first()
    if enrollment:
        db.delete(enrollment)
        db.commit()
