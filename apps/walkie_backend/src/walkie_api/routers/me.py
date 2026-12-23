import typing as t

from fastapi import APIRouter, Depends, Response

from walkie_api.integrations import get_apple_verifier, get_mail_sender
from walkie_api.integrations.apple import AppleVerifier
from walkie_api.integrations.mail import MailSender
from walkie_api.routing import ContractRoute
from walkie_api.schemas.generated import (
    AppleSignInRequest,
    AuthMethods,
    EmailCodeRequest,
    EmailCodeSent,
    EmailCodeVerifyRequest,
    Me,
    MePatch,
    ProIntentRequest,
    ProStatus,
    ResumeState,
    Settings,
    SettingsPatch,
)
from walkie_api.security import CurrentUser, DbSession
from walkie_api.services import account
from walkie_api.services.email_codes import LINK, issue_code, normalize_email

router = APIRouter(tags=["me"], route_class=ContractRoute)

Apple = t.Annotated[AppleVerifier, Depends(get_apple_verifier)]
Mail = t.Annotated[MailSender, Depends(get_mail_sender)]


@router.get("/v1/me", response_model=Me, response_model_exclude_none=True)
async def get_me(user: CurrentUser, db: DbSession) -> Me:
    return await account.me(db, user)


@router.patch("/v1/me", response_model=Me, response_model_exclude_none=True)
async def update_me(patch: MePatch, user: CurrentUser, db: DbSession) -> Me:
    return await account.rename(db, user, patch.display_name)


@router.delete("/v1/me", status_code=204)
async def delete_me(user: CurrentUser, db: DbSession) -> Response:
    await account.delete_account(db, user)
    return Response(status_code=204)


@router.get("/v1/me/settings", response_model=Settings, response_model_exclude_none=True)
async def get_settings(user: CurrentUser, db: DbSession) -> Settings:
    return await account.get_settings_view(db, user)


@router.patch("/v1/me/settings", response_model=Settings, response_model_exclude_none=True)
async def update_settings(patch: SettingsPatch, user: CurrentUser, db: DbSession) -> Settings:
    return await account.patch_settings(db, user, patch)


@router.get("/v1/me/auth-methods", response_model=AuthMethods, response_model_exclude_none=True)
async def get_auth_methods(user: CurrentUser, db: DbSession) -> AuthMethods:
    return await account.auth_methods(db, user)


@router.post("/v1/me/auth-methods/apple", response_model=AuthMethods, response_model_exclude_none=True)
async def link_apple(request: AppleSignInRequest, user: CurrentUser, db: DbSession, apple: Apple) -> AuthMethods:
    return await account.link_apple(db, apple, user, request)


@router.post("/v1/me/auth-methods/email/codes", status_code=202, response_model=EmailCodeSent)
async def request_link_email_code(
    request: EmailCodeRequest, user: CurrentUser, db: DbSession, mail: Mail
) -> EmailCodeSent:
    await account.ensure_email_free(db, user, normalize_email(str(request.email)))
    return await issue_code(db, mail, LINK, str(request.email), request.device_id, request.request_id, user)


@router.post("/v1/me/auth-methods/email/verify", response_model=AuthMethods, response_model_exclude_none=True)
async def verify_link_email_code(
    request: EmailCodeVerifyRequest, user: CurrentUser, db: DbSession, mail: Mail
) -> AuthMethods:
    return await account.link_email(db, mail, user, str(request.email), request.code, request.device_id)


@router.post("/v1/me/second-method-prompt", status_code=204)
async def mark_second_method_prompt(user: CurrentUser, db: DbSession) -> Response:
    await account.mark_second_method_prompt(db, user)
    return Response(status_code=204)


@router.post("/v1/me/pro-intent", response_model=ProStatus, response_model_exclude_none=True)
async def register_pro_intent(request: ProIntentRequest, user: CurrentUser, db: DbSession) -> ProStatus:
    return await account.register_pro_intent(db, user, request)


@router.get("/v1/me/resume", response_model=ResumeState, response_model_exclude_none=True)
async def get_resume_state(user: CurrentUser, db: DbSession) -> ResumeState:
    return await account.resume_state(db, user)
