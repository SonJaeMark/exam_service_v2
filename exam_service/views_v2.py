import csv
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import transaction
from django.http import HttpResponse
from django.utils import timezone
from rest_framework.decorators import api_view
from rest_framework.response import Response

from .grading import check_attempt, passing_percent, recalc_attempt
from .models import Answer, Attempt, QuestionResult
from .views import (
    ALL_ROLES,
    CHOICE_TYPES,
    INSTRUCTOR_ROLES,
    error,
    exam_for_instructor_or_admin,
    iso,
    my_ids,
)

# ---------------------------------------------------------------- helpers


def time_used(attempt):
    full = attempt.exam.duration * 60
    used = full - attempt.time_remaining
    if used <= 0 and attempt.submitted_at:  # client never reported its clock
        used = int((attempt.submitted_at - attempt.started_at).total_seconds())
    return max(0, min(used, full))


def label(attempt):
    """PASSED / FAILED / PENDING_REVIEW / UNGRADED"""
    if attempt.grading_status == Attempt.GradingStatus.GRADED:
        return "PASSED" if attempt.passed else "FAILED"
    return attempt.grading_status


def summary(attempt, reveal=True):
    data = {
        "attemptId": attempt.attempt_id,
        "examId": attempt.exam_id,
        "examTitle": attempt.exam.title,
        "studentId": attempt.student_id,
        "studentName": attempt.student_name or None,
        "gradingStatus": attempt.grading_status,
        "passingPercent": passing_percent(attempt.exam),
        "submittedAt": iso(attempt.submitted_at),
        "timeUsedSeconds": time_used(attempt),
        "score": None,
        "totalPoints": None,
        "percentage": None,
        "passed": None,
    }
    if reveal:
        data.update(
            score=float(attempt.score),
            totalPoints=float(attempt.total_points),
            percentage=attempt.percentage,
            passed=attempt.passed,
        )
    return data


def breakdown(attempt, show_key):
    answers = {
        a.question_id: a for a in attempt.answers.select_related("selected_choice")
    }
    results = {r.question_id: r for r in attempt.question_results.all()}
    items = []
    for q in attempt.exam.questions.prefetch_related("choices"):
        r, a = results.get(q.question_id), answers.get(q.question_id)
        item = {
            "questionId": q.question_id,
            "orderNumber": q.order_number,
            "questionText": q.question_text,
            "questionType": q.question_type,
            "pointsPossible": float(q.points),
            "pointsEarned": float(r.points_earned) if r else 0.0,
            "isCorrect": r.is_correct if r else False,
            "status": r.status if r else None,
            "feedback": r.feedback if r else "",
        }
        if q.question_type in CHOICE_TYPES:
            item["studentAnswer"] = (
                a.selected_choice.choice_text if a and a.selected_choice else None
            )
            if show_key:
                item["correctAnswer"] = next(
                    (c.choice_text for c in q.choices.all() if c.is_correct), None
                )
        else:
            item["studentAnswer"] = (a.answer_text or None) if a else None
            if show_key and q.question_type == "IDENTIFICATION":
                item["correctAnswer"] = q.correct_answer
        items.append(item)
    return items


