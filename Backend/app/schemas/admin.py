"""Platform-wide counts for administrators. Counts only: no filenames, content or personal data."""
from datetime import datetime
from pydantic import BaseModel


class AccountCounts(BaseModel):
    total: int
    suspended: int
    by_role: dict[str, int]


class MaterialCounts(BaseModel):
    total: int
    published: int
    recordings: int
    storage_bytes: int
    by_status: dict[str, int]


class ProcessingCounts(BaseModel):
    queued: int
    running: int
    failed_last_7_days: int
    oldest_queued_wait_seconds: int


class AdminOverview(BaseModel):
    generated_at: datetime
    accounts: AccountCounts
    courses: int
    enrolments: int
    materials: MaterialCounts
    processing: ProcessingCounts
