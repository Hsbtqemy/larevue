from io import BytesIO

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from apps.accounts.models import User
from apps.core import utils
from apps.journals.models import Journal
from apps.reviews.models import ReviewRequest


def _image(size=(1600, 400), mode="RGB", fmt="PNG", name="logo.png"):
    buffer = BytesIO()
    Image.new(mode, size).save(buffer, fmt)
    return SimpleUploadedFile(name, buffer.getvalue())


def _url(journal):
    return reverse("journal_logo", kwargs={"slug": journal.slug})


@pytest.fixture
def member(client, user, membership):
    client.force_login(user)
    return client


@pytest.fixture
def with_logo(member, journal):
    assert member.post(_url(journal), {"logo": _image()}).status_code == 200
    journal.refresh_from_db()
    return journal


@pytest.mark.django_db
class TestLogoUpload:
    def test_large_logo_is_reduced(self, with_logo):
        with Image.open(with_logo.logo.path) as image:
            assert (image.format, image.size) == ("PNG", (800, 200))

    def test_print_jpeg_becomes_a_png(self, member, journal):
        file = _image((300, 100), "CMYK", "JPEG", "logo.jpg")
        assert member.post(_url(journal), {"logo": file}).status_code == 200
        journal.refresh_from_db()
        with Image.open(journal.logo.path) as image:
            assert (image.format, image.size) == ("PNG", (300, 100))

    @pytest.mark.parametrize("name", ["logo.svg", "logo.html", "logo.png"])
    def test_unreadable_file_is_refused(self, member, journal, name):
        response = member.post(_url(journal), {"logo": SimpleUploadedFile(name, b"<svg/>")})
        assert response.status_code == 400
        assert "PNG ou un JPG" in response.json()["error"]
        journal.refresh_from_db()
        assert not journal.logo

    def test_heavy_file_is_refused(self, member, journal):
        file = SimpleUploadedFile("logo.png", b"x" * (5 * 1024 * 1024 + 1))
        assert "5 Mo" in member.post(_url(journal), {"logo": file}).json()["error"]

    def test_remove(self, member, with_logo):
        assert member.patch(_url(with_logo)).status_code == 200
        with_logo.refresh_from_db()
        assert not with_logo.logo

    def test_other_users_cannot_change_it(self, client, journal):
        client.force_login(User.objects.create_user(email="other@test.com", password="pass"))
        assert client.post(_url(journal), {"logo": _image()}).status_code == 403
        assert client.patch(_url(journal)).status_code == 403

    def test_settings_opened_before_the_upload_still_save(self, member, journal):
        url = reverse("journal_edit", kwargs={"slug": journal.slug})
        seen = member.get(url).context["seen"]
        member.post(_url(journal), {"logo": _image()})
        data = {"name": "Nouveau nom", "palette": journal.palette, "seen": seen}
        assert member.post(url, data).status_code == 302
        journal.refresh_from_db()
        assert journal.name == "Nouveau nom"
        assert journal.logo


@pytest.mark.django_db
class TestLogoDisplay:
    def test_top_bar(self, member, with_logo):
        url = reverse("journal_dashboard", kwargs={"slug": with_logo.slug})
        assert with_logo.logo.url in member.get(url).content.decode()

    def test_nothing_without_logo(self, member, journal):
        url = reverse("journal_dashboard", kwargs={"slug": journal.slug})
        assert "journal-logo" not in member.get(url).content.decode()

    def test_choice_of_journals(self, member, user, with_logo):
        other = Journal.objects.create(name="Sans logo", slug="sans-logo")
        user.memberships.create(journal=other)
        page = member.get(reverse("home")).content.decode()
        assert page.count("journal-logo") == 1

    def test_reviewer_page(self, member, user, with_logo, review_request):
        review_request.reviewer.user = user
        review_request.reviewer.save()
        ReviewRequest.objects.filter(pk=review_request.pk).update(state=ReviewRequest.State.SENT)
        url = reverse("accounts:reviewer_review_submit", kwargs={"pk": review_request.pk})
        assert with_logo.logo.url in member.get(url).content.decode()

    def test_pdf_cover(self, with_logo):
        context = {"journal": with_logo, "year": 2026, "generated_at": timezone.now()}
        html = render_to_string("journals/bilan.html", context)
        assert f'src="file://{with_logo.logo.path}"' in html
        if utils.weasyprint is not None:
            assert b"/Subtype /Image" in utils.weasyprint.HTML(string=html).write_pdf(
                uncompressed_pdf=True
            )
