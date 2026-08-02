"""Django admin registrations for billing."""

from django.contrib import admin

from .models import Invoice, PaymentMethod, Plan, Subscription


@admin.register(Plan)
class PlanAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "price_cents", "interval", "is_public")


@admin.register(Subscription)
class SubscriptionAdmin(admin.ModelAdmin):
    list_display = ("organization", "plan", "status", "current_period_end")
    list_filter = ("status",)


@admin.register(Invoice)
class InvoiceAdmin(admin.ModelAdmin):
    list_display = ("number", "organization", "total_cents", "status", "attempts")
    list_filter = ("status",)


admin.site.register(PaymentMethod)
