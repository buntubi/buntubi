"""
The developer platform's rules: who owns what, how much of it, which scopes an app or a key may
carry, and what an app needs before it goes live. The HTTP layer (web/developer.py) only parses
and answers; every decision is here.

Ownership is checked by query: an organization that is not the caller's is not found, the same answer
as one that does not exist.
"""

import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from urllib.parse import urlsplit
from zoneinfo import available_timezones

from authlib.oauth2.rfc6749 import list_to_scope, scope_to_list
from sqlalchemy import delete, func, select, update

from buntubi import plugins
from buntubi.config import get_settings
from buntubi.db import db, utcnow
from buntubi.models import (
    AccessTokenRecord,
    ApiKey,
    ApiProduct,
    AppReview,
    Client,
    Consent,
    Invitation,
    Organization,
    OrganizationMember,
    OrganizationTestUser,
    RefreshToken,
    Scope,
    User,
)
from buntubi.security.tokens import new_token
from buntubi.services import mail, webhooks
from buntubi.services.accounts import AccountError, normalize_email
from buntubi.services.credentials import issue_api_key, issue_client_secret
from buntubi.services.webhooks import Event, InvitationData

MAX_ORGANIZATIONS = 10
MAX_APPS = 20
MAX_TEST_USERS = 100
MAX_KEYS = 20
MAX_MEMBERS = 50

# What a developer's app may do. The device flow suits TVs and terminals; client credentials
# only a confidential app, which can keep a secret.
PUBLIC_GRANTS = ("authorization_code", "refresh_token", "urn:ietf:params:oauth:grant-type:device_code")
CONFIDENTIAL_GRANTS = (*PUBLIC_GRANTS, "client_credentials")


class PlatformError(AccountError):
    """A refusal the portal shows, by code; `status` is the HTTP answer."""

    def __init__(self, code: str, status: int = 400, **details: object) -> None:
        super().__init__(code)
        self.status = status
        self.details = details


# ── Developers ────────────────────────────────────────────────────────────────────────────────


def become_developer(user: User) -> None:
    if not user.email_verified:
        raise PlatformError("email_not_verified", 403)
    if user.developer_since is None:
        user.developer_since = utcnow()


def require_developer(user: User) -> None:
    # The platform's admins run it: its developer terms are not theirs to accept.
    if user.developer_since is None and not user.is_admin:
        raise PlatformError("terms_required", 403)


# ── Organizations and members ─────────────────────────────────────────────────────────────────

# What each organization role may do in the developer portal. Owners and admins act on every app
# of the organization; a portal role acts on the apps its membership lists, or all of them when
# it lists none. A guest is let into part of the organization by a product, never into the portal.
_ADMIN = frozenset(
    {
        "read",
        "edit_apps",
        "test_users",
        "sandbox_keys",
        "live_keys",
        "publish",
        "members",
        "settings",
        "billing",
    }
)
ROLE_ABILITIES: dict[str, frozenset[str]] = {
    "owner": _ADMIN | {"delete"},
    "admin": _ADMIN,
    "billing": frozenset({"read", "billing"}),
    "member": frozenset({"read"}),
    "guest": frozenset(),
}
# What a portal role adds to the organization role of a member or a billing person.
PORTAL_ABILITIES: dict[str, frozenset[str]] = {
    "developer": frozenset({"read", "edit_apps", "test_users", "sandbox_keys"}),
    "reviewer": frozenset({"read"}),
    "viewer": frozenset({"read"}),
}
PORTAL_ROLE_HOLDERS = ("member", "billing")
ALL_APPS_ROLES = ("owner", "admin")


def abilities(member: OrganizationMember) -> frozenset[str]:
    return ROLE_ABILITIES[member.role] | PORTAL_ABILITIES.get(member.portal_role or "", frozenset())


def can(member: OrganizationMember, ability: str) -> bool:
    return ability in abilities(member)


def _check_portal_role(role: str, portal_role: str | None) -> None:
    """Owners and admins hold every portal ability already, and a guest has no place in the portal."""
    if portal_role is not None and role not in PORTAL_ROLE_HOLDERS:
        raise PlatformError("portal_role_not_allowed", 422, role=role)


def sees_app(member: OrganizationMember, client: Client) -> bool:
    return member.role in ALL_APPS_ROLES or not member.app_ids or client.id in member.app_ids


