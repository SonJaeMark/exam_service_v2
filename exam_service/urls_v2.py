from django.urls import re_path

from . import views_v2

# Mounted at "api/v2/exam/" in config/urls.py
urlpatterns = [
    re_path(r"^results/me/?$", views_v2.my_results),
    re_path(r"^reviews/?$", views_v2.reviews),
    re_path(r"^sessions/(?P<attempt_id>[^/]+)/check/?$", views_v2.check),
    re_path(r"^sessions/(?P<attempt_id>[^/]+)/result/?$", views_v2.attempt_result),
    re_path(
        r"^sessions/(?P<attempt_id>[^/]+)/questions/(?P<question_id>[^/]+)/grade/?$",
        views_v2.manual_grade,
    ),
    re_path(r"^(?P<exam_id>[^/]+)/results/export/?$", views_v2.export_results),
    re_path(r"^(?P<exam_id>[^/]+)/results/?$", views_v2.exam_results),
]
