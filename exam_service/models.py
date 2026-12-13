import uuid
from decimal import Decimal

from django.db import models
from django.utils import timezone


def _new_id(prefix, length=6):
    return f"{prefix}_{uuid.uuid4().hex[:length]}"


def new_exam_id():
    return _new_id("exm")


def new_question_id():
    return _new_id("qst")


def new_choice_id():
    return _new_id("chc")


def new_attempt_id():
    return _new_id("att")


class Exam(models.Model):
    class Status(models.TextChoices):
        PENDING = "PENDING"
        ACTIVE = "ACTIVE"
        CLOSED = "CLOSED"

    exam_id = models.CharField(
        max_length=32, primary_key=True, default=new_exam_id, editable=False
    )
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True, default="")
    instruction = models.TextField(blank=True, default="")
    term = models.IntegerField(null=True, blank=True)
    year = models.IntegerField(null=True, blank=True)
    duration = models.IntegerField(help_text="Minutes")
    passing_score = models.IntegerField(null=True, blank=True)
    item = models.IntegerField(null=True, blank=True)
    start_time = models.DateTimeField(null=True, blank=True)
    end_time = models.DateTimeField(null=True, blank=True)
    instructor_id = models.CharField(max_length=64, db_index=True)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PENDING
    )
    block = models.JSONField(default=list)
    year_level = models.JSONField(default=list)
    specific_student_ids = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]  # noqa: RUF012

    def __str__(self):
        return f"{self.exam_id} {self.title}"


class Question(models.Model):
    class Type(models.TextChoices):
        MULTIPLE_CHOICE = "MULTIPLE_CHOICE"
        TRUE_FALSE = "TRUE_FALSE"
        IDENTIFICATION = "IDENTIFICATION"
        ESSAY = "ESSAY"

    question_id = models.CharField(
        max_length=32, primary_key=True, default=new_question_id, editable=False
    )
    exam = models.ForeignKey(Exam, on_delete=models.CASCADE, related_name="questions")
    question_text = models.TextField()
    question_type = models.CharField(max_length=20, choices=Type.choices)
    order_number = models.IntegerField()
    points = models.DecimalField(
        max_digits=6, decimal_places=2, default=Decimal("1.00")
    )
    # Only used by IDENTIFICATION questions (choices are used for the others).
    correct_answer = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["order_number"]  # noqa: RUF012
        constraints = [  # noqa: RUF012
            models.UniqueConstraint(
                fields=["exam", "order_number"], name="unique_order_per_exam"
            )
        ]


class Choice(models.Model):
    choice_id = models.CharField(max_length=32, primary_key=True, default=new_choice_id)
    question = models.ForeignKey(
        Question, on_delete=models.CASCADE, related_name="choices"
    )
    choice_text = models.TextField()
    is_correct = models.BooleanField(default=False)


class Attempt(models.Model):
    """A student's test session for one exam."""

    class Status(models.TextChoices):
        IN_PROGRESS = "IN_PROGRESS"
        PAUSED = "PAUSED"
        SUBMITTED = "SUBMITTED"

    class GradingStatus(models.TextChoices):
        UNGRADED = "UNGRADED"
        PENDING_REVIEW = "PENDING_REVIEW"
        GRADED = "GRADED"

    attempt_id = models.CharField(
        max_length=32, primary_key=True, default=new_attempt_id, editable=False
    )
    exam = models.ForeignKey(Exam, on_delete=models.CASCADE, related_name="attempts")
    student_id = models.CharField(max_length=64, db_index=True)
    student_email = models.EmailField(blank=True, default="")  # NEW
    student_name = models.CharField(max_length=255, blank=True, default="")
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.IN_PROGRESS
    )
    started_at = models.DateTimeField(default=timezone.now)
    time_remaining = models.IntegerField(help_text="Seconds")
    last_saved_at = models.DateTimeField(null=True, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)

    # --- checking / score ---
    grading_status = models.CharField(
        max_length=20, choices=GradingStatus.choices, default=GradingStatus.UNGRADED
    )
    score = models.DecimalField(max_digits=8, decimal_places=2, default=Decimal("0.00"))
    total_points = models.DecimalField(
        max_digits=8, decimal_places=2, default=Decimal("0.00")
    )
    percentage = models.FloatField(default=0)
    passed = models.BooleanField(null=True, blank=True)
    graded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [  # noqa: RUF012
            models.UniqueConstraint(
                fields=["exam", "student_id"], name="one_attempt_per_student_per_exam"
            )
        ]


class Answer(models.Model):
    attempt = models.ForeignKey(
        Attempt, on_delete=models.CASCADE, related_name="answers"
    )
    question = models.ForeignKey(Question, on_delete=models.CASCADE, related_name="+")
    selected_choice = models.ForeignKey(
        Choice, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    answer_text = models.TextField(blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [  # noqa: RUF012
            models.UniqueConstraint(
                fields=["attempt", "question"], name="one_answer_per_question"
            )
        ]


class QuestionResult(models.Model):
    """The checked score of one question inside one attempt."""

    class Status(models.TextChoices):
        AUTO_GRADED = "AUTO_GRADED"
        NEEDS_REVIEW = "NEEDS_REVIEW"
        MANUALLY_GRADED = "MANUALLY_GRADED"

    attempt = models.ForeignKey(
        Attempt, on_delete=models.CASCADE, related_name="question_results"
    )
    question = models.ForeignKey(Question, on_delete=models.CASCADE, related_name="+")
    points_possible = models.DecimalField(max_digits=6, decimal_places=2)
    points_earned = models.DecimalField(
        max_digits=6, decimal_places=2, default=Decimal("0.00")
    )
    is_correct = models.BooleanField(default=False)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.NEEDS_REVIEW
    )
    feedback = models.TextField(blank=True, default="")
    graded_by = models.CharField(max_length=64, blank=True, default="")
    graded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [  # noqa: RUF012
            models.UniqueConstraint(
                fields=["attempt", "question"], name="one_result_per_question"
            )
        ]
