"""Django admin registrations for organizations."""

from django.contrib import admin

from .models import DomainPolicy, Membership, Organization, OrganizationAPIKey, QuotaPolicy, UsageLedger, Workspace

admin.site.register(Organization)
admin.site.register(Workspace)
admin.site.register(Membership)
admin.site.register(OrganizationAPIKey)
admin.site.register(QuotaPolicy)
admin.site.register(UsageLedger)
admin.site.register(DomainPolicy)
