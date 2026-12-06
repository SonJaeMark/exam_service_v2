from django.urls import re_path

from . import views

# Mounted at "api/v1/" in config/urls.py. Optional trailing slash so that
# POST /api/v1/exam works without an APPEND_SLASH redirect.
urlpatterns = [
    re_path(r"^exam/?$", views.exams, name="exam-collection"),
    re_path(
        r"^exam/sessions/(?P<attempt_id>[^/]+)/autosave/?$",
        views.autosave,
        name="exam-autosave",
    ),
    re_path(
        r"^exam/sessions/(?P<attempt_id>[^/]+)/submit/?$",
        views.submit_session,
        name="exam-submit",
    ),
    re_path(
        r"^exam/sessions/(?P<attempt_id>[^/]+)/?$",
        views.get_session,
        name="exam-session-detail",
    ),
        re_path(
        r"^exam/sessions/(?P<attempt_id>[^/]+)/regrade/?$",
        views.regrade,
        name="exam-regrade",
    ),
    # re_path(
    #     r"^exam/(?P<exam_id>[^/]+)/questions/?$",
    #     views.add_question,
    #     name="exam-add-question",
    # ),
    re_path(
        r"^exam/(?P<exam_id>[^/]+)/sessions/start/?$",
        views.start_session,
        name="exam-start-session",
    ),
    re_path(
        r"^exam/(?P<exam_id>[^/]+)/questions/?$",
        views.questions,
        name="exam-questions",
    ),
]