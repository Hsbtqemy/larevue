import logging
from datetime import timedelta

from allauth.core import ratelimit
from django.conf import settings
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views import View

from apps.core.mail import send_access_request
from apps.public.forms import AccessRequestForm
from apps.public.models import AccessRequest

logger = logging.getLogger(__name__)

# Toutes adresses confondues. Au-delà, le formulaire se ferme pour l'heure : il s'agit sans
# doute de robots. Chaque visiteur a aussi sa propre limite (ACCOUNT_RATE_LIMITS).
MAX_REQUESTS_PER_HOUR = 100


def landing(request):
    return render(request, "public/landing.html")


def presentation(request):
    """La page publique pour une personne connectée, que l'accueil mène à ses revues."""
    if not request.user.is_authenticated:
        return redirect("home")
    return landing(request)


class AccessRequestView(View):
    template_name = "public/access_request.html"

    def get(self, request):
        return render(request, self.template_name, {"form": AccessRequestForm()})

    def post(self, request):
        form = AccessRequestForm(request.POST)
        if not form.is_valid():
            return render(request, self.template_name, {"form": form})
        if form.cleaned_data["website"]:
            return redirect("public:access_request_done")

        if not ratelimit.consume(request, action="access_request"):
            form.add_error(None, "Vous avez déjà envoyé plusieurs demandes. Réessayez dans une heure.")
            return render(request, self.template_name, {"form": form}, status=429)

        one_hour_ago = timezone.now() - timedelta(hours=1)
        if (
            AccessRequest.objects.filter(created_at__gte=one_hour_ago).count()
            >= MAX_REQUESTS_PER_HOUR
        ):
            form.add_error(None, "Trop de demandes en ce moment. Réessayez dans une heure.")
            return render(request, self.template_name, {"form": form}, status=429)

        access_request = form.save()
        try:
            send_access_request(access_request)
        except Exception:
            # La demande reste enregistrée et visible dans l'admin Django.
            logger.exception("send_access_request failed for request %s", access_request.pk)
        return redirect("public:access_request_done")


def access_request_done(request):
    return render(request, "public/access_request_done.html")


def legal_notice(request):
    context = {"contact_email": settings.SITE_CONTACT_EMAIL}
    return render(request, "public/legal_notice.html", context)


def privacy(request):
    context = {"contact_email": settings.SITE_CONTACT_EMAIL}
    return render(request, "public/privacy.html", context)
