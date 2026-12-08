from decimal import Decimal

from django.conf import settings
from django.utils import timezone

from .models import Attempt, Question, QuestionResult

CHOICE_TYPES = {Question.Type.MULTIPLE_CHOICE, Question.Type.TRUE_FALSE}
ZERO = Decimal("0.00")


def _norm(value):
    return " ".join(str(value or "").split()).lower()


def passing_percent(exam):
    if exam.passing_score is not None:
        return min(max(exam.passing_score, 0), 100)
    return settings.DEFAULT_PASSING_PERCENT


def recalc_attempt(attempt):
    """Add up the question results and save the totals on the attempt."""
    rows = list(attempt.question_results.all())
    total = sum((r.points_possible for r in rows), ZERO)
    earned = sum((r.points_earned for r in rows), ZERO)
    pending = any(r.status == QuestionResult.Status.NEEDS_REVIEW for r in rows)
    percentage = float(round(earned * 100 / total, 2)) if total else 0.0

    attempt.score = earned
    attempt.total_points = total
    attempt.percentage = percentage
    attempt.grading_status = (
        Attempt.GradingStatus.PENDING_REVIEW
        if pending
        else Attempt.GradingStatus.GRADED
    )
    attempt.passed = None if pending else percentage >= passing_percent(attempt.exam)
    attempt.graded_at = None if pending else timezone.now()
    attempt.save(
        update_fields=[
            "score",
            "total_points",
            "percentage",
            "grading_status",
            "passed",
            "graded_at",
        ]
    )


def check_attempt(attempt):
    """Auto-check every question of a submitted attempt.
    Questions an instructor already graded by hand are left alone.
    Call inside transaction.atomic()."""
    answers = {
        a.question_id: a for a in attempt.answers.select_related("selected_choice")
    }
    kept = set(
        attempt.question_results.filter(
            status=QuestionResult.Status.MANUALLY_GRADED
        ).values_list("question_id", flat=True)
    )
    now = timezone.now()

    for q in attempt.exam.questions.all():
        if q.question_id in kept:
            continue
        a = answers.get(q.question_id)
        status = QuestionResult.Status.AUTO_GRADED

        if q.question_type in CHOICE_TYPES:
            correct = bool(a and a.selected_choice and a.selected_choice.is_correct)
        elif q.question_type == Question.Type.IDENTIFICATION:
            given = _norm(a.answer_text) if a else ""
            correct = bool(given) and given == _norm(q.correct_answer)
        else:  # ESSAY: a human decides (an empty essay is simply 0)
            correct = False
            if a and a.answer_text.strip():
                status = QuestionResult.Status.NEEDS_REVIEW

        auto = status == QuestionResult.Status.AUTO_GRADED
        QuestionResult.objects.update_or_create(
            attempt=attempt,
            question=q,
            defaults={
                "points_possible": q.points,
                "points_earned": q.points if correct else ZERO,
                "is_correct": correct,
                "status": status,
                "graded_by": "system" if auto else "",
                "graded_at": now if auto else None,
            },
        )

    recalc_attempt(attempt)
