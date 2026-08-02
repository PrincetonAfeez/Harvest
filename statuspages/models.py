"""Database models for statuspages."""

from django.db import models

from organizations.models import Organization, TimeStampedModel


class StatusPage(TimeStampedModel):
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="status_pages"
    )
    name = models.CharField(max_length=255)
    slug = models.SlugField(unique=True)
    description = models.TextField(blank=True)
    is_public = models.BooleanField(default=False)
    show_uptime = models.BooleanField(default=True)

    def __str__(self) -> str:
        return self.name


class StatusPageComponent(TimeStampedModel):
    status_page = models.ForeignKey(
        StatusPage, on_delete=models.CASCADE, related_name="components"
    )
    name = models.CharField(max_length=255)
    monitor = models.ForeignKey(
        "monitoring.HealthMonitor",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="status_components",
    )
    display_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["display_order", "id"]

    @property
    def organization(self) -> Organization:
        # Components have no direct organization FK; expose the owning page's org
        # so object-level permission checks resolve the same way as scoped models.
        return self.status_page.organization

    def __str__(self) -> str:
        return self.name
