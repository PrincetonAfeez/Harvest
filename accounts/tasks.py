"""Celery tasks for accounts."""

import logging

from celery import shared_task
from django.core.mail import send_mail

logger = logging.getLogger("harvest.accounts")


@shared_task(
    name="accounts.tasks.send_verification_email",
    bind=True,
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_kwargs={"max_retries": 5},
)
def send_verification_email(self, email: str, token: str) -> None:
    """Transactional verification email. Retried with backoff and logged on failure —
    a dropped signup email must not silently dead-end the funnel."""
    try:
        send_mail(
            subject="[Harvest] Verify your email",
            message=f"Your verification token: {token}",
            from_email=None,
            recipient_list=[email],
            fail_silently=False,  # surface failures so the retry policy applies
        )
    except Exception:
        # Log a non-reversible fingerprint only — never the raw email address.
        import hashlib

        email_fp = hashlib.sha256((email or "").encode("utf-8")).hexdigest()[:12]
        logger.exception(
            "Verification email failed for fingerprint=%s (attempt %s)",
            email_fp,
            self.request.retries + 1,
        )
        raise
