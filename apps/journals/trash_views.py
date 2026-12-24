from datetime import timedelta

from django.contrib import messages
from django.db.models import Count, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views import View

from apps.articles.models import Article
from apps.core.mixins import JournalMemberRequiredMixin
from apps.core.models import DELETED_DAYS
from apps.core.utils import actor_name, create_audit_note
from apps.issues.models import Issue


def _restorable(journal):
    """Les numéros et les articles supprimés que purge_deleted n'a pas encore à effacer.

    Un article dont le numéro est lui-même supprimé n'apparaît qu'une fois le numéro restauré.
    """
    since = timezone.now() - timedelta(days=DELETED_DAYS)
    return {
        "issue": Issue.all_objects.filter(journal=journal, deleted_at__gte=since),
        "article": Article.all_objects.filter(
            issue__journal=journal, issue__deleted_at__isnull=True, deleted_at__gte=since
        ).select_related("issue"),
    }


class JournalTrashView(JournalMemberRequiredMixin, View):
    """Ce qui a été supprimé depuis moins de 30 jours, à restaurer par n'importe quel membre."""

    def get(self, request, **kwargs):
        restorable = _restorable(request.journal)
        items = [
            {
                "kind": "issue",
                "object": issue,
                "title": f"Numéro {issue.number} : {issue.thematic_title}",
                "article_count": issue.article_count,
            }
            for issue in restorable["issue"].annotate(
                article_count=Count("articles", filter=Q(articles__deleted_at__isnull=True))
            )
        ]
        items += [
            {
                "kind": "article",
                "object": article,
                "title": article.title,
                "issue": article.issue,
                "is_blocked": article.issue.state in Issue.ARCHIVED_STATES,
            }
            for article in restorable["article"]
        ]
        for item in items:
            item["erased_on"] = item["object"].deleted_at + timedelta(days=DELETED_DAYS)
        items.sort(key=lambda item: item["object"].deleted_at, reverse=True)
        return render(request, "journals/trash.html", {
            "journal": request.journal,
            "items": items,
            "deleted_days": DELETED_DAYS,
        })


class JournalTrashRestoreView(JournalMemberRequiredMixin, View):
    def post(self, request, kind, pk, **kwargs):
        slug = request.journal.slug
        try:
            obj = get_object_or_404(_restorable(request.journal)[kind], pk=pk)
        except (KeyError, Http404):
            messages.error(request, "Cet élément n'est plus dans la corbeille.")
            return redirect("journal_trash", slug=slug)

        author = request.user
        if kind == "issue":
            obj.restore()
            create_audit_note(issue=obj, author=author, message=f"{actor_name(author)} a restauré le numéro")
            messages.success(request, "Le numéro est restauré.")
            return redirect(reverse("issues:detail", kwargs={"slug": slug, "issue_id": obj.pk}))

        if obj.issue.state in Issue.ARCHIVED_STATES:
            messages.error(request, "Le numéro de cet article est archivé : il ne peut plus être modifié.")
            return redirect("journal_trash", slug=slug)
        obj.restore()
        create_audit_note(article=obj, author=author, message=f"{actor_name(author)} a restauré l'article")
        messages.success(request, "L'article est restauré.")
        return redirect(reverse(
            "articles:detail", kwargs={"slug": slug, "issue_id": obj.issue_id, "article_id": obj.pk}
        ))
