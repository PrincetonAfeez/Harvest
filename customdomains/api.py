"""REST API views for customdomains."""

from django.conf import settings
from django.db import IntegrityError, transaction
from rest_framework import decorators, response, serializers, status
from rest_framework.exceptions import ValidationError as DRFValidationError

from api.tenancy import request_organization
from api.views import OrganizationScopedViewSet

from .models import CustomDomain, default_verification_token
from .services import assert_domain_claimable, expected_txt_record, verify_domain


class CustomDomainSerializer(serializers.ModelSerializer):
    expected_txt_record = serializers.SerializerMethodField()

    class Meta:
        model = CustomDomain
        fields = [
            "id",
            "organization",
            "domain",
            "verification_token",
            "dns_status",
            "tls_status",
            "verified_at",
            "is_active",
            "expected_txt_record",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "organization",
            "verification_token",
            "dns_status",
            "tls_status",
            "verified_at",
        ]

    def get_expected_txt_record(self, obj: CustomDomain) -> str:
        return expected_txt_record(obj)


class CustomDomainViewSet(OrganizationScopedViewSet):
    queryset = CustomDomain.objects.all()
    serializer_class = CustomDomainSerializer

    def create(self, request, *args, **kwargs):
        """Upsert pending claims; global unique on domain makes serializer unique validators noisy."""
        organization = request_organization(request)
        domain = (request.data.get("domain") or "").strip().lower()
        if not domain:
            raise DRFValidationError({"domain": "This field is required."})
        try:
            with transaction.atomic():
                existing = assert_domain_claimable(organization, domain)
                if existing is not None:
                    if existing.dns_status == CustomDomain.DNSStatus.VERIFIED and existing.is_active:
                        raise ValueError("Domain is already verified for this organization.")
                    existing.verification_token = default_verification_token()
                    existing.dns_status = CustomDomain.DNSStatus.PENDING
                    existing.tls_status = CustomDomain.TLSStatus.NONE
                    existing.verified_at = None
                    existing.is_active = True
                    existing.domain = domain
                    existing.save(
                        update_fields=[
                            "domain",
                            "verification_token",
                            "dns_status",
                            "tls_status",
                            "verified_at",
                            "is_active",
                            "updated_at",
                        ]
                    )
                    return response.Response(
                        self.get_serializer(existing).data,
                        status=status.HTTP_200_OK,
                    )
                cd = CustomDomain.objects.create(organization=organization, domain=domain)
        except ValueError as exc:
            raise DRFValidationError({"domain": str(exc)}) from exc
        except IntegrityError as exc:
            raise DRFValidationError({"domain": "Domain is already claimed."}) from exc
        return response.Response(self.get_serializer(cd).data, status=status.HTTP_201_CREATED)

    def perform_create(self, serializer):
        # create() handles persistence; keep for ModelViewSet compatibility.
        raise NotImplementedError("Use CustomDomainViewSet.create")

    def perform_update(self, serializer):
        organization = request_organization(self.request)
        instance = serializer.instance
        new_domain = serializer.validated_data.get("domain")
        if new_domain is not None:
            new_domain = new_domain.strip().lower()
            if new_domain != instance.domain.lower():
                try:
                    with transaction.atomic():
                        existing = assert_domain_claimable(organization, new_domain)
                        if existing is not None and existing.pk != instance.pk:
                            raise ValueError("Domain is already registered for this organization.")
                        # Renaming invalidates prior DNS/TLS proof — rotate token.
                        serializer.save(
                            domain=new_domain,
                            verification_token=default_verification_token(),
                            dns_status=CustomDomain.DNSStatus.PENDING,
                            tls_status=CustomDomain.TLSStatus.NONE,
                            verified_at=None,
                        )
                except ValueError as exc:
                    raise DRFValidationError({"domain": str(exc)}) from exc
                except IntegrityError as exc:
                    raise DRFValidationError({"domain": "Domain is already claimed."}) from exc
                return
        serializer.save()

    @decorators.action(detail=True, methods=["post"])
    def verify(self, request, pk=None):
        cd = self.get_object()
        simulate = bool(getattr(settings, "HARVEST_SIMULATE_DNS", False)) and not getattr(
            settings, "IS_PRODUCTION", False
        )
        try:
            ok = verify_domain(cd, simulate_present=simulate)
        except Exception as exc:  # noqa: BLE001 - unique constraint / DNS race
            if "uniq_custom_domain" in str(exc).lower() or "unique" in str(exc).lower():
                return response.Response(
                    {"error": {"code": "domain_taken", "message": "Domain already verified by another organization."}},
                    status=status.HTTP_409_CONFLICT,
                )
            raise
        cd.refresh_from_db()
        body = self.get_serializer(cd).data
        if not ok:
            return response.Response(
                {
                    "error": {
                        "code": "dns_verification_failed",
                        "message": "Expected TXT record not found.",
                    },
                    "domain": body,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        return response.Response(body)
