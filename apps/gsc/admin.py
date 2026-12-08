import structlog
from django.contrib import admin, messages
from django.shortcuts import redirect
from django.urls import path
from googleapiclient.errors import HttpError

from apps.gsc.models import Diagnosis, GscProperty, Page, SurgeFlag
from apps.gsc.services import sync as sync_service
from apps.gsc.services.cred import CredentialError

log = structlog.get_logger(__name__)


@admin.register(GscProperty)
class GscPropertyAdmin(admin.ModelAdmin):
    change_list_template = "admin/gsc/gscproperty/change_list.html"

    list_display = ("site_url", "is_active", "is_domain", "earliest_available_date", "updated_at")
    list_filter = ("is_active",)
    search_fields = ("site_url",)
    readonly_fields = ("created_at", "updated_at")
    actions = ("activate_selected", "deactivate_selected")

    @admin.display(boolean=True, description="Domain property")
    def is_domain(self, obj):
        return obj.is_domain

    def get_urls(self):
        custom = [
            path(
                "sync-from-gsc/",
                self.admin_site.admin_view(self.sync_from_gsc),
                name="gsc_gscproperty_sync",
            ),
        ]
        return custom + super().get_urls()

    def sync_from_gsc(self, request):
        try:
            result = sync_service.sync_properties()
        except CredentialError as exc:
            log.error("gsc_sync_failed", reason="credentials", error=str(exc))
            self.message_user(request, f"GSC credentials error: {exc}", level=messages.ERROR)
        except HttpError as exc:
            log.error("gsc_sync_failed", reason="api", error=str(exc))
            self.message_user(request, f"GSC API error: {exc}", level=messages.ERROR)
        else:
            self.message_user(
                request,
                f"Synced {result.accessible} accessible property(ies): "
                f"{len(result.created)} new, {len(result.deactivated)} deactivated (missing from GSC).",
                level=messages.SUCCESS,
            )
        return redirect("admin:gsc_gscproperty_changelist")

    @admin.action(description="Verify GSC access & activate selected")
    def activate_selected(self, request, queryset):
        try:
            live = sync_service.fetch_accessible_site_urls()
        except (CredentialError, HttpError) as exc:
            log.error("gsc_activate_failed", error=str(exc))
            self.message_user(request, f"Could not reach GSC: {exc}", level=messages.ERROR)
            return

        activated, refused = [], []
        for prop in queryset:
            if prop.site_url in live:
                if not prop.is_active:
                    prop.is_active = True
                    prop.save(update_fields=["is_active", "updated_at"])
                activated.append(prop.site_url)
            else:
                refused.append(prop.site_url)

        log.info("gsc_properties_activated", activated=len(activated), refused=len(refused))
        if activated:
            self.message_user(
                request, f"Activated {len(activated)} property(ies).", level=messages.SUCCESS
            )
        if refused:
            self.message_user(
                request,
                "Service account no longer has access to: "
                f"{', '.join(refused)}. Left inactive.",
                level=messages.WARNING,
            )

    @admin.action(description="Deactivate selected")
    def deactivate_selected(self, request, queryset):
        count = 0
        for prop in queryset.filter(is_active=True):
            prop.is_active = False
            prop.save(update_fields=["is_active", "updated_at"])
            count += 1
        self.message_user(request, f"Deactivated {count} property(ies).", level=messages.SUCCESS)


@admin.register(Page)
class PageAdmin(admin.ModelAdmin):
    """Mark a page as fixed (locked_until starts the cooldown) or excluded from diagnosis."""

    list_display = ("url", "property", "excluded", "locked_until", "first_seen")
    list_filter = ("property", "excluded")
    list_editable = ("excluded", "locked_until")
    search_fields = ("url",)
    fields = ("property", "url", "excluded", "locked_until", "content_path", "kind", "published_at", "first_seen")
    readonly_fields = ("property", "url", "first_seen")

    def has_add_permission(self, request):
        return False  # pages come from ingestion


@admin.register(Diagnosis)
class DiagnosisAdmin(admin.ModelAdmin):
    """Read-only history of what gsc_classify decided."""

    list_display = ("page", "bucket", "impressions", "clicks", "position_display", "ctr_display",
                    "expected_ctr_display", "window_end", "evaluated_at")
    list_filter = ("bucket", "page__property", "window_end")
    search_fields = ("page__url", "reason")
    list_select_related = ("page",)
    date_hierarchy = "evaluated_at"

    @admin.display(description="Position", ordering="position")
    def position_display(self, obj):
        return f"{obj.position:.1f}" if obj.position is not None else "-"

    @admin.display(description="CTR")
    def ctr_display(self, obj):
        return f"{obj.clicks / obj.impressions:.1%}" if obj.impressions else "-"

    @admin.display(description="Expected CTR", ordering="expected_ctr")
    def expected_ctr_display(self, obj):
        return f"{obj.expected_ctr:.1%}" if obj.expected_ctr is not None else "-"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(SurgeFlag)
class SurgeFlagAdmin(admin.ModelAdmin):
    """Read-only list of suspicious surges flagged by gsc_surges."""

    list_display = ("property", "page", "kind", "metric", "first_date", "last_date", "hour", "value",
                    "baseline", "notified_at")
    list_filter = ("kind", "metric", "property")
    search_fields = ("page__url",)
    list_select_related = ("property", "page")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
