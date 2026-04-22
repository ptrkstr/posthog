from rest_framework import status

from posthog.models.external_group_reference import ExternalGroupReference
from posthog.models.organization import Organization, OrganizationMembership

from ee.api.test.base import APILicensedTest
from ee.models.rbac.role import Role


class TestExternalGroupReferenceAPI(APILicensedTest):
    CLASS_DATA_LEVEL_SETUP = False

    def setUp(self):
        super().setUp()
        self.organization_membership.level = OrganizationMembership.Level.ADMIN
        self.organization_membership.save()
        self.role = Role.objects.create(name="Frontend", organization=self.organization)

    def _base_url(self, org_id=None):
        org_id = org_id or self.organization.id
        return f"/api/organizations/{org_id}/external_group_references"

    def _create_reference(self, **overrides):
        data = {
            "provider": "github",
            "provider_organization": "posthog",
            "external_id": "12345",
            "slug": "frontend-team",
            "name": "Frontend Team",
            "role": str(self.role.id),
            **overrides,
        }
        return self.client.post(f"{self._base_url()}/", data)

    def test_create(self):
        response = self._create_reference()
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        data = response.json()
        self.assertEqual(data["provider"], "github")
        self.assertEqual(data["provider_organization"], "posthog")
        self.assertEqual(data["external_id"], "12345")
        self.assertEqual(data["slug"], "frontend-team")
        self.assertEqual(data["name"], "Frontend Team")
        self.assertEqual(data["role"], str(self.role.id))

    def test_list(self):
        self._create_reference()
        self._create_reference(external_id="67890", slug="backend-team", name="Backend Team")
        response = self.client.get(f"{self._base_url()}/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.json()["results"]), 2)

    def test_list_filter_by_provider(self):
        self._create_reference()
        self._create_reference(provider="linear", external_id="abc", slug="frontend")
        response = self.client.get(f"{self._base_url()}/?provider=github")
        self.assertEqual(len(response.json()["results"]), 1)
        self.assertEqual(response.json()["results"][0]["provider"], "github")

    def test_list_filter_by_provider_organization(self):
        self._create_reference()
        self._create_reference(provider_organization="other-org", external_id="99", slug="other-team")
        response = self.client.get(f"{self._base_url()}/?provider_organization=posthog")
        self.assertEqual(len(response.json()["results"]), 1)

    def test_list_filter_by_role_id(self):
        other_role = Role.objects.create(name="Backend", organization=self.organization)
        self._create_reference()
        self._create_reference(role=str(other_role.id), external_id="99", slug="backend-team")
        response = self.client.get(f"{self._base_url()}/?role_id={self.role.id}")
        self.assertEqual(len(response.json()["results"]), 1)

    def test_delete(self):
        create_response = self._create_reference()
        ref_id = create_response.json()["id"]
        delete_response = self.client.delete(f"{self._base_url()}/{ref_id}/")
        self.assertEqual(delete_response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(ExternalGroupReference.objects.filter(id=ref_id).exists())

    def test_lookup_by_slug(self):
        self._create_reference()
        response = self.client.get(
            f"{self._base_url()}/lookup/?provider=github&provider_organization=posthog&slug=frontend-team"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIsNotNone(response.json()["reference"])
        self.assertEqual(response.json()["reference"]["slug"], "frontend-team")

    def test_lookup_by_external_id(self):
        self._create_reference()
        response = self.client.get(
            f"{self._base_url()}/lookup/?provider=github&provider_organization=posthog&external_id=12345"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIsNotNone(response.json()["reference"])
        self.assertEqual(response.json()["reference"]["external_id"], "12345")

    def test_lookup_returns_null_when_not_found(self):
        response = self.client.get(
            f"{self._base_url()}/lookup/?provider=github&provider_organization=posthog&slug=nonexistent"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIsNone(response.json()["reference"])

    def test_lookup_requires_slug_or_external_id(self):
        response = self.client.get(f"{self._base_url()}/lookup/?provider=github&provider_organization=posthog")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_lookup_case_insensitive(self):
        self._create_reference()
        response = self.client.get(
            f"{self._base_url()}/lookup/?provider=github&provider_organization=PostHog&slug=Frontend-Team"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIsNotNone(response.json()["reference"])

    def test_unique_constraint_on_slug(self):
        self._create_reference()
        response = self._create_reference(external_id="99999")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_unique_constraint_on_external_id(self):
        self._create_reference()
        response = self._create_reference(slug="different-slug")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_role_can_have_multiple_references(self):
        self._create_reference()
        response = self._create_reference(
            provider="linear", provider_organization="PostHog", external_id="abc-123", slug="frontend"
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        refs = ExternalGroupReference.objects.filter(role=self.role)
        self.assertEqual(refs.count(), 2)


class TestExternalGroupReferencePermissions(APILicensedTest):
    CLASS_DATA_LEVEL_SETUP = False

    def setUp(self):
        super().setUp()
        self.role = Role.objects.create(name="Frontend", organization=self.organization)

    def _base_url(self, org_id=None):
        org_id = org_id or self.organization.id
        return f"/api/organizations/{org_id}/external_group_references"

    def test_member_can_list(self):
        self.organization_membership.level = OrganizationMembership.Level.MEMBER
        self.organization_membership.save()
        response = self.client.get(f"{self._base_url()}/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_member_cannot_create(self):
        self.organization_membership.level = OrganizationMembership.Level.MEMBER
        self.organization_membership.save()
        response = self.client.post(
            f"{self._base_url()}/",
            {
                "provider": "github",
                "provider_organization": "posthog",
                "external_id": "12345",
                "slug": "frontend-team",
                "role": str(self.role.id),
            },
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_member_cannot_delete(self):
        self.organization_membership.level = OrganizationMembership.Level.ADMIN
        self.organization_membership.save()
        create_response = self.client.post(
            f"{self._base_url()}/",
            {
                "provider": "github",
                "provider_organization": "posthog",
                "external_id": "12345",
                "slug": "frontend-team",
                "role": str(self.role.id),
            },
        )
        ref_id = create_response.json()["id"]

        self.organization_membership.level = OrganizationMembership.Level.MEMBER
        self.organization_membership.save()
        response = self.client.delete(f"{self._base_url()}/{ref_id}/")
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_cannot_create_with_cross_org_role(self):
        self.organization_membership.level = OrganizationMembership.Level.ADMIN
        self.organization_membership.save()
        other_org = Organization.objects.create(name="Other Org")
        other_org.update_available_product_features()
        other_org.save()
        other_role = Role.objects.create(name="Hacked", organization=other_org)

        response = self.client.post(
            f"{self._base_url()}/",
            {
                "provider": "github",
                "provider_organization": "posthog",
                "external_id": "12345",
                "slug": "frontend-team",
                "role": str(other_role.id),
            },
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)


class TestExternalGroupReferenceCrossOrgIsolation(APILicensedTest):
    CLASS_DATA_LEVEL_SETUP = False

    def setUp(self):
        super().setUp()
        self.org_a = self.organization
        self.org_b = Organization.objects.create(name="Org B")
        self.org_b.update_available_product_features()
        self.org_b.save()

        self.organization_membership.level = OrganizationMembership.Level.ADMIN
        self.organization_membership.save()
        self.org_b_membership = OrganizationMembership.objects.create(
            user=self.user, organization=self.org_b, level=OrganizationMembership.Level.MEMBER
        )

        self.role_a = Role.objects.create(name="Frontend", organization=self.org_a)
        self.role_b = Role.objects.create(name="Frontend", organization=self.org_b)

        self.ref_a = ExternalGroupReference.objects.create(
            organization=self.org_a,
            role=self.role_a,
            provider="github",
            provider_organization="posthog",
            external_id="111",
            slug="frontend-team",
            name="Frontend Team",
            created_by=self.user,
        )
        self.ref_b = ExternalGroupReference.objects.create(
            organization=self.org_b,
            role=self.role_b,
            provider="github",
            provider_organization="other-org",
            external_id="222",
            slug="frontend-team",
            name="Frontend Team",
            created_by=self.user,
        )

    def test_list_only_returns_own_org_references(self):
        response = self.client.get(f"/api/organizations/{self.org_a.id}/external_group_references/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        results = response.json()["results"]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["id"], str(self.ref_a.id))

    def test_cannot_list_other_org_references_as_member(self):
        response = self.client.get(f"/api/organizations/{self.org_b.id}/external_group_references/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        results = response.json()["results"]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["id"], str(self.ref_b.id))

    def test_cannot_delete_other_org_reference(self):
        response = self.client.delete(f"/api/organizations/{self.org_b.id}/external_group_references/{self.ref_b.id}/")
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_cannot_create_in_other_org_as_member(self):
        response = self.client.post(
            f"/api/organizations/{self.org_b.id}/external_group_references/",
            {
                "provider": "github",
                "provider_organization": "posthog",
                "external_id": "999",
                "slug": "hacked-team",
                "role": str(self.role_b.id),
            },
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_lookup_scoped_to_org(self):
        response = self.client.get(
            f"/api/organizations/{self.org_a.id}/external_group_references/lookup/"
            "?provider=github&provider_organization=other-org&slug=frontend-team"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIsNone(response.json()["reference"])

    def test_cannot_access_other_org_reference_by_id(self):
        response = self.client.delete(f"/api/organizations/{self.org_a.id}/external_group_references/{self.ref_b.id}/")
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