def points_value(value):
    """0 to 9999.99 (2 decimals) or None."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    if not number.is_finite() or number < 0 or number >= 10000:
        return None
    return number.quantize(Decimal("0.01"))


def get_attempt_for_staff(request, attempt_id, lock=False):
    """Returns (attempt, error_response)."""
    query = Attempt.objects.select_related("exam")
    if lock:
        query = query.select_for_update()
    attempt = query.filter(attempt_id=attempt_id).first()
    if attempt is None:
        return None, error("Attempt not found", 404)
    if request.user_role != "ADMIN" and attempt.exam.instructor_id not in my_ids(
        request
    ):
        return None, error("Forbidden", 403)
    return attempt, None


# ------------------------------------------------------ 1. CHECKING


@api_view(["POST"])
def check(request, attempt_id):
    """(Re)check a submitted attempt. Manual grades are kept."""
    if request.user_role not in INSTRUCTOR_ROLES:
        return error("Forbidden", 403)
    with transaction.atomic():
        attempt, failure = get_attempt_for_staff(request, attempt_id, lock=True)
        if failure:
            return failure
        if attempt.status != Attempt.Status.SUBMITTED:
            return error("Attempt is not submitted yet", 409)
        check_attempt(attempt)
    return Response(summary(attempt))


@api_view(["GET"])
def reviews(request):
    """Questions waiting for a human (pending) or already graded by hand (reviewed)."""
    if request.user_role not in INSTRUCTOR_ROLES:
        return error("Forbidden", 403)

    status_map = {
        "pending": QuestionResult.Status.NEEDS_REVIEW,
        "reviewed": QuestionResult.Status.MANUALLY_GRADED,
    }
    status_value = request.query_params.get("status", "pending")
    if status_value not in status_map:
        return error("status must be 'pending' or 'reviewed'", 400)

    queryset = QuestionResult.objects.filter(
        status=status_map[status_value], attempt__status=Attempt.Status.SUBMITTED
    ).select_related("attempt", "question")
    if request.user_role == "INSTRUCTOR":
        queryset = queryset.filter(attempt__exam__instructor_id__in=my_ids(request))
    exam_id = request.query_params.get("exam_id")
    if exam_id:
        queryset = queryset.filter(attempt__exam_id=exam_id)

    rows = list(queryset.order_by("attempt__submitted_at", "question__order_number"))
    answers = {
        (a.attempt_id, a.question_id): a
        for a in Answer.objects.filter(attempt_id__in={r.attempt_id for r in rows})
    }
    results = []
    for r in rows:
        a = answers.get((r.attempt_id, r.question_id))
        results.append(
            {
                "attemptId": r.attempt_id,
                "examId": r.attempt.exam_id,
                "studentId": r.attempt.student_id,
                "questionId": r.question_id,
                "studentName": r.attempt.student_name or None,  # NEW
                "questionText": r.question.question_text,
                "questionType": r.question.question_type,
                "studentAnswer": (a.answer_text or None) if a else None,
                "pointsPossible": float(r.points_possible),
                "pointsEarned": float(r.points_earned),
                "feedback": r.feedback,
            }
        )
    return Response({"count": len(results), "results": results})


@api_view(["PATCH"])
def manual_grade(request, attempt_id, question_id):
    if request.user_role not in INSTRUCTOR_ROLES:
        return error("Forbidden", 403)

    data = request.data
    if not isinstance(data, dict):
        return error("Body must be a JSON object", 400)
    earned = points_value(data.get("points_earned"))
    if earned is None:
        return error("points_earned must be a number between 0 and 9999.99", 400)
    feedback = data.get("feedback", None)
    if feedback is not None and not isinstance(feedback, str):
        return error("feedback must be text", 400)

    with transaction.atomic():
        attempt, failure = get_attempt_for_staff(request, attempt_id, lock=True)
        if failure:
            return failure
        if attempt.status != Attempt.Status.SUBMITTED:
            return error("Attempt is not submitted yet", 409)
        qr = attempt.question_results.filter(question_id=question_id).first()
        if qr is None:
            return error("Question result not found (run /check first?)", 404)
        if earned > qr.points_possible:
            return error(f"points_earned cannot be more than {qr.points_possible}", 400)

        qr.points_earned = earned
        qr.is_correct = earned >= qr.points_possible
        qr.status = QuestionResult.Status.MANUALLY_GRADED
        qr.graded_by = request.user_code
        qr.graded_at = timezone.now()
        if feedback is not None:
            qr.feedback = feedback
        qr.save()
        recalc_attempt(attempt)

    return Response(
        {
            "questionId": qr.question_id,
            "pointsEarned": float(qr.points_earned),
            "status": qr.status,
            "gradingStatus": attempt.grading_status,
            "score": float(attempt.score),
            "totalPoints": float(attempt.total_points),
            "percentage": attempt.percentage,
            "passed": attempt.passed,
        }
    )


# ------------------------------------------------------ 2. STUDENT SIDE


@api_view(["GET"])
def attempt_result(request, attempt_id):
    """Score + checked exam. Student: own attempt, only once fully graded."""
    if request.user_role not in ALL_ROLES:
        return error("Forbidden", 403)

    attempt = (
        Attempt.objects.select_related("exam").filter(attempt_id=attempt_id).first()
    )
    if attempt is None:
        return error("Attempt not found", 404)

    is_student = request.user_role == "STUDENT"
    if is_student and attempt.student_id not in my_ids(request):
        return error("Attempt not found", 404)
    if request.user_role == "INSTRUCTOR" and attempt.exam.instructor_id not in my_ids(
        request
    ):
        return error("Forbidden", 403)
    if attempt.status != Attempt.Status.SUBMITTED:
        return error("Attempt is not submitted yet", 409)

    if is_student and attempt.grading_status != Attempt.GradingStatus.GRADED:
        data = summary(attempt, reveal=False)
        data["message"] = "Your examination is still being checked."
        data["breakdown"] = []
        return Response(data)

    show_key = (not is_student) or settings.SHOW_CORRECT_ANSWERS_TO_STUDENTS
    data = summary(attempt)
    data["breakdown"] = breakdown(attempt, show_key)
    return Response(data)


@api_view(["GET"])
def my_results(request):
    if request.user_role != "STUDENT":
        return error("Forbidden", 403)
    attempts = (
        Attempt.objects.select_related("exam")
        .filter(student_id__in=my_ids(request), status=Attempt.Status.SUBMITTED)
        .order_by("-submitted_at")
    )
    results = [
        summary(a, reveal=a.grading_status == Attempt.GradingStatus.GRADED)
        for a in attempts
    ]
    return Response({"count": len(results), "results": results})


# ------------------------------------------------------ 3. INSTRUCTOR SIDE


@api_view(["GET"])
def exam_results(request, exam_id):
    if request.user_role not in INSTRUCTOR_ROLES:
        return error("Forbidden", 403)
    exam, failure = exam_for_instructor_or_admin(request, exam_id)
    if failure:
        return failure

    attempts = list(
        Attempt.objects.select_related("exam")
        .filter(exam=exam, status=Attempt.Status.SUBMITTED)
        .order_by("student_id")
    )
    graded = [a for a in attempts if a.grading_status == Attempt.GradingStatus.GRADED]
    scores = [float(a.score) for a in graded]
    analytics = {
        "totalSubmissions": len(attempts),
        "gradedCount": len(graded),
        "pendingReviewCount": sum(
            a.grading_status != Attempt.GradingStatus.GRADED for a in attempts
        ),
        "passedCount": sum(bool(a.passed) for a in graded),
        "failedCount": sum(a.passed is False for a in graded),
        "averageScore": round(sum(scores) / len(scores), 2) if scores else None,
        "highestScore": max(scores) if scores else None,
        "lowestScore": min(scores) if scores else None,
    }

    wanted = (request.query_params.get("status") or "").upper()
    if wanted:
        if wanted not in {"PASSED", "FAILED", "PENDING_REVIEW", "UNGRADED"}:
            return error(
                "status must be PASSED, FAILED, PENDING_REVIEW or UNGRADED", 400
            )
        attempts = [a for a in attempts if label(a) == wanted]

    rows = []
    for a in attempts:
        row = summary(a)
        row["studentName"] = a.student_name or None  # add
        row["studentEmail"] = a.student_email or None  # add
        row["result"] = label(a)
        rows.append(row)
    return Response(
        {
            "examId": exam.exam_id,
            "examTitle": exam.title,
            "passingPercent": passing_percent(exam),
            "analytics": analytics,
            "results": rows,
        }
    )


@api_view(["GET"])
def export_results(request, exam_id):
    if request.user_role not in INSTRUCTOR_ROLES:
        return error("Forbidden", 403)
    exam, failure = exam_for_instructor_or_admin(request, exam_id)
    if failure:
        return failure

    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = (
        f'attachment; filename="{exam.exam_id}_results.csv"'
    )
    writer = csv.writer(response)
    writer.writerow(
        [
            "student_id",
            "student_name",  # NEW
            "score",
            "total_points",
            "percentage",
            "result",
            "time_used_sec",
            "submitted_at",
        ]
    )
    attempts = (
        Attempt.objects.select_related("exam")
        .filter(exam=exam, status=Attempt.Status.SUBMITTED)
        .order_by("student_id")
    )
    for a in attempts:
        writer.writerow(
            [
                a.student_id,
                a.score,
                a.total_points,
                a.percentage,
                label(a),
                time_used(a),
                iso(a.submitted_at),
            ]
        )
    return response
