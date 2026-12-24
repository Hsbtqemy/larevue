import csv
import datetime
import io

import pytest
from django.urls import reverse

from apps.issues.models import Issue
from apps.reviews.models import ReviewRequest


@pytest.mark.django_db
class TestDeletedArticle:
    def test_leaves_the_calendar(self, client, user, membership, journal, issue, article, review_request):
        Issue.objects.filter(pk=issue.pk).update(state="in_review")
        ReviewRequest.objects.update(state="sent")
        client.force_login(user)
        url = reverse("journal_calendar", kwargs={"slug": journal.slug})
        name = review_request.reviewer_name_snapshot
        assert name in client.get(url).content.decode()
        article.delete()
        assert name not in client.get(url).content.decode()

    def test_leaves_the_archives(self, client, user, membership, journal, issue, article, review_request):
        Issue.objects.filter(pk=issue.pk).update(
            state="published", published_at=datetime.date(2026, 1, 1), thematic_title="=1+1"
        )
        ReviewRequest.objects.update(state="received")
        client.force_login(user)

        def row():
            url = reverse("journal_archives_export", kwargs={"slug": journal.slug})
            content = client.get(url).content
            assert content.count(b"\xef\xbb\xbf") == 1
            return list(csv.reader(io.StringIO(content.decode("utf-8-sig"))))[1]

        assert row()[4:6] == ["1", "1"]
        assert row()[1] == "'=1+1"
        article.delete()
        assert row()[4:6] == ["0", "0"]
