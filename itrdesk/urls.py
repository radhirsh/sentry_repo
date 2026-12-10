from django.urls import path

from . import views

urlpatterns = [
    path("", views.index, name="index"),
    path("api/chat", views.chat, name="chat"),
    path("api/metrics", views.metrics, name="metrics"),
    path("api/reset", views.reset, name="reset"),
    path("api/documents", views.upload_document, name="upload_document"),
    path("api/documents/<str:document_id>", views.get_document, name="get_document"),
    path("api/evals", views.eval_reports, name="eval_reports"),
]
