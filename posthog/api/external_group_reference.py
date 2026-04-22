from typing import Any

from django.db.models import QuerySet

from drf_spectacular.utils import extend_schema
from rest_framework import mixins, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.validators import UniqueTogetherValidator

from posthog.api.routing import TeamAndOrgViewSetMixin
from posthog.api.shared import UserBasicSerializer
from posthog.models.external_group_reference import ExternalGroupReference
from posthog.permissions import OrganizationAdminWritePermissions, TimeSensitiveActionPermission

from ee.models.rbac.role import Role


class ExternalGroupReferenceSerializer(serializers.ModelSerializer):
    created_by = UserBasicSerializer(read_only=True)
    role = serializers.PrimaryKeyRelatedField(queryset=Role.objects.none())

    class Meta:
        model = ExternalGroupReference
        fields = [
            "id",
            "provider",
            "provider_organization",
            "external_id",
            "slug",
            "name",
            "role",
            "created_at",
            "created_by",
        ]
        read_only_fields = ["id", "created_at", "created_by"]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        view = self.context.get("view")
        if view and hasattr(view, "organization"):
            self.fields["role"].queryset = Role.objects.filter(organization=view.organization)

    def get_validators(self) -> list:
        validators = super().get_validators()
        view = self.context.get("view")
        if not view or not hasattr(view, "organization"):
            return validators
        organization = view.organization
        validators.extend(
            [
                UniqueTogetherValidator(
                    queryset=ExternalGroupReference.objects.filter(organization=organization),
                    fields=["provider", "provider_organization", "slug"],
                    message="An external group with this provider, organization, and slug already exists.",
                ),
                UniqueTogetherValidator(
                    queryset=ExternalGroupReference.objects.filter(organization=organization),
                    fields=["provider", "provider_organization", "external_id"],
                    message="An external group with this provider, organization, and external ID already exists.",
                ),
            ]
        )
        return validators

    def create(self, validated_data: dict[str, Any]) -> ExternalGroupReference:
        validated_data["organization"] = self.context["view"].organization
        validated_data["created_by"] = self.context["request"].user
        return super().create(validated_data)


class LookupQuerySerializer(serializers.Serializer):
    provider = serializers.CharField(help_text="Integration kind (e.g., github, linear, jira, slack).")
    provider_organization = serializers.CharField(
        help_text="Organization or workspace on the provider side (e.g., 'posthog').",
    )
    slug = serializers.CharField(
        required=False,
        help_text="Human-friendly identifier (e.g., team slug, project key, channel name).",
    )
    external_id = serializers.CharField(
        required=False,
        help_text="Stable external ID (e.g., GitHub team numeric ID, Linear team UUID).",
    )

    def validate(self, data: dict[str, Any]) -> dict[str, Any]:
        if not data.get("slug") and not data.get("external_id"):
            raise serializers.ValidationError("Either slug or external_id must be provided.")
        return data


class LookupResponseSerializer(serializers.Serializer):
    reference = ExternalGroupReferenceSerializer(
        allow_null=True,
        help_text="The matching reference, or null if none exists.",
    )


@extend_schema(tags=["integrations"])
class ExternalGroupReferenceViewSet(
    TeamAndOrgViewSetMixin,
    mixins.ListModelMixin,
    mixins.CreateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    """References external groups (GitHub teams, Linear teams, Jira projects, etc.) linked to PostHog roles.

    Organization-scoped: one external group references exactly one role per org.
    A role can have many external group references across providers.
    """

    scope_object = "organization"
    serializer_class = ExternalGroupReferenceSerializer
    queryset = ExternalGroupReference.objects.select_related("created_by", "role").all()
    permission_classes = [OrganizationAdminWritePermissions, TimeSensitiveActionPermission]

    def safely_get_queryset(self, queryset: QuerySet) -> QuerySet:
        provider = self.request.query_params.get("provider")
        if provider:
            queryset = queryset.filter(provider=provider)

        provider_organization = self.request.query_params.get("provider_organization")
        if provider_organization:
            queryset = queryset.filter(provider_organization__iexact=provider_organization)

        role_id = self.request.query_params.get("role_id")
        if role_id:
            queryset = queryset.filter(role_id=role_id)

        return queryset.order_by("provider", "provider_organization", "slug")

    @extend_schema(
        parameters=[LookupQuerySerializer],
        responses={200: LookupResponseSerializer},
    )
    @action(detail=False, methods=["GET"], url_path="lookup")
    def lookup(self, request: Request, **kwargs: Any) -> Response:
        """Look up a PostHog role by external group identifier."""
        query = LookupQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)

        filters: dict[str, Any] = {
            "organization": self.organization,
            "provider": query.validated_data["provider"],
            "provider_organization__iexact": query.validated_data["provider_organization"],
        }

        if query.validated_data.get("slug"):
            filters["slug__iexact"] = query.validated_data["slug"]
        if query.validated_data.get("external_id"):
            filters["external_id"] = query.validated_data["external_id"]

        reference = ExternalGroupReference.objects.filter(**filters).select_related("created_by", "role").first()

        return Response({"reference": ExternalGroupReferenceSerializer(reference).data if reference else None})
