from django.contrib import admin

from apps.public.models import AccessRequest


@admin.register(AccessRequest)
class AccessRequestAdmin(admin.ModelAdmin):
    list_display = ("project_name", "kind", "name", "email", "created_at", "handled")
    list_filter = ("handled", "kind")
    list_editable = ("handled",)
    search_fields = ("project_name", "name", "email")
    readonly_fields = ("created_at",)
