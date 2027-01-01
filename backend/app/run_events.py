"""Persist real stage lifecycles; dashboard polling reads committed rows."""
from contextlib import contextmanager
from datetime import datetime, timezone
from time import monotonic

from .db import transaction


def now():
    return datetime.now(timezone.utc).isoformat()


class RunEvents:
    def __init__(self, database_path, submission_id):
        self.database_path = database_path
        self.submission_id = submission_id

    @contextmanager
    def stage(self, stage, message):
        with transaction(self.database_path) as conn:
            cursor = conn.execute(
                "INSERT INTO run_events(submission_id,stage,status,message,started_at) VALUES (?,?,'running',?,?) RETURNING id",
                (self.submission_id, stage, message, now()),
            )
            event_id = cursor.fetchone()["id"]
        start = monotonic()
        result = {"message": message}
        status = "completed"
        try:
            yield result
        except BaseException:
            status = "failed"
            result["message"] = "Stage failed; see the run status."
            raise
        finally:
            with transaction(self.database_path) as conn:
                conn.execute(
                    "UPDATE run_events SET status=?,message=?,completed_at=?,duration_ms=? WHERE id=?",
                    (("failed" if status == "failed" or result.get("status") == "failed" else "completed"), result["message"], now(), round((monotonic() - start) * 1000), event_id),
                )
