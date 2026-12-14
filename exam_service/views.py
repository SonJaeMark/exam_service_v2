from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.http import require_GET
from rest_framework.decorators import api_view
from rest_framework.response import Response

from .grading import check_attempt
from .models import Answer, Attempt, Choice, Exam, Question

INSTRUCTOR_ROLES = {"INSTRUCTOR", "ADMIN"}
ALL_ROLES = INSTRUCTOR_ROLES | {"STUDENT"}
CHOICE_TYPES = {Question.Type.MULTIPLE_CHOICE, Question.Type.TRUE_FALSE}


@require_GET
def health_check(request):
    return JsonResponse(
        {
            "status": "UP",
            "service": "exam_service",
            "timestamp": timezone.now().strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
        status=200,
    )


# ---------------------------------------------------------------- helpers


def error(message, code):
    return Response({"error": message}, status=code)


def iso(dt):
    return dt.isoformat().replace("+00:00", "Z") if dt else None


def my_ids(request):
    ids = {request.user_id, request.user_code}
    if getattr(request, "student_id", None):
        ids.add(str(request.student_id))
    return ids


def student_name_from_request(request):
    """The student's full name from their verified JWT (`fullName` claim), or "".

    Only a student's own token is trusted for this; staff-started sessions have no
    name. A missing or non-text claim just means "unknown".
    """
    if request.user_role != "STUDENT":
        return ""
    claim = (getattr(request, "auth_claims", None) or {}).get("fullName")
    if not isinstance(claim, str):
        return ""
    return " ".join(claim.split())[:255]


def clean_int(value, minimum=0):
    """int >= minimum or None (bools and floats with decimals are rejected)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        value = int(value)
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if not isinstance(value, int) or value < minimum:
        return None
    return value


def clean_points(value):
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    if not number.is_finite() or number <= 0 or number >= 10000:
        return None
    return number.quantize(Decimal("0.01"))


def clean_datetime(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = parse_datetime(value)
    except ValueError:
        return None
    if parsed is None or parsed.tzinfo is None:
        return None
    return parsed


def exam_for_instructor_or_admin(request, exam_id):
    """Returns (exam, error_response)."""
    exam = Exam.objects.filter(exam_id=exam_id).first()
    if exam is None:
        return None, error("Exam not found", 404)
    if request.user_role != "ADMIN" and exam.instructor_id not in my_ids(request):
        return None, error("Forbidden", 403)
    return exam, None


# -------------------------------------------------------------- endpoints


@api_view(["GET", "POST"])
def exams(request):
    if request.method == "POST":
        return create_exam(request)
    return list_exams(request)


def create_exam(request):
    if request.user_role not in INSTRUCTOR_ROLES:
        return error("Forbidden", 403)
    data = request.data
    if not isinstance(data, dict):
        return error("Body must be a JSON object", 400)

    title = data.get("title")
    if not isinstance(title, str) or not title.strip() or len(title) > 255:
        return error("title is required (max 255 chars)", 400)

    for field in ("description", "instruction"):
        if not isinstance(data.get(field, ""), str):
            return error(f"{field} must be text", 400)

    ints = {}
    for field, required, minimum in (
        ("term", False, 1),
        ("year", False, 1),
        ("duration", True, 1),
        ("passingScore", False, 0),
        ("item", False, 1),
    ):
        raw = data.get(field)
        if raw is None:
            if required:
                return error(f"{field} is required", 400)
            ints[field] = None
            continue
        value = clean_int(raw, minimum)
        if value is None:
            return error(f"{field} must be an integer >= {minimum}", 400)
        ints[field] = value

    times = {}
    for field in ("startTime", "endTime"):
        raw = data.get(field)
        if raw is None:
            times[field] = None
            continue
        value = clean_datetime(raw)
        if value is None:
            return error(f"{field} must be an ISO 8601 datetime with timezone", 400)
        times[field] = value
    if (
        times["startTime"]
        and times["endTime"]
        and times["endTime"] <= times["startTime"]
    ):
        return error("endTime must be after startTime", 400)

    status_value = str(data.get("status") or Exam.Status.PENDING).upper()
    if status_value not in Exam.Status.values:
        return error(f"status must be one of {Exam.Status.values}", 400)

    lists = {}
    for field in ("block", "yearLevel", "specificStudentId"):
        raw = data.get(field, [])
        if not isinstance(raw, list):
            return error(f"{field} must be a list", 400)
        lists[field] = raw

    # Instructors always own their own exams; admins may assign any instructor.
    instructor_id = data.get("instructorId")
    if request.user_role == "INSTRUCTOR":
        if instructor_id not in (None, "", request.user_code, request.user_id):
            return error("instructorId must be your own user id", 403)
        instructor_id = request.user_code
    elif not isinstance(instructor_id, str) or not instructor_id.strip():
        instructor_id = request.user_code
    instructor_id = instructor_id.strip()[:64]

    exam = Exam.objects.create(
        title=title.strip(),
        description=data.get("description", ""),
        instruction=data.get("instruction", ""),
        term=ints["term"],
        year=ints["year"],
        duration=ints["duration"],
        passing_score=ints["passingScore"],
        item=ints["item"],
        start_time=times["startTime"],
        end_time=times["endTime"],
        instructor_id=instructor_id,
        status=status_value,
        block=lists["block"],
        year_level=lists["yearLevel"],
        specific_student_ids=lists["specificStudentId"],
    )
    return Response(
        {
            "examId": exam.exam_id,
            "title": exam.title,
            "createdAt": iso(exam.created_at),
            "status": exam.status,
        },
        status=201,
    )


def list_exams(request):
    if request.user_role not in ALL_ROLES:
        return error("Forbidden", 403)

    queryset = Exam.objects.all()
    if request.user_role == "INSTRUCTOR":
        queryset = queryset.filter(instructor_id__in=my_ids(request))
    elif request.user_role == "STUDENT":
        student_id = getattr(request, "student_id", None)
        queryset = [
            e
            for e in queryset.exclude(status=Exam.Status.PENDING)
            if is_assigned(e, student_id)
        ]

    # Students also get their own attempt status per exam.
    attempts = {}
    if request.user_role == "STUDENT":
        for a in Attempt.objects.filter(
            exam_id__in=[e.exam_id for e in queryset],
            student_id__in=my_ids(request),
        ):
            # If there are two rows for one exam, keep the submitted one.
            if a.exam_id not in attempts or a.status == Attempt.Status.SUBMITTED:
                attempts[a.exam_id] = a

    items = []
    for e in queryset:
        item = {
            "examId": e.exam_id,
            "title": e.title,
            "duration": e.duration,
            "startTime": iso(e.start_time),
            "endTime": iso(e.end_time),
        }
        if request.user_role == "STUDENT":
            attempt = attempts.get(e.exam_id)
            item["attemptId"] = attempt.attempt_id if attempt else None
            item["attemptStatus"] = attempt.status if attempt else None
        items.append(item)

    return Response(items)


@api_view(["GET", "POST"])
def questions(request, exam_id):
    if request.method == "POST":
        return add_question(request, exam_id)
    return list_questions(request, exam_id)


def list_questions(request, exam_id):
    if request.user_role not in ALL_ROLES:
        return error("Forbidden", 403)

    is_student = request.user_role == "STUDENT"
    attempt = None

    if is_student:
        exam = Exam.objects.filter(exam_id=exam_id).first()
        if (
            exam is None
            or exam.status == Exam.Status.PENDING
            or not is_assigned(exam, getattr(request, "student_id", None))
        ):
            return error("Exam not found", 404)
        attempt = Attempt.objects.filter(
            exam=exam, student_id__in=my_ids(request)
        ).first()
        if attempt is None or attempt.status != Attempt.Status.IN_PROGRESS:
            return error("Start the exam before viewing its questions", 403)
    else:
        exam, failure = exam_for_instructor_or_admin(request, exam_id)
        if failure:
            return failure

    items = []
    for q in exam.questions.prefetch_related("choices"):
        item = {
            "questionId": q.question_id,
            "orderNumber": q.order_number,
            "questionText": q.question_text,
            "questionType": q.question_type,
            "points": float(q.points),
        }
        if q.question_type in CHOICE_TYPES:
            # Choices have no order field. Sort by id so the order is stable
            # between reloads, and put "True" before "False" for TRUE_FALSE.
            choices = sorted(
                q.choices.all(),
                key=lambda c: (c.choice_text.strip().lower() != "true", c.choice_id),
            )
            item["choices"] = [
                {"choiceId": c.choice_id, "choiceText": c.choice_text}
                | ({} if is_student else {"isCorrect": c.is_correct})
                for c in choices
            ]
        if not is_student and q.question_type == Question.Type.IDENTIFICATION:
            item["correctAnswer"] = q.correct_answer
        items.append(item)

    return Response(
        {
            "examId": exam.exam_id,
            "title": exam.title,
            "instruction": exam.instruction,
            "duration": exam.duration,
            "attemptId": attempt.attempt_id if attempt else None,
            "timeRemaining": attempt.time_remaining if attempt else None,
            "questions": items,
        }
    )


# @api_view(["POST"])
def add_question(request, exam_id):
    if request.user_role not in INSTRUCTOR_ROLES:
        return error("Forbidden", 403)
    exam, failure = exam_for_instructor_or_admin(request, exam_id)
    if failure:
        return failure

    data = request.data
    if not isinstance(data, dict):
        return error("Body must be a JSON object", 400)

    text = data.get("questionText")
    if not isinstance(text, str) or not text.strip():
        return error("questionText is required", 400)

    qtype = str(data.get("questionType", "")).upper()
    if qtype not in Question.Type.values:
        return error(f"questionType must be one of {Question.Type.values}", 400)

    order = data.get("orderNumber")
    if order is None:
        last = exam.questions.order_by("-order_number").first()
        order = (last.order_number + 1) if last else 1
    else:
        order = clean_int(order, 1)
        if order is None:
            return error("orderNumber must be an integer >= 1", 400)

    points = Decimal("1.00")
    if data.get("points") is not None:
        points = clean_points(data["points"])
        if points is None:
            return error("points must be a number greater than 0", 400)

    raw_choices = data.get("choices") or []
    if not isinstance(raw_choices, list):
        return error("choices must be a list", 400)

    correct_answer = data.get("correctAnswer") or ""
    choices = []

    if qtype in CHOICE_TYPES:
        if len(raw_choices) < 2:
            return error("At least 2 choices are required", 400)
        seen = set()
        for c in raw_choices:
            if (
                not isinstance(c, dict)
                or not isinstance(c.get("choiceText"), str)
                or not c["choiceText"].strip()
                or not isinstance(c.get("isCorrect"), bool)
            ):
                return error(
                    "Each choice needs choiceText (text) and isCorrect (true/false)",
                    400,
                )
            choice_id = c.get("choiceId")
            if choice_id is not None and (
                not isinstance(choice_id, str)
                or not choice_id.strip()
                or len(choice_id) > 32
                or choice_id in seen
            ):
                return error("choiceId must be a unique string (max 32 chars)", 400)
            if choice_id:
                seen.add(choice_id)
            choices.append(c)
        if sum(c["isCorrect"] for c in choices) != 1:
            return error("Exactly one choice must have isCorrect = true", 400)
        if seen and Choice.objects.filter(choice_id__in=seen).exists():
            return error("A choiceId already exists", 409)
    else:
        if raw_choices:
            return error(f"{qtype} questions cannot have choices", 400)
        if qtype == Question.Type.IDENTIFICATION and (
            not isinstance(correct_answer, str) or not correct_answer.strip()
        ):
            return error("correctAnswer is required for IDENTIFICATION", 400)
        if qtype == Question.Type.ESSAY:
            correct_answer = ""

    try:
        with transaction.atomic():
            question = Question.objects.create(
                exam=exam,
                question_text=text.strip(),
                question_type=qtype,
                order_number=order,
                points=points,
                correct_answer=correct_answer.strip(),
            )
            for c in choices:
                kwargs = {"choice_id": c["choiceId"]} if c.get("choiceId") else {}
                Choice.objects.create(
                    question=question,
                    choice_text=c["choiceText"].strip(),
                    is_correct=c["isCorrect"],
                    **kwargs,
                )
    except IntegrityError:
        return error("orderNumber or choiceId already exists for this exam", 409)

    return Response(
        {
            "questionId": question.question_id,
            "examId": exam.exam_id,
            "orderNumber": question.order_number,
        },
        status=201,
    )


def attempt_json(attempt):
    return {
        "attemptId": attempt.attempt_id,
        "examId": attempt.exam_id,
        "startedAt": iso(attempt.started_at),
        "timeRemaining": attempt.time_remaining,
        "status": attempt.status,
    }


@api_view(["POST"])
def start_session(request, exam_id):
    if request.user_role not in ALL_ROLES:
        return error("Forbidden", 403)

    exam = Exam.objects.filter(exam_id=exam_id).first()
    if exam is None:
        return error("Exam not found", 404)

    data = request.data if isinstance(request.data, dict) else {}
    student_id = data.get("studentId")

    if request.user_role == "STUDENT":
        # Not assigned to this student, or not published yet: pretend it doesn't exist.
        if exam.status == Exam.Status.PENDING or not is_assigned(
            exam, getattr(request, "student_id", None)
        ):
            return error("Exam not found", 404)
        # Students can only start sessions for themselves.
        if student_id in (None, ""):
            student_id = request.user_code
        elif student_id not in my_ids(request):
            return error("Forbidden", 403)
    elif not isinstance(student_id, str) or not student_id.strip():
        return error("studentId is required", 400)
    student_id = str(student_id).strip()[:64]

    if settings.ENFORCE_EXAM_WINDOW:
        now = timezone.now()
        if exam.status in (Exam.Status.PENDING, Exam.Status.CLOSED):
            return error("Exam is not open", 403)
        if (exam.start_time and now < exam.start_time) or (
            exam.end_time and now > exam.end_time
        ):
            return error("Exam is outside its scheduled time window", 403)

    # Only a student's own JWT tells us their email and name; staff-started
    # sessions have neither.
    student_email = (
        (getattr(request, "user_email", None) or "").strip()
        if request.user_role == "STUDENT"
        else ""
    )

    student_name = (
        (getattr(request, "user_name", None) or "").strip()[:255]
        if request.user_role == "STUDENT"
        else ""
    )

    existing = Attempt.objects.filter(exam=exam, student_id=student_id).first()
    if existing:
        if existing.status == Attempt.Status.SUBMITTED:
            return error("This exam was already submitted", 409)
        # Fill in fields for attempts created before they existed.
        updates = []
        if student_email and not existing.student_email:
            existing.student_email = student_email
            updates.append("student_email")
        if student_name and not existing.student_name:
            existing.student_name = student_name
            updates.append("student_name")
        if updates:
            existing.save(update_fields=updates)
        return Response(attempt_json(existing), status=200)  # resume

    try:
        with transaction.atomic():
            attempt = Attempt.objects.create(
                exam=exam,
                student_id=student_id,
                student_email=student_email,
                student_name=student_name,  # NEW
                time_remaining=exam.duration * 60,
            )
    except IntegrityError:  # double click / two devices at once
        attempt = Attempt.objects.get(exam=exam, student_id=student_id)
        return Response(attempt_json(attempt), status=200)

    return Response(attempt_json(attempt), status=201)


@api_view(["PATCH"])
def autosave(request, attempt_id):
    if request.user_role not in {"STUDENT", "ADMIN"}:
        return error("Forbidden", 403)

    data = request.data
    if not isinstance(data, dict):
        return error("Body must be a JSON object", 400)

    answers = data.get("answers", [])
    if not isinstance(answers, list):
        return error("answers must be a list", 400)

    parsed = {}
    for a in answers:
        if (
            not isinstance(a, dict)
            or not isinstance(a.get("questionId"), str)
            or a["questionId"] in parsed
        ):
            return error("Each answer needs a unique string questionId", 400)
        choice_id = a.get("selectedChoiceId")
        text = a.get("answerText", "")
        if choice_id is not None and not isinstance(choice_id, str):
            return error("selectedChoiceId must be a string", 400)
        if not isinstance(text, str):
            return error("answerText must be text", 400)
        parsed[a["questionId"]] = (choice_id, text)

    time_remaining = data.get("timeRemaining")
    if time_remaining is not None:
        time_remaining = clean_int(time_remaining, 0)
        if time_remaining is None:
            return error("timeRemaining must be an integer >= 0 (seconds)", 400)

    with transaction.atomic():
        attempt = (
            Attempt.objects.select_for_update()
            .select_related("exam")
            .filter(attempt_id=attempt_id)
            .first()
        )
        # 404 (not 403) so students can't discover other students' attempts.
        if attempt is None or (
            request.user_role == "STUDENT" and attempt.student_id not in my_ids(request)
        ):
            return error("Attempt not found", 404)
        if attempt.status != Attempt.Status.IN_PROGRESS:
            return error(f"Attempt is {attempt.status}; cannot autosave", 409)

        # The clock can only count down.
        if time_remaining is not None and time_remaining > attempt.time_remaining:
            return error("timeRemaining cannot increase", 400)

        questions = {
            q.question_id: q
            for q in Question.objects.filter(
                exam=attempt.exam, question_id__in=parsed.keys()
            )
        }
        unknown = sorted(set(parsed) - set(questions))
        if unknown:
            return error(f"Unknown questionId for this exam: {unknown}", 400)

        wanted = {c for c, _ in parsed.values() if c}
        choices = {
            c.choice_id: c
            for c in Choice.objects.filter(
                choice_id__in=wanted, question__exam=attempt.exam
            )
        }
        for qid, (choice_id, _) in parsed.items():
            if choice_id and (
                choice_id not in choices or choices[choice_id].question_id != qid
            ):
                return error(f"selectedChoiceId does not belong to {qid}", 400)

        for qid, (choice_id, text) in parsed.items():
            Answer.objects.update_or_create(
                attempt=attempt,
                question=questions[qid],
                defaults={
                    "selected_choice": choices.get(choice_id) if choice_id else None,
                    "answer_text": text,
                },
            )

        if time_remaining is not None:
            attempt.time_remaining = time_remaining
        attempt.last_saved_at = timezone.now()
        attempt.save(update_fields=["time_remaining", "last_saved_at"])

    return Response(
        {
            "attemptId": attempt.attempt_id,
            "savedAt": iso(attempt.last_saved_at),
            "status": attempt.status,
        }
    )


# ------------------------------------------------- submit / session detail


def parse_answers(data):
    """Validate the 'answers' list of a request body.

    Returns (parsed, error_response) where
    parsed = {question_id: (selected_choice_id or None, answer_text)}.
    """
    answers = data.get("answers", [])
    if not isinstance(answers, list):
        return None, error("answers must be a list", 400)

    parsed = {}
    for a in answers:
        if (
            not isinstance(a, dict)
            or not isinstance(a.get("questionId"), str)
            or a["questionId"] in parsed
        ):
            return None, error("Each answer needs a unique string questionId", 400)
        choice_id = a.get("selectedChoiceId")
        text = a.get("answerText", "")
        if choice_id is not None and not isinstance(choice_id, str):
            return None, error("selectedChoiceId must be a string", 400)
        if not isinstance(text, str):
            return None, error("answerText must be text", 400)
        parsed[a["questionId"]] = (choice_id, text)
    return parsed, None


def save_answers(attempt, parsed):
    """Validate answers against the attempt's exam, then save them.
    Returns an error response, or None on success. Call inside transaction.atomic()."""
    if not parsed:
        return None

    questions = {
        q.question_id: q
        for q in Question.objects.filter(
            exam=attempt.exam, question_id__in=parsed.keys()
        )
    }
    unknown = sorted(set(parsed) - set(questions))
    if unknown:
        return error(f"Unknown questionId for this exam: {unknown}", 400)

    wanted = {c for c, _ in parsed.values() if c}
    choices = {
        c.choice_id: c
        for c in Choice.objects.filter(
            choice_id__in=wanted, question__exam=attempt.exam
        )
    }
    for qid, (choice_id, _) in parsed.items():
        if choice_id and (
            choice_id not in choices or choices[choice_id].question_id != qid
        ):
            return error(f"selectedChoiceId does not belong to {qid}", 400)

    for qid, (choice_id, text) in parsed.items():
        Answer.objects.update_or_create(
            attempt=attempt,
            question=questions[qid],
            defaults={
                "selected_choice": choices.get(choice_id) if choice_id else None,
                "answer_text": text,
            },
        )
    return None


@api_view(["POST"])
def submit_session(request, attempt_id):
    """Student finishes the exam. Body is optional: you may send the final
    answers (and timeRemaining) and they are saved before the attempt is locked."""
    if request.user_role not in {"STUDENT", "ADMIN"}:
        return error("Forbidden", 403)

    data = request.data
    if not isinstance(data, dict):
        return error("Body must be a JSON object", 400)

    parsed, failure = parse_answers(data)
    if failure:
        return failure

    time_remaining = data.get("timeRemaining")
    if time_remaining is not None:
        time_remaining = clean_int(time_remaining, 0)
        if time_remaining is None:
            return error("timeRemaining must be an integer >= 0 (seconds)", 400)

    with transaction.atomic():
        attempt = (
            Attempt.objects.select_for_update()
            .select_related("exam")
            .filter(attempt_id=attempt_id)
            .first()
        )
        # 404 (not 403) so students can't discover other students' attempts.
        if attempt is None or (
            request.user_role == "STUDENT" and attempt.student_id not in my_ids(request)
        ):
            return error("Attempt not found", 404)
        if attempt.status == Attempt.Status.SUBMITTED:
            return error("This exam was already submitted", 409)
        if attempt.status != Attempt.Status.IN_PROGRESS:
            return error(f"Attempt is {attempt.status}; cannot submit", 409)

        if time_remaining is not None and time_remaining > attempt.time_remaining:
            return error("timeRemaining cannot increase", 400)

        failure = save_answers(attempt, parsed)
        if failure:
            return failure

        now = timezone.now()
        if time_remaining is not None:
            attempt.time_remaining = time_remaining
        attempt.status = Attempt.Status.SUBMITTED
        attempt.submitted_at = now
        attempt.last_saved_at = now
        attempt.save(
            update_fields=["status", "submitted_at", "last_saved_at", "time_remaining"]
        )
        check_attempt(attempt)

    return Response(
        {
            "attemptId": attempt.attempt_id,
            "submittedAt": iso(attempt.submitted_at),
            "status": attempt.status,
            "gradingStatus": attempt.grading_status,
        }
    )


@api_view(["GET"])
def get_session(request, attempt_id):
    """The student's saved answers for one attempt.
    Student: own attempt only. Instructor: only exams they own. Admin: any."""
    if request.user_role not in ALL_ROLES:
        return error("Forbidden", 403)

    attempt = (
        Attempt.objects.select_related("exam").filter(attempt_id=attempt_id).first()
    )
    if attempt is None:
        return error("Attempt not found", 404)

    if request.user_role == "STUDENT":
        if attempt.student_id not in my_ids(request):
            return error("Attempt not found", 404)
    elif request.user_role == "INSTRUCTOR":
        if attempt.exam.instructor_id not in my_ids(request):
            return error("Forbidden", 403)

    answers = attempt.answers.select_related("question", "selected_choice").order_by(
        "question__order_number"
    )

    return Response(
        {
            "attemptId": attempt.attempt_id,
            "examId": attempt.exam_id,
            "studentEmail": attempt.student_email or None,
            "status": attempt.status,
            "startedAt": iso(attempt.started_at),
            "submittedAt": iso(attempt.submitted_at),
            "timeRemaining": attempt.time_remaining,
            "answers": [
                {
                    "questionId": a.question_id,
                    "orderNumber": a.question.order_number,
                    "questionText": a.question.question_text,
                    "questionType": a.question.question_type,
                    "selectedChoiceId": a.selected_choice_id,
                    "selectedChoiceText": (
                        a.selected_choice.choice_text if a.selected_choice else None
                    ),
                    "answerText": a.answer_text,
                }
                for a in answers
            ],
        }
    )


def is_assigned(exam, student_id):
    if not student_id:
        return False
    return str(student_id) in {str(s) for s in exam.specific_student_ids}
