from __future__ import annotations

from typing import TYPE_CHECKING

from django.db import models

from posthog.models.utils import UUIDModel

if TYPE_CHECKING:
    from ee.models.rbac.role import Role


class ExternalGroupReference(UUIDModel):
    """References an external group from any integration, linked to a PostHog role.

    Organization-scoped: one external group references exactly one role per org.
    A role can have many external group references.

    Examples:
        GitHub team:  provider="github", provider_organization="posthog",
                      external_id="12345", slug="frontend-team", name="Frontend Team"
        Linear team:  provider="linear", provider_organization="PostHog",
                      external_id="abc-123", slug="frontend", name="Frontend"
        Jira project: provider="jira", provider_organization="posthog.atlassian.net",
                      external_id="10001", slug="FE", name="Frontend"
        Slack channel: provider="slack", provider_organization="T01234567",
                       external_id="C01234567", slug="frontend", name="#frontend"
    """

    organization = models.ForeignKey(
        "posthog.Organization",
        on_delete=models.CASCADE,
        related_name="external_group_references",
    )
    role = models.ForeignKey(
        "ee.Role",
        on_delete=models.CASCADE,
        related_name="external_group_references",
    )

    # Which integration kind this comes from (reuses Integration.IntegrationKind values)
    provider = models.CharField(max_length=32)
    # The org/workspace/site on the provider side
    provider_organization = models.CharField(max_length=255)
    # Stable external ID (numeric for GitHub, UUID for Linear, etc.)
    external_id = models.CharField(max_length=255)
    # Human-friendly identifier (slug, key, channel name) — used for CODEOWNERS-style lookups
    slug = models.CharField(max_length=255)
    # Display name
    name = models.CharField(max_length=255, blank=True, default="")

    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey("posthog.User", on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "provider", "provider_organization", "slug"],
                name="unique_external_group_slug_per_org",
            ),
            models.UniqueConstraint(
                fields=["organization", "provider", "provider_organization", "external_id"],
                name="unique_external_group_id_per_org",
            ),
        ]
        indexes = [
            models.Index(
                fields=["provider", "provider_organization", "slug"],
                name="idx_external_group_slug_lookup",
            ),
            models.Index(
                fields=["provider", "provider_organization", "external_id"],
                name="idx_external_group_id_lookup",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.provider}:{self.provider_organization}/{self.slug} → {self.role_id}"


def role_for_external_group(
    organization_id: str,
    provider: str,
    provider_organization: str,
    slug: str,
) -> Role | None:
    """Given an external group, return the mapped PostHog role (if any)."""
    mapping = (
        ExternalGroupReference.objects.filter(
            organization_id=organization_id,
            provider=provider,
            provider_organization__iexact=provider_organization,
            slug__iexact=slug,
        )
        .select_related("role")
        .first()
    )
    return mapping.role if mapping else None


def role_for_github_handle(organization_id: str, handle: str) -> Role | None:
    """Convenience: parse '@org/team-slug' and look up the mapped PostHog role."""
    handle = handle.lstrip("@")
    parts = handle.split("/", 1)
    if len(parts) != 2:
        return None
    return role_for_external_group(organization_id, "github", parts[0], parts[1])
