"""Decide access requests and provision new tenant identities."""

from repody_common.keycloak import CLIENT_GROUP_PREFIX
from repody_core.app import tenants
from repody_core.app.ports import CoreStore
from repody_core.app.tenants import TenantDirectory
from repody_core.domain.errors import ConflictError, NotFoundError
from repody_core.schemas.access import AccessApproval, ApproveAccessRequest
from repody_core.schemas.tenants import TenantMemberInvite


async def approve(
    store: CoreStore,
    directory: TenantDirectory,
    request_id: str,
    *,
    actor_sub: str,
    decision: ApproveAccessRequest,
) -> AccessApproval:
    # Claim new -> provisioning in a short DB txn so Keycloak HTTP holds zero DB locks.
    request, lease_token = await store.claim_access_request_for_approval(request_id)
    account_id = f"{CLIENT_GROUP_PREFIX}{decision.slug}"
    try:
        existing = await directory.find_user(request.email)
        invited = None
        if existing is None:
            group, _ = await tenants.ensure_group(directory, account_id)
            first_name, _, last_name = request.name.partition(" ")
            invited = await tenants.invite_identity(
                directory,
                store,
                group,
                TenantMemberInvite(
                    email=request.email,
                    first_name=first_name,
                    last_name=last_name,
                    role=decision.role,
                ),
            )
            user_id = invited.user.id
        else:
            # A failed approval can leave a provisioned identity in Keycloak. Resuming
            # may use that identity, but never changes credentials or access on an existing user.
            group = await directory.group(account_id)
            if group is None:
                raise ConflictError("The email belongs to an existing Keycloak identity.")
            async with tenants.member_lease(store, existing.id):
                try:
                    await tenants.verify_managed_member(directory, group, existing.id)
                except NotFoundError as exc:
                    raise ConflictError("The existing identity is outside this tenant.") from exc
            user_id = existing.id
        approved = await store.approve_access_request(
            request_id,
            account_id=account_id,
            actor_sub=actor_sub,
            user_id=user_id,
            credits=decision.credits,
            invited=invited is not None,
            lease_token=lease_token,
        )
    except BaseException:
        await store.release_access_request_claim(request_id, lease_token=lease_token)
        raise
    return AccessApproval(request=approved, user_id=user_id, invited=invited)
