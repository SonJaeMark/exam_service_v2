import logging
import threading
import time

import requests
from django.conf import settings
from django.db import connection

from .models import Attempt, Question
from .service_auth import service_headers

log = logging.getLogger(__name__)

CHOICE_TYPES = {Question.Type.MULTIPLE_CHOICE, Question.Type.TRUE_FALSE}
RETRY_STATUSES = {502, 503, 504}


def build_payload(attempt):
    exam = attempt.exam
    saved = {a.question_id: a for a in attempt.answers.all()}
    exam_key, answers = [], []

    for q in exam.questions.prefetch_related("choices"):
        item = {
            "question_id": q.question_id,
            "type": q.question_type,
            "points": float(q.points),
        }
        if q.question_type in CHOICE_TYPES:
            item["correct_answer"] = next(
                (c.choice_id for c in q.choices.all() if c.is_correct), ""
            )
        elif q.question_type == Question.Type.IDENTIFICATION:
            item["correct_answer"] = q.correct_answer
        exam_key.append(item)

        a = saved.get(q.question_id)
        if a is None:
            continue
        value = a.selected_choice_id if q.question_type in CHOICE_TYPES else a.answer_text
        if value:
            answers.append({"question_id": q.question_id, "answer": value})

    full = exam.duration * 60
    elapsed = full - attempt.time_remaining
    if elapsed <= 0:  # the client never reported its clock: use the server clock
        elapsed = int((attempt.submitted_at - attempt.started_at).total_seconds())

    passing = (
        exam.passing_score
        if exam.passing_score is not None
        else settings.DEFAULT_PASSING_PERCENT
    )
    return {
        "attempt_id": attempt.attempt_id,
        "exam_id": exam.exam_id,
        "student_id": attempt.student_id,
        "answers": answers,
        "exam_key": exam_key,
        "meta": {
            "instructor_id": exam.instructor_id,
            "passing_percent": min(max(passing, 0), 100),
            "submitted_at": attempt.submitted_at.isoformat(),
            "time_accumulated_seconds": max(0, min(elapsed, full)),
        },
    }


def send_to_grading(attempt_id, attempts=4):
    """Returns (ok, message). Retries because Render free services may be asleep."""
    base = (settings.GRADING_SERVICE_URL or "").rstrip("/")
    if not base:
        return False, "GRADING_SERVICE_URL is not set"

    attempt = Attempt.objects.select_related("exam").filter(attempt_id=attempt_id).first()
    if attempt is None or attempt.status != Attempt.Status.SUBMITTED:
        return False, "Attempt not found or not submitted"

    payload = build_payload(attempt)
    if not payload["exam_key"]:
        return False, "Exam has no questions"

    message = ""
    for n in range(attempts):
        try:
            resp = requests.post(
                f"{base}/api/v1/grading/submit/",
                json=payload,
                headers=service_headers(),
                timeout=90,
            )
            if resp.status_code in (201, 409):  # 409 = already graded
                return True, f"HTTP {resp.status_code}"
            message = f"HTTP {resp.status_code}: {resp.text[:200]}"
            if resp.status_code not in RETRY_STATUSES:
                break
        except requests.RequestException as exc:
            message = str(exc)
        if n < attempts - 1:
            time.sleep(5 * (n + 1))

    log.error("Grading hand-off failed for %s: %s", attempt_id, message)
    return False, message


def send_to_grading_async(attempt_id):
    def run():
        try:
            send_to_grading(attempt_id)
        except Exception:
            log.exception("Grading hand-off crashed for %s", attempt_id)
        finally:
            connection.close()

    threading.Thread(target=run, daemon=True).start()