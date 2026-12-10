"""Request and response bodies for sign-in and members."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from cedesk.helpdesk.domain.ai_features import AiState, FeatureState
from cedesk.helpdesk.domain.permissions import Access, Action, Role, Scope

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Email = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=3, max_length=254, pattern=r"^[^@\s]+@[^@\s]+$"
    ),
]
Password = Annotated[str, StringConstraints(min_length=1, max_length=128)]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SignInBody(Body):
    workspace: Annotated[str, StringConstraints(strip_whitespace=True, max_length=40)]
    email: Email
    password: Password


class MemberOut(BaseModel):
    id: UUID
    email: str
    name: str
    role: Role
    role_id: UUID | None = Field(default=None, description="Set when `role` is custom.")
    role_name: str | None = Field(default=None, description="The custom role's name.")
    is_active: bool
    two_factor: bool = Field(default=False, description="Uses two-step sign-in.")
    created_at: datetime


class AccessOut(BaseModel):
    """What the signed-in member may do: hide what they can't."""

    role: Role
    role_name: str = Field(description="For display: Admin, Agent, or the custom role's name.")
    actions: list[Action]
    scope: Scope = Field(
        description="all; team_edit (edits its team's tickets, views the rest); team_only "
        "(sees its team's tickets only)."
    )
    team_id: UUID | None
    team_name: str | None

    @classmethod
    def of(cls, access: Access) -> "AccessOut":
        return cls(
            role=access.role,
            role_name=access.label,
            actions=sorted(access.actions),
            scope=access.scope,
            team_id=access.team_id,
            team_name=access.team_name,
        )


class WorkspaceOut(BaseModel):
    id: UUID
    name: str
    slug: str | None


class SignedInOut(BaseModel):
    token: str = Field(description="Send as `Authorization: Bearer <token>`. Shown only once.")
    expires_at: datetime
    member_id: UUID
    role: Role
    password_expired: bool = Field(
        default=False,
        description="True: show the change-password screen. Until the password is changed, "
        "every route except GET /me, POST /me/password and sign-out answers 403 "
        "`PasswordExpired`.",
    )
    two_factor_required: bool = Field(
        default=False,
        description="True: ask for the code from the authenticator app and send it to "
        "POST /auth/2fa with this token within 10 minutes. Until then every other route "
        "answers 403 `TwoFactorRequired`.",
    )


class AiFeatureOut(BaseModel):
    state: FeatureState = Field(
        description="`available`; `locked` (no working Cevanos connection: show it with "
        "`reason` and, for Admins, a Connect Cevanos link); `no_access` (this person's role, "
        "or an API key, can't use it); `not_built` (planned, not in this version: don't draw "
        "a button); later `off` (AI switched off) and `paused` (Cevanos down or out of credits)."
    )
    reason: str | None = Field(default=None, description="What to show when not available.")


class MeOut(BaseModel):
    member: MemberOut
    workspace: WorkspaceOut
    access: AccessOut
    password_expired: bool = Field(
        default=False, description="True: only POST /me/password and sign-out work until then."
    )
    two_factor_setup_required: bool = Field(
        default=False,
        description="True: the workspace requires two-step sign-in and you haven't set it up; "
        "only /me, /me/2fa, /me/2fa/setup, /me/2fa/confirm and sign-out work until then.",
    )
    ai: bool = Field(
        default=False,
        description="True: the workspace has a working Cevanos connection, so the AI features "
        "can be used. False: show them locked (`ai_features`); their routes answer 409 "
        "`cevanos_not_connected`.",
    )
    ai_state: AiState = Field(
        default=AiState.not_connected,
        description="The workspace's AI state: `ok`, `not_connected`, `key_unreadable` (an "
        "Admin enters the Cevanos key again); later also `off`, `down`, `credits_exhausted`.",
    )
    ai_features: dict[str, AiFeatureOut] = Field(
        default_factory=dict,
        description="Every AI feature by key (summary, improve, translate, draft, orders, "
        "contact, ai_report, drafts_ahead, autonomy, ...), for the person asking. Show a built "
        "feature that isn't `available` disabled with its `reason` (e.g. \"Available with "
        'Cevanos"); skip `not_built` ones. The server refuses anything not available anyway.',
    )


class MemberPage(BaseModel):
    members: list[MemberOut]
    next_after: UUID | None = Field(description="Pass as `after` for the next page.")


class AddMemberBody(Body):
    email: Email
    name: Name
    role: Role
    role_id: UUID | None = Field(default=None, description="With role custom: which role.")
    password: Password = Field(description="A first password the member changes later.")


class ChangePasswordBody(Body):
    current_password: Password
    new_password: Password = Field(description="10 to 128 characters, not the current one.")


class ForgotPasswordBody(Body):
    workspace: Annotated[str, StringConstraints(strip_whitespace=True, max_length=40)]
    email: Email


class ResetWithLinkBody(Body):
    token: Annotated[str, StringConstraints(min_length=1, max_length=200)] = Field(
        description="From the link in the email: the part after `#token=`."
    )
    new_password: Password = Field(description="10 to 128 characters.")


class ResetPasswordBody(Body):
    new_password: Password = Field(
        description="10 to 128 characters. Give it to the member; they can change it later."
    )


class ChangeMemberBody(Body):
    name: Name | None = None
    role: Role | None = None
    role_id: UUID | None = Field(default=None, description="With role custom: which role.")
    is_active: bool | None = None


# Self-service sign-up

Slug = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=40)]


class SignupConfigOut(BaseModel):
    enabled: bool = Field(description="False: hide the sign-up link; the routes answer 404.")
    captcha_site_key: str | None = Field(
        default=None, description="Cloudflare Turnstile site key to show, when one is needed."
    )


class SignupBody(Body):
    workspace: Slug = Field(description="The address to sign in with, e.g. 'acme'.")
    workspace_name: Name = Field(description="Shown name, e.g. 'Acme Support'.")
    name: Name = Field(description="The person signing up, who becomes the first Admin.")
    email: Email
    password: Password
    captcha_token: Annotated[str, StringConstraints(max_length=2048)] | None = Field(
        default=None, description="The Turnstile token, when signup-config gave a site key."
    )


class SignupStartedOut(BaseModel):
    signup_id: UUID = Field(description="Send it back with the code (verify) or to resend.")
    code_expires_at: datetime
    resend_after: datetime = Field(description="When POST /auth/signup/resend is allowed.")


class SignupVerifyBody(Body):
    signup_id: UUID
    code: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20)]
    workspace: Slug | None = Field(
        default=None,
        description="A new address, only after a 409 slug_taken: the same code works again.",
    )


class SignupDoneOut(BaseModel):
    workspace: str = Field(description="The address to sign in with (POST /auth/sign-in).")


class SignupResendBody(Body):
    signup_id: UUID