def _uuid(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError:
        raise PlatformError("not_found", 404) from None


def parse_uuid(value: str) -> uuid.UUID:
    """An id from an address; one that is not an id is `not_found`, like one that does not exist."""
    return _uuid(value)


def memberships_of(user: User) -> list[OrganizationMember]:
    return list(
        db().scalars(
            select(OrganizationMember)
            .join(Organization, OrganizationMember.organization_id == Organization.id)
            .where(OrganizationMember.user_id == user.id)
            # The platform's own organization first, for the admins who belong to it.
            .order_by(Organization.is_platform.desc(), Organization.created_at)
        )
    )


def acting_membership(user: User, organization_id: uuid.UUID | str | None) -> OrganizationMember | None:
    """
    The person's place in an organization a token names: a membership in any role, a guest's too,
    while the organization is not suspended. None for anything else, an id that is not one included.
    """
    if organization_id is None:
        return None
    try:
        wanted = organization_id if isinstance(organization_id, uuid.UUID) else uuid.UUID(organization_id)
    except ValueError:
        return None
    member = db().scalar(
        select(OrganizationMember).where(
            OrganizationMember.user_id == user.id, OrganizationMember.organization_id == wanted
        )
    )
    if member is None or member.organization.is_suspended:
        return None
    return member


def organizations_to_act_in(user: User) -> list[OrganizationMember]:
    """The memberships a person may pick an organization from when an app requires one."""
    return [m for m in memberships_of(user) if not m.organization.is_suspended]


def membership(user: User, organization_id: str, ability: str | None = "read") -> OrganizationMember:
    """
    The caller's place in the organization. Someone outside it gets `not_found`, the same answer
    as an organization that does not exist; a member without the ability, `forbidden`. No ability
    asks only that they belong, in any role.
    """
    member = db().scalar(
        select(OrganizationMember).where(
            OrganizationMember.organization_id == _uuid(organization_id),
            OrganizationMember.user_id == user.id,
        )
    )
    if member is None:
        raise PlatformError("not_found", 404)
    if ability is not None and not can(member, ability):
        raise PlatformError("forbidden", 403, role=member.role)
    return member


def organization_of(user: User, organization_id: str, ability: str = "read") -> Organization:
    return membership(user, organization_id, ability).organization


def writable(organization: Organization) -> Organization:
    if organization.is_suspended:
        raise PlatformError("organization_suspended", 403)
    return organization


def checked_time_zone(zone: str | None) -> str | None:
    """An IANA time zone, or none; anything else is refused."""
    if zone is None or zone == "":
        return None
    if zone not in available_timezones():
        raise PlatformError("invalid_time_zone", 400)
    return zone


def create_organization(
    user: User,
    name: str,
    description: str,
    support_email: str | None,
    time_zone: str | None = None,
    app: uuid.UUID | None = None,
) -> Organization:
    """
    A new organization owned by `user`. `app`, the client whose token asked for it, is linked
    before the creation event is written, so it hears of it: its count of the organization's
    events starts at that one rather than at the next.
    """
    owned = db().scalar(
        select(func.count())
        .select_from(OrganizationMember)
        .where(OrganizationMember.user_id == user.id, OrganizationMember.role == "owner")
    )
    if (owned or 0) >= MAX_ORGANIZATIONS:
        raise PlatformError("too_many_organizations", 409, limit=MAX_ORGANIZATIONS)
    organization = Organization(
        name=name,
        description=description,
        support_email=normalize_email(support_email) if support_email else None,
        time_zone=checked_time_zone(time_zone),
    )
    organization.members.append(OrganizationMember(user_id=user.id, role="owner"))
    db().add(organization)
    db().flush()
    if app is not None:
        webhooks.link(app, organization.id)
    webhooks.organization_changed(
        organization, Event.ORGANIZATION_CREATED, owner=webhooks.member_data(organization.members[0])
    )
    plugins.emit("organization.created", {"organization": str(organization.id), "owner": str(user.id)})
    return organization


def owners_of(organization: Organization) -> list[OrganizationMember]:
    return [m for m in organization.members if m.role == "owner"]


# Given for a setting a change leaves as it is.
UNCHANGED = object()


def update_organization(
    member: OrganizationMember,
    name: str | None = None,
    description: str | None = None,
    support_email: str | None | object = UNCHANGED,
    time_zone: str | None | object = UNCHANGED,
) -> Organization:
    """Changes what was given; the member needs the settings ability, the organization must run."""
    if not can(member, "settings"):
        raise PlatformError("forbidden", 403, role=member.role)
    organization = writable(member.organization)
    if name is not None:
        organization.name = name
    if description is not None:
        organization.description = description
    if support_email is not UNCHANGED:
        organization.support_email = str(support_email).lower() if support_email else None
    if time_zone is not UNCHANGED:
        organization.time_zone = checked_time_zone(time_zone)  # type: ignore[arg-type]
    webhooks.organization_changed(organization, Event.ORGANIZATION_UPDATED)
    return organization


def delete_organization(member: OrganizationMember) -> None:
    """Deletes it with everything it holds; an owner's to do, never the platform's own."""
    if not can(member, "delete"):
        raise PlatformError("forbidden", 403, role=member.role)
    organization = member.organization
    if organization.is_platform:
        raise PlatformError("platform_organization", 409)
    forget_organization(organization)


def forget_organization(organization: Organization) -> None:
    """Deletes it, its products told first: every way of deleting one comes through here."""
    webhooks.organization_changed(organization, Event.ORGANIZATION_DELETED)
    db().delete(organization)


def transfer_ownership(actor: OrganizationMember, member: OrganizationMember) -> None:
    """An owner hands ownership to another member, and stays on as an admin. Never to a guest."""
    if actor.role != "owner":
        raise PlatformError("forbidden", 403, role=actor.role)
    if member.organization_id != actor.organization_id or member.id == actor.id:
        raise PlatformError("not_found", 404)
    if member.role == "guest":
        raise PlatformError("guest_cannot_own", 422)
    writable(actor.organization)
    previous = member.role
    member.role = "owner"
    member.portal_role = None
    actor.role = "admin"
    db().flush()
    for changed, before in ((member, previous), (actor, "owner")):
        webhooks.member_changed(changed, Event.MEMBER_ROLE_CHANGED, previous_role=before)


def _app_ids(organization: Organization, client_ids: list[str]) -> list[uuid.UUID]:
    """The apps a membership is limited to, from their public client ids; all must be this organization's."""
    if not client_ids:
        return []
    found = {
        c.client_id: c.id
        for c in db().scalars(
            select(Client).where(Client.organization_id == organization.id, Client.client_id.in_(client_ids))
        )
    }
    unknown = sorted(set(client_ids) - set(found))
    if unknown:
        raise PlatformError("unknown_app", 422, apps=unknown)
    return [found[c] for c in client_ids]


def _check_role_change(actor: OrganizationMember, role: str) -> None:
    """Only an owner makes or unmakes an owner."""
    if role == "owner" and actor.role != "owner":
        raise PlatformError("forbidden", 403, role=actor.role)


def add_member(
    actor: OrganizationMember, email: str, role: str, portal_role: str | None, client_ids: list[str]
) -> OrganizationMember:
    """Adds someone who already has an account, by email."""
    organization = actor.organization
    _check_role_change(actor, role)
    _check_portal_role(role, portal_role)
    if len(organization.members) >= MAX_MEMBERS:
        raise PlatformError("too_many_members", 409, limit=MAX_MEMBERS)
    user = db().scalar(select(User).where(User.email == normalize_email(email)))
    if user is None or user.disabled_at is not None:
        raise PlatformError("no_such_account", 422)
    # The platform's apps are the admins' to change: the admin role is the way in.
    if organization.is_platform and not user.is_admin:
        raise PlatformError("platform_members_are_admins", 422)
    if any(m.user_id == user.id for m in organization.members):
        raise PlatformError("already_member", 409)
    member = OrganizationMember(
        user_id=user.id, role=role, portal_role=portal_role, app_ids=_app_ids(organization, client_ids)
    )
    organization.members.append(member)
    db().flush()
    webhooks.member_changed(member, Event.MEMBER_ADDED)
    return member


# How long an invitation waits for its account.
INVITATION_TTL = timedelta(days=14)

_INVITE_TEXT = {
    "fr": (
        "{inviter} vous invite à rejoindre {organization}",
        [
            "{inviter} vous invite à rejoindre {organization} sur {platform}.",
            "Créez votre compte avec cette adresse : vous ferez partie de l’organisation"
            " dès votre première connexion.",
            "L’invitation reste valable 14 jours. Si vous ne l’attendiez pas, ignorez ce message.",
        ],
        "Créer mon compte",
    ),
    "en": (
        "{inviter} invites you to join {organization}",
        [
            "{inviter} invites you to join {organization} on {platform}.",
            "Create your account with this address: you will be part of the organization"
            " from your first sign-in.",
            "The invitation is valid for 14 days. If you did not expect it, ignore this message.",
        ],
        "Create my account",
    ),
}


def pending_invitations(organization: Organization) -> list[Invitation]:
    now = utcnow()
    return [i for i in organization.invitations if i.accepted_at is None and i.expires_at > now]


def invite(
    actor: OrganizationMember,
    email: str,
    role: str,
    portal_role: str | None,
    client_ids: list[str],
    signup_url: str,
) -> Invitation:
    """
    Asks someone without an account to join, by email. An earlier invitation to the same
    address is renewed rather than doubled.
    """
    organization = actor.organization
    _check_role_change(actor, role)
    _check_portal_role(role, portal_role)
    if organization.is_platform:
        raise PlatformError("platform_members_are_admins", 422)
    address = normalize_email(email)
    pending = pending_invitations(organization)
    if len(organization.members) + len(pending) >= MAX_MEMBERS:
        raise PlatformError("too_many_members", 409, limit=MAX_MEMBERS)
    invitation = next((i for i in organization.invitations if i.email == address), None)
    if invitation is None:
        invitation = Invitation(email=address)
        organization.invitations.append(invitation)
    invitation.role = role
    invitation.portal_role = portal_role
    invitation.app_ids = _app_ids(organization, client_ids)
    invitation.invited_by_id = actor.user_id
    invitation.created_at = utcnow()
    invitation.expires_at = utcnow() + INVITATION_TTL
    invitation.accepted_at = None
    db().flush()
    inviter = actor.user
    subject, lines, action = _INVITE_TEXT.get(inviter.locale, _INVITE_TEXT["fr"])
    names = {
        "inviter": inviter.name or inviter.email,
        "organization": organization.name,
        "platform": get_settings().brand_name or "",
    }
    text, page = mail.render(
        subject.format(**names), [line.format(**names) for line in lines], link=(action, signup_url)
    )
    mail.send(mail.Message(address, subject.format(**names), text, page))
    return invitation


def withdraw_invitation(organization: Organization, invitation_id: str) -> Invitation:
    key = _uuid(invitation_id)
    invitation = next((i for i in organization.invitations if i.id == key), None)
    if invitation is None:
        raise PlatformError("not_found", 404)
    organization.invitations.remove(invitation)
    db().flush()
    return invitation


def accept_invitations(user: User) -> list[Organization]:
    """
    The organizations this account was invited to, joined now: its address is proven, so the
    invitations waiting for it are its own. Called on every verified sign-in.
    """
    if not user.email_verified:
        return []
    now = utcnow()
    waiting = db().scalars(
        select(Invitation).where(
            Invitation.email == user.email, Invitation.accepted_at.is_(None), Invitation.expires_at > now
        )
    )
    joined = []
    for invitation in waiting:
        organization = invitation.organization
        invitation.accepted_at = now
        if any(m.user_id == user.id for m in organization.members):
            continue
        member = OrganizationMember(
            user_id=user.id,
            role=invitation.role,
            portal_role=invitation.portal_role,
            app_ids=list(invitation.app_ids),
        )
        organization.members.append(member)
        db().flush()
        webhooks.emit(
            organization.id,
            Event.INVITATION_ACCEPTED,
            {
                "invitation": InvitationData(
                    id=str(invitation.id), email=invitation.email, role=invitation.role
                )
            },
        )
        webhooks.member_changed(member, Event.MEMBER_ADDED)
        joined.append(organization)
    db().flush()
    return joined


def member_of(organization: Organization, member_id: str) -> OrganizationMember:
    key = _uuid(member_id)
    member = next((m for m in organization.members if m.id == key), None)
    if member is None:
        raise PlatformError("not_found", 404)
    return member


class _Keep:
    """Given for `portal_role` when a change leaves it as it is."""


KEEP = _Keep()


def change_member(
    actor: OrganizationMember,
    member: OrganizationMember,
    role: str | None,
    client_ids: list[str] | None,
    portal_role: str | None | _Keep = KEEP,
) -> None:
    new_role = role if role is not None else member.role
    if isinstance(portal_role, _Keep):
        # A role that holds none drops the portal role it had: an admin has every ability anyway.
        new_portal = member.portal_role if new_role in PORTAL_ROLE_HOLDERS else None
    else:
        new_portal = portal_role
    _check_portal_role(new_role, new_portal)
    previous = member.role
    if new_role != member.role:
        _check_role_change(actor, new_role)
        if member.role == "owner":
            _check_role_change(actor, "owner")
            if len(owners_of(member.organization)) == 1:
                raise PlatformError("last_owner", 409)
        member.role = new_role
    member.portal_role = new_portal
    if client_ids is not None:
        member.app_ids = _app_ids(member.organization, client_ids)
    db().flush()
    # The portal's own role and app list are the portal's: products hear of the role only.
    if member.role != previous:
        webhooks.member_changed(member, Event.MEMBER_ROLE_CHANGED, previous_role=previous)
    _cut_member_access(member.organization)


def remove_member(actor: OrganizationMember, member: OrganizationMember) -> None:
    """Takes someone out; anyone may leave, except the last owner."""
    organization = member.organization
    if member.id != actor.id:
        if not can(actor, "members"):
            raise PlatformError("forbidden", 403, role=actor.role)
        if member.role == "owner":
            _check_role_change(actor, "owner")
    if member.role == "owner" and len(owners_of(organization)) == 1:
        raise PlatformError("last_owner", 409)
    webhooks.member_changed(member, Event.MEMBER_REMOVED)
    organization.members.remove(member)
    db().flush()
    _cut_member_access(organization)


def _cut_member_access(organization: Organization) -> None:
    """Someone who left, or lost an app, keeps nothing for the organization's sandbox apps."""
    for client in apps_of(organization):
        cut_sandbox_access(client)


# ── Scopes ────────────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ScopeCheck:
    granted: list[str]
    sensitive: list[str] = field(default_factory=list)


def check_scopes(requested: list[str], *, for_key: bool, held: list[str] | None = None) -> ScopeCheck:
    """
    The catalog decides: an unknown or restricted scope is refused. An app asks for sign-in scopes
    and platform scopes; a key, being server to server, only platform scopes. A deprecated scope
    stays with whoever `held` it and goes to nobody new.
    """
    wanted = sorted(set(requested))
    rows = {s.name: s for s in db().scalars(select(Scope).where(Scope.name.in_(wanted)))}
    unknown = [name for name in wanted if name not in rows]
    if unknown:
        raise PlatformError("unknown_scope", 422, scopes=unknown)
    kept = set(held or [])
    deprecated = [name for name in wanted if rows[name].deprecated_at is not None and name not in kept]
    if deprecated:
        raise PlatformError("deprecated_scope", 422, scopes=deprecated)
    # Only the console gives a restricted scope; an app editing its scopes keeps the ones it has.
    restricted = [name for name in wanted if rows[name].sensitivity == "restricted" and name not in kept]
    if restricted:
        raise PlatformError("restricted_scope", 422, scopes=restricted)
    if for_key:
        not_platform = [name for name in wanted if not rows[name].resource]
        if not_platform:
            raise PlatformError("not_a_platform_scope", 422, scopes=not_platform)
    return ScopeCheck(wanted, [name for name in wanted if rows[name].sensitivity == "sensitive"])


# ── The platform organization ─────────────────────────────────────────────────────────────────


def platform_organization() -> Organization:
    """
    The organization holding the platform's own apps, made on first use. Every admin is one of
    its owners, so the console's apps are managed on the same pages as anyone's.
    """
    organization = db().scalar(select(Organization).where(Organization.is_platform.is_(True)))
    if organization is None:
        # Named after the deployment's brand, as people see it in the portal.
        name = get_settings().brand_name or "Platform"
        organization = Organization(name=name, description="The platform's own apps.", is_platform=True)
        db().add(organization)
        db().flush()
    for admin in db().scalars(select(User).where(User.roles.contains(["admin"]))):
        join_platform(admin, organization)
    return organization


def join_platform(admin: User, organization: Organization | None = None) -> None:
    """Makes an admin an owner of the platform organization; nothing if they are one already."""
    organization = organization or db().scalar(select(Organization).where(Organization.is_platform.is_(True)))
    if organization is None:
        return
    if any(m.user_id == admin.id for m in organization.members):
        return
    member = OrganizationMember(user_id=admin.id, role="owner")
    organization.members.append(member)
    db().flush()
    webhooks.member_changed(member, Event.MEMBER_ADDED)


def grant_admin(user: User) -> None:
    """The admin role: the console, and an owner's seat in the platform organization."""
    if not user.is_admin:
        user.roles = [*user.roles, "admin"]
    join_platform(user)


def revoke_admin(user: User) -> None:
    """Takes the roles and the platform seat away; the admin API refuses the account from its next call."""
    user.roles = [role for role in user.roles if role not in ("admin", "superadmin")]
    leave_platform(user)


def leave_platform(user: User) -> None:
    """Takes a former admin out of the platform organization."""
    seats = db().scalars(
        select(OrganizationMember).where(
            OrganizationMember.user_id == user.id,
            OrganizationMember.organization_id.in_(select(Organization.id).where(Organization.is_platform)),
        )
    )
    for seat in seats:
        webhooks.member_changed(seat, Event.MEMBER_REMOVED)
    db().execute(
        delete(OrganizationMember).where(
            OrganizationMember.user_id == user.id,
            OrganizationMember.organization_id.in_(select(Organization.id).where(Organization.is_platform)),
        )
    )


# ── API products ──────────────────────────────────────────────────────────────────────────────


def products(*, offered: bool = False) -> list[ApiProduct]:
    """The catalog; `offered` leaves out what a plugin deprecated, for apps choosing products."""
    query = select(ApiProduct).order_by(ApiProduct.position, ApiProduct.slug)
    if offered:
        query = query.where(ApiProduct.deprecated_at.is_(None))
    return list(db().scalars(query))


def scopes_by_product(*, offered: bool = False) -> dict[str, list[Scope]]:
    grouped: dict[str, list[Scope]] = {}
    query = select(Scope).where(Scope.product.is_not(None)).order_by(Scope.name)
    if offered:
        query = query.where(Scope.deprecated_at.is_(None))
    for scope in db().scalars(query):
        assert scope.product is not None
        grouped.setdefault(scope.product, []).append(scope)
    return grouped


def approval_of(scopes: list[Scope]) -> str:
    """What adding a product takes: `none`, an app `review` for a sensitive scope, or `restricted`."""
    sensitivities = {scope.sensitivity for scope in scopes}
    if "restricted" in sensitivities:
        return "restricted"
    return "review" if "sensitive" in sensitivities else "none"


def checked_products(slugs: list[str]) -> list[str]:
    wanted = sorted(set(slugs))
    known = set(db().scalars(select(ApiProduct.slug).where(ApiProduct.slug.in_(wanted))))
    unknown = [slug for slug in wanted if slug not in known]
    if unknown:
        raise PlatformError("unknown_product", 422, products=unknown)
    return wanted


# ── Apps ──────────────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class NewApp:
    name: str
    client_type: str
    redirect_uris: list[str]
    post_logout_redirect_uris: list[str]
    scopes: list[str]
    grant_types: list[str]
    homepage_url: str | None = None
    privacy_url: str | None = None
    terms_url: str | None = None
    brand: dict[str, object] = field(default_factory=dict)
    kind: str = "web"
    description: str = ""
    category: str = ""
    platforms: list[str] = field(default_factory=list)
    products: list[str] = field(default_factory=list)
    organization_usage: str = "none"


def apps_of(organization: Organization, member: OrganizationMember | None = None) -> list[Client]:
    """The organization's apps; with a member, only those the member works on."""
    apps = db().scalars(
        select(Client).where(Client.organization_id == organization.id).order_by(Client.created_at)
    )
    return [c for c in apps if member is None or sees_app(member, c)]


def app_of(user: User, client_id: str, ability: str = "read") -> tuple[Client, OrganizationMember]:
    """An app the caller works on, and their membership; any other app is not found."""
    found = (
        db()
        .execute(
            select(Client, OrganizationMember)
            .join(OrganizationMember, OrganizationMember.organization_id == Client.organization_id)
            .where(Client.client_id == client_id, OrganizationMember.user_id == user.id)
        )
        .first()
    )
    if found is None:
        raise PlatformError("not_found", 404)
    client, member = found[0], found[1]
    if not sees_app(member, client):
        raise PlatformError("not_found", 404)
    if not can(member, ability):
        raise PlatformError("forbidden", 403, role=member.role)
    return client, member


def create_app(member: OrganizationMember, data: NewApp) -> tuple[Client, str | None]:
    organization = member.organization
    count = (
        db().scalar(select(func.count()).select_from(Client).where(Client.organization_id == organization.id))
        or 0
    )
    if count >= MAX_APPS:
        raise PlatformError("too_many_apps", 409, limit=MAX_APPS)
    scopes = check_scopes(["openid", *data.scopes], for_key=False)
    confidential = data.client_type == "confidential"
    allowed = CONFIDENTIAL_GRANTS if confidential else PUBLIC_GRANTS
    if not set(data.grant_types) <= set(allowed):
        raise PlatformError("grant_not_allowed", 422, allowed=list(allowed))
    # No redirect address yet is allowed: the create flow leaves it to the credentials page, and
    # the checklist asks for it before the app can go live. Authorize refuses any address that is
    # not registered, so an app without one cannot sign anyone in meanwhile.
    client = Client(
        client_id=f"app_{new_token()[:22]}",
        organization_id=organization.id,
        name=data.name,
        client_type=data.client_type,
        environment="sandbox",
        redirect_uris=data.redirect_uris,
        post_logout_redirect_uris=data.post_logout_redirect_uris,
        grant_types=data.grant_types,
        scope=list_to_scope(scopes.granted),
        token_endpoint_auth_method="client_secret_basic" if confidential else "none",
        first_party=False,
        homepage_url=data.homepage_url,
        privacy_url=data.privacy_url,
        terms_url=data.terms_url,
        brand=data.brand,
        kind=data.kind,
        description=data.description,
        category=data.category,
        platforms=sorted(set(data.platforms)),
        products=checked_products(data.products),
        organization_usage=data.organization_usage,
    )
    refusal = plugins.scope_refusal(client, scopes.granted)
    if refusal:
        raise PlatformError("scope_refused", 422, reason=refusal)
    db().add(client)
    secret = issue_client_secret(client) if confidential else None
    db().flush()
    # A member limited to some apps keeps the one they just made.
    if member.app_ids and member.role not in ALL_APPS_ROLES:
        member.app_ids = [*member.app_ids, client.id]
    plugins.emit("app.created", {"app": client.client_id, "organization": str(organization.id)})
    return client, secret


def set_redirect_uris(client: Client, uris: list[str]) -> None:
    """
    The authorization code flow needs somewhere to send the code back to. A reviewed live app
    that adds an address on a host its review did not see goes back to review: its sign-in
    could otherwise be pointed at another site after approval. New paths on a reviewed host do
    not; nor do the platform's own apps, which are never reviewed.
    """
    if "authorization_code" in client.grant_types and not uris:
        raise PlatformError("redirect_uri_required", 422)
    client.redirect_uris = uris
    new_hosts = redirect_hosts(uris) - set(client.approved_redirect_hosts)
    if client.is_live and client.review_status == "approved" and not never_reviewed(client) and new_hosts:
        _back_to_review(client)


def redirect_hosts(uris: list[str]) -> set[str]:
    return {(urlsplit(uri).hostname or "").lower() for uri in uris} - {""}


def _back_to_review(client: Client) -> None:
    """A live app changed what its review approved: out of live use until reviewed again."""
    client.environment = "sandbox"
    client.review_status = "pending"
    cut_sandbox_access(client)


def set_app_scopes(client: Client, scopes: list[str]) -> None:
    checked = check_scopes(["openid", *scopes], for_key=False, held=scope_to_list(client.scope) or [])
    refusal = plugins.scope_refusal(client, checked.granted)
    if refusal:
        raise PlatformError("scope_refused", 422, reason=refusal)
    client.scope = list_to_scope(checked.granted)
    # Consent follows the app: a scope it no longer holds leaves its people's consent too, so
    # holding it again asks them again.
    for record in db().scalars(select(Consent).where(Consent.client_id == client.id)):
        record.scopes = [s for s in record.scopes if s in checked.granted]
    # A live app that adds a sensitive scope its own review did not approve goes back to review.
    unapproved = set(checked.sensitive) - set(client.approved_scopes)
    if client.is_live and unapproved and not never_reviewed(client):
        _back_to_review(client)


def missing_for_live(client: Client, organization: Organization) -> list[str]:
    """What a live app must show its users: where it lives, its policies, its face, a contact."""
    missing = [
        name
        for name, value in (
            ("homepage_url", client.homepage_url),
            ("privacy_url", client.privacy_url),
            ("terms_url", client.terms_url),
            ("logo", client.brand.get("logo")),
            ("support_email", organization.support_email),
        )
        if not value
    ]
    return missing


@dataclass(frozen=True)
class Check:
    """One line of an app's way to live: `done`, `warn` (needs attention) or `todo`."""

    key: str
    state: str
    # What is missing, or the scopes concerned.
    items: list[str] = field(default_factory=list)
    # Publishing refuses while it is not done.
    required: bool = False
    # Words for a line a plugin added ({"fr": ..., "en": ...}); the provider's own lines have
    # theirs in the portal.
    label: dict[str, str] | None = None


def _check(key: str, missing: list[str], *, required: bool = False) -> Check:
    return Check(key, "todo" if missing else "done", missing, required)


@dataclass(frozen=True)
class Overview:
    # draft, in_review, changes_requested or live
    stage: str
    checks: list[Check]
    # live: approved for live users; waiting: sensitive, until a review; sandbox: all of them
    scopes: dict[str, list[str]]


def overview(client: Client, organization: Organization) -> Overview:
    """
    Where an app stands and what it needs before going live: its stage, the checklist, and its
    scopes split into those approved for live, those still waiting for a review, and the sandbox.
    """
    live_missing = missing_for_live(client, organization)
    scopes = scope_to_list(client.scope) or []
    sensitive = check_scopes(scopes, for_key=False, held=scopes).sensitive
    waiting = sorted(set(sensitive) - set(client.approved_scopes))
    checks = [
        _check(
            "basic_info",
            [
                n
                for n, v in (("description", client.description), ("logo", client.brand.get("logo")))
                if not v
            ],
        ),
        _check(
            "policies",
            [n for n in ("homepage_url", "privacy_url", "terms_url") if n in live_missing],
            required=True,
        ),
        _check("support_email", [n for n in ("support_email",) if n in live_missing], required=True),
    ]
    checks.insert(1, _check("products", [] if client.products else ["products"]))
    if "authorization_code" in client.grant_types:
        checks.insert(
            1, _check("redirect_uri", [] if client.redirect_uris else ["redirect_uris"], required=True)
        )
    if waiting:
        checks.append(Check("permissions", "warn", waiting))
    else:
        checks.append(Check("permissions", "done"))
    for extra in plugins.live_checks(client):
        checks.append(Check(extra.key, extra.state, extra.items, extra.required, extra.label.as_dict()))
    review = {"pending": "warn", "rejected": "warn", "approved": "done"}.get(client.review_status, "todo")
    checks.append(Check("review", "done" if client.is_live else review, [client.review_status]))
    stage = (
        "live"
        if client.is_live
        else {"pending": "in_review", "rejected": "changes_requested"}.get(client.review_status, "draft")
    )
    return Overview(
        stage,
        checks,
        {
            "live": [s for s in scopes if s not in waiting] if client.is_live else [],
            "waiting": waiting,
            "sandbox": scopes,
        },
    )


def publish(
    client: Client,
    organization: Organization,
    submitter: User | None = None,
    justifications: dict[str, str] | None = None,
    instructions: str = "",
) -> str:
    """
    Asks for the app to go live. Public scopes only: live at once. A sensitive scope: pending,
    until the platform owner approves it, with a review recording why each scope is needed and
    how to try the app. Sent again while pending, it updates that review. Returns the app's
    state afterwards.
    """
    if client.is_live:
        return "live"
    missing = missing_for_live(client, organization)
    if missing:
        raise PlatformError("missing_for_live", 422, fields=missing)
    # A plugin's required line on the checklist holds the app back as the provider's own do.
    unmet = [check.key for check in plugins.live_checks(client) if check.required and check.state != "done"]
    if unmet:
        raise PlatformError("plugin_checks", 422, checks=unmet)
    held = scope_to_list(client.scope) or []
    sensitive = check_scopes(held, for_key=False, held=held).sensitive
    # Each app is reviewed for its own sensitive scopes, whatever its organization's other apps got.
    waiting = sorted(set(sensitive) - set(client.approved_scopes))
    if not waiting:
        client.environment = "live"
        return "live"
    given = {scope: text.strip() for scope, text in (justifications or {}).items() if scope in waiting}
    unexplained = [scope for scope in waiting if not given.get(scope)]
    if unexplained:
        raise PlatformError("justification_required", 422, scopes=unexplained)
    review = open_review(client) or AppReview(client_id=client.id)
    review.submitted_at = utcnow()
    review.submitted_by_id = submitter.id if submitter else None
    review.scopes = waiting
    review.justifications = given
    review.instructions = instructions.strip()
    db().add(review)
    client.review_status = "pending"
    return "pending"


# ── Reviews and suspensions (the platform owner's side) ────────────────────────────────────────────────


def open_review(client: Client) -> AppReview | None:
    """The app's review still waiting for an answer, if any."""
    return db().scalar(
        select(AppReview).where(AppReview.client_id == client.id, AppReview.decision == "pending")
    )


def reviews_of(client: Client) -> list[AppReview]:
    """The app's reviews, the latest first."""
    return list(
        db().scalars(
            select(AppReview).where(AppReview.client_id == client.id).order_by(AppReview.submitted_at.desc())
        )
    )


def pending_reviews() -> list[Client]:
    return list(
        db().scalars(select(Client).where(Client.review_status == "pending").order_by(Client.updated_at))
    )


def review(client: Client, reviewer: User, approve: bool, note: str) -> None:
    """
    The platform owner's answer. Approving puts the app live and approves its sensitive scopes
    for the organization.
    """
    if client.review_status != "pending" or client.organization is None:
        raise PlatformError("not_pending", 409)
    client.review_status = "approved" if approve else "rejected"
    client.review_note = note
    client.reviewed_at = utcnow()
    client.reviewed_by_id = reviewer.id
    # An app put pending before reviews were kept has no row: the decision makes one.
    record = open_review(client) or AppReview(client_id=client.id, submitted_at=client.updated_at)
    record.decision = client.review_status
    record.note = note
    record.decided_at = client.reviewed_at
    record.decided_by_id = reviewer.id
    db().add(record)
    if approve:
        held = scope_to_list(client.scope) or []
        sensitive = check_scopes(held, for_key=False, held=held).sensitive
        client.approved_scopes = sorted(set(client.approved_scopes) | set(sensitive))
        client.approved_redirect_hosts = sorted(redirect_hosts(client.redirect_uris))
        # The organization's list is what its live API keys may carry: keys belong to it, not to an app.
        organization = client.organization
        organization.approved_scopes = sorted(set(organization.approved_scopes) | set(sensitive))
        client.environment = "live"
    plugins.emit(
        "app.approved" if approve else "app.rejected",
        {"app": client.client_id, "organization": str(client.organization.id), "note": note},
    )


def suspend(organization: Organization, reason: str) -> None:
    """Stops the organization at once: its apps get no new tokens, and the ones they hold are revoked."""
    if organization.is_platform:
        raise PlatformError("platform_organization", 409)
    organization.suspended_at = organization.suspended_at or utcnow()
    organization.suspended_reason = reason
    for client in apps_of(organization):
        _revoke_tokens(client)
    webhooks.organization_changed(organization, Event.ORGANIZATION_SUSPENDED)
    plugins.emit("organization.suspended", {"organization": str(organization.id), "reason": reason})


def remove_test_user(organization: Organization, email: str) -> None:
    """Takes someone off the sandbox; whatever they hold for its sandbox apps ends now."""
    address = normalize_email(email)
    organization.test_users = [row for row in organization.test_users if row.email != address]
    db().flush()
    for client in apps_of(organization):
        cut_sandbox_access(client)


def restore(organization: Organization) -> None:
    organization.suspended_at = None
    organization.suspended_reason = None
    webhooks.organization_changed(organization, Event.ORGANIZATION_RESTORED)
    plugins.emit("organization.restored", {"organization": str(organization.id)})


# ── Test users ────────────────────────────────────────────────────────────────────────────────


def add_test_user(organization: Organization, email: str) -> OrganizationTestUser:
    address = normalize_email(email)
    existing = db().scalar(
        select(OrganizationTestUser).where(
            OrganizationTestUser.organization_id == organization.id, OrganizationTestUser.email == address
        )
    )
    if existing is not None:
        return existing
    if len(organization.test_users) >= MAX_TEST_USERS:
        raise PlatformError("too_many_test_users", 409, limit=MAX_TEST_USERS)
    row = OrganizationTestUser(email=address)
    organization.test_users.append(row)
    return row


def is_test_user(organization: Organization, user: User) -> bool:
    return any(row.email == user.email for row in organization.test_users)


def never_reviewed(client: Client) -> bool:
    """The platform's own apps (first-party, or of the platform organization): never reviewed,
    so the review rules on scopes and redirect hosts do not apply to them."""
    return is_trusted(client) or bool(client.organization and client.organization.is_platform)


def scope_became_sensitive(name: str) -> list[Client]:
    """
    A scope that needed nothing now needs a review (an admin changed it, or a plugin's new
    version did): live apps holding it without their own approval go back to review, as if they
    had just asked for it.
    """
    sent = []
    for client in db().scalars(select(Client).where(Client.environment == "live")):
        held = scope_to_list(client.scope) or []
        if name in held and name not in client.approved_scopes and not never_reviewed(client):
            _back_to_review(client)
            sent.append(client)
    return sent


def is_trusted(client: Client) -> bool:
    """One of the platform's own apps: first-party, which only an admin sets. A client with no
    organization predates the platform organization and counts as one."""
    return bool(client.first_party) or client.organization is None


def may_sign_in(client: Client, user: User) -> bool:
    """
    A sandbox app is for the members who work on it and the organization's test users; a live app,
    or one of the platform's own, for anyone.
    """
    organization = client.organization
    if organization is None or is_trusted(client) or client.is_live:
        return True
    member = next((m for m in organization.members if m.user_id == user.id), None)
    return (member is not None and sees_app(member, client)) or is_test_user(organization, user)


def cut_sandbox_access(client: Client) -> None:
    """
    Ends what a sandbox app holds for people it no longer admits (a test user removed, a live app
    back in the sandbox): their refresh tokens and access tokens for it, revoked now. An API that
    introspects sees it at once; one that only checks signatures, when the access token expires.
    """
    if is_trusted(client) or client.is_live:
        return
    holders = set(
        db().scalars(
            select(RefreshToken.user_id).where(
                RefreshToken.client_id == client.id, RefreshToken.revoked_at.is_(None)
            )
        )
    ) | set(
        db().scalars(
            select(AccessTokenRecord.user_id).where(
                AccessTokenRecord.client_id == client.id,
                AccessTokenRecord.revoked_at.is_(None),
                AccessTokenRecord.user_id.is_not(None),
            )
        )
    )
    refused = [
        user.id
        for user in db().scalars(select(User).where(User.id.in_(holders)))
        if not may_sign_in(client, user)
    ]
    if refused:
        _revoke_tokens(client, refused)


def _revoke_tokens(client: Client, user_ids: list[uuid.UUID] | None = None) -> None:
    """Revokes a client's refresh and access tokens: everyone's, or these users'."""
    now = utcnow()
    for model in (RefreshToken, AccessTokenRecord):
        query = update(model).where(model.client_id == client.id, model.revoked_at.is_(None))
        if user_ids is not None:
            query = query.where(model.user_id.in_(user_ids))
        db().execute(query.values(revoked_at=now))


def is_verified(client: Client) -> bool:
    """What consent tells the user: live, so reviewed where its scopes needed it. Platform apps are."""
    return is_trusted(client) or client.is_live


# ── API keys ──────────────────────────────────────────────────────────────────────────────────


def keys_of(organization: Organization) -> list[ApiKey]:
    return list(
        db().scalars(
            select(ApiKey).where(ApiKey.organization_id == organization.id).order_by(ApiKey.created_at)
        )
    )


def create_key(
    member: OrganizationMember, name: str, environment: str, scopes: list[str]
) -> tuple[ApiKey, str]:
    if not can(member, "live_keys" if environment == "live" else "sandbox_keys"):
        raise PlatformError("forbidden", 403, role=member.role)
    organization = member.organization
    active = [key for key in keys_of(organization) if key.is_active(utcnow())]
    if len(active) >= MAX_KEYS:
        raise PlatformError("too_many_keys", 409, limit=MAX_KEYS)
    checked = check_scopes(scopes, for_key=True)
    # A live key carries a sensitive scope only once the organization was approved for it.
    unapproved = sorted(set(checked.sensitive) - set(organization.approved_scopes))
    if environment == "live" and unapproved:
        raise PlatformError("review_required", 422, scopes=unapproved)
    return issue_api_key(organization, environment, name, checked.granted, member.user_id)


def key_of(organization: Organization, key_id: str) -> ApiKey:
    try:
        key = uuid.UUID(key_id)
    except ValueError:
        raise PlatformError("not_found", 404) from None
    row = db().scalar(select(ApiKey).where(ApiKey.id == key, ApiKey.organization_id == organization.id))
    if row is None:
        raise PlatformError("not_found", 404)
    return row
