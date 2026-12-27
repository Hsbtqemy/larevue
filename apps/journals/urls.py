from django.urls import path

from . import trash_views, views

urlpatterns = [
    path("", views.HomeView.as_view(), name="home"),
    path(
        "projets/creer/",
        views.PersonalProjectCreateView.as_view(),
        name="personal_project_create",
    ),
    path("revues/<slug:slug>/", views.JournalDashboardView.as_view(), name="journal_dashboard"),
    path("revues/<slug:slug>/calendrier/", views.JournalCalendarView.as_view(), name="journal_calendar"),
    path("revues/<slug:slug>/archives/", views.JournalArchivesView.as_view(), name="journal_archives"),
    path("revues/<slug:slug>/archives/export.csv", views.JournalArchivesExportView.as_view(), name="journal_archives_export"),
    path("revues/<slug:slug>/archives/bilan.pdf", views.JournalBilanReportView.as_view(), name="journal_archives_bilan"),
    path("revues/<slug:slug>/modifier/", views.JournalEditView.as_view(), name="journal_edit"),
    path("revues/<slug:slug>/consignes/", views.JournalGuidelinesFileView.as_view(), name="journal_guidelines_file"),
    path("revues/<slug:slug>/logo/", views.JournalLogoView.as_view(), name="journal_logo"),
    path("revues/<slug:slug>/corbeille/", trash_views.JournalTrashView.as_view(), name="journal_trash"),
    path(
        "revues/<slug:slug>/corbeille/<str:kind>/<int:pk>/restaurer/",
        trash_views.JournalTrashRestoreView.as_view(),
        name="journal_trash_restore",
    ),
    path("revues/<slug:slug>/documents/create/", views.JournalDocumentCreateView.as_view(), name="journal_document_create"),
    path("revues/<slug:slug>/documents/<int:doc_id>/delete/", views.JournalDocumentDeleteView.as_view(), name="journal_document_delete"),
    path("revues/<slug:slug>/documents/<int:doc_id>/download/", views.JournalDocumentDownloadView.as_view(), name="journal_document_download"),
]
