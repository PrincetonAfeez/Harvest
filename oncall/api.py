"""REST API views for oncall."""

from django.contrib.auth import get_user_model
from rest_framework import serializers
from rest_framework.exceptions import ValidationError as DRFValidationError

from api.tenancy import request_organization
from api.views import OrganizationScopedViewSet
from organizations.models import Membership

from .models import (
    EscalationPolicy,
    EscalationStep,
    MaintenanceWindow,
    OnCallMember,
    OnCallSchedule,
)

User = get_user_model()


class MaintenanceWindowSerializer(serializers.ModelSerializer):
    class Meta:
        model = MaintenanceWindow
        fields = ["id", "organization", "name", "starts_at", "ends_at", "active", "created_at", "updated_at"]
        read_only_fields = ["organization"]


class OnCallMemberSerializer(serializers.ModelSerializer):
    class Meta:
        model = OnCallMember
        fields = ["id", "schedule", "user", "order", "created_at", "updated_at"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = self.context.get("request")
        if request is not None:
            try:
                org = request_organization(request)
            except Exception:  # noqa: BLE001
                return
            self.fields["schedule"].queryset = OnCallSchedule.objects.filter(organization=org)
            member_ids = Membership.objects.filter(organization=org).values_list("user_id", flat=True)
            self.fields["user"].queryset = User.objects.filter(id__in=member_ids)


class OnCallScheduleSerializer(serializers.ModelSerializer):
    members = OnCallMemberSerializer(many=True, read_only=True)

    class Meta:
        model = OnCallSchedule
        fields = [
            "id",
            "organization",
            "name",
            "rotation_hours",
            "anchor",
            "members",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["organization"]


class EscalationPolicySerializer(serializers.ModelSerializer):
    class Meta:
        model = EscalationPolicy
        fields = ["id", "organization", "name", "created_at", "updated_at"]
        read_only_fields = ["organization"]


class EscalationStepSerializer(serializers.ModelSerializer):
    class Meta:
        model = EscalationStep
        fields = [
            "id",
            "policy",
            "step_order",
            "delay_minutes",
            "schedule",
            "target_email",
            "created_at",
            "updated_at",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = self.context.get("request")
        if request is not None:
            try:
                org = request_organization(request)
            except Exception:  # noqa: BLE001
                return
            self.fields["policy"].queryset = EscalationPolicy.objects.filter(organization=org)
            self.fields["schedule"].queryset = OnCallSchedule.objects.filter(organization=org)


class MaintenanceWindowViewSet(OrganizationScopedViewSet):
    queryset = MaintenanceWindow.objects.all()
    serializer_class = MaintenanceWindowSerializer


class OnCallScheduleViewSet(OrganizationScopedViewSet):
    queryset = OnCallSchedule.objects.all()
    serializer_class = OnCallScheduleSerializer


class EscalationPolicyViewSet(OrganizationScopedViewSet):
    queryset = EscalationPolicy.objects.all()
    serializer_class = EscalationPolicySerializer


class OnCallMemberViewSet(OrganizationScopedViewSet):
    """On-call members, scoped through their schedule's organization."""

    queryset = OnCallMember.objects.all()
    serializer_class = OnCallMemberSerializer

    def get_queryset(self):
        organization = request_organization(self.request)
        return (
            OnCallMember.objects.filter(schedule__organization=organization)
            .select_related("schedule")
            .order_by("order", "id")
        )

    def _validate_member(self, organization, schedule, user):
        if schedule is None or schedule.organization_id != organization.id:
            raise DRFValidationError({"schedule": "Unknown schedule for this organization."})
        if user is not None and not Membership.objects.filter(organization=organization, user=user).exists():
            raise DRFValidationError({"user": "User is not a member of this organization."})

    def perform_create(self, serializer):
        organization = request_organization(self.request)
        schedule = serializer.validated_data.get("schedule")
        user = serializer.validated_data.get("user")
        self._validate_member(organization, schedule, user)
        serializer.save()

    def perform_update(self, serializer):
        organization = request_organization(self.request)
        schedule = serializer.validated_data.get("schedule", serializer.instance.schedule)
        user = serializer.validated_data.get("user", serializer.instance.user)
        self._validate_member(organization, schedule, user)
        serializer.save()


class EscalationStepViewSet(OrganizationScopedViewSet):
    """Escalation steps, scoped through their policy's organization."""

    queryset = EscalationStep.objects.all()
    serializer_class = EscalationStepSerializer

    def get_queryset(self):
        organization = request_organization(self.request)
        return (
            EscalationStep.objects.filter(policy__organization=organization)
            .select_related("policy", "schedule")
            .order_by("step_order", "id")
        )

    def _validate_step(self, organization, policy, schedule):
        if policy is None or policy.organization_id != organization.id:
            raise DRFValidationError({"policy": "Unknown escalation policy for this organization."})
        if schedule is not None and schedule.organization_id != organization.id:
            raise DRFValidationError({"schedule": "Unknown schedule for this organization."})

    def perform_create(self, serializer):
        organization = request_organization(self.request)
        policy = serializer.validated_data.get("policy")
        schedule = serializer.validated_data.get("schedule")
        self._validate_step(organization, policy, schedule)
        serializer.save()

    def perform_update(self, serializer):
        organization = request_organization(self.request)
        policy = serializer.validated_data.get("policy", serializer.instance.policy)
        schedule = serializer.validated_data.get("schedule", serializer.instance.schedule)
        self._validate_step(organization, policy, schedule)
        serializer.save()
