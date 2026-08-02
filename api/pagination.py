"""API pagination classes."""

from rest_framework.pagination import CursorPagination


class HarvestCursorPagination(CursorPagination):
    # All tenant models derive from TimeStampedModel (created_at); the DRF
    # default of "-created" does not exist and breaks every list endpoint.
    ordering = "-created_at"
    page_size = 50
