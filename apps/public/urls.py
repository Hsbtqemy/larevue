from django.urls import path

from . import views

app_name = "public"

urlpatterns = [
    path("presentation/", views.presentation, name="presentation"),
    path("demander-un-acces/", views.AccessRequestView.as_view(), name="access_request"),
    path("demander-un-acces/merci/", views.access_request_done, name="access_request_done"),
    path("mentions-legales/", views.legal_notice, name="legal_notice"),
    path("donnees-personnelles/", views.privacy, name="privacy"),
]
