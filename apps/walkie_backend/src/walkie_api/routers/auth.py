import typing as t

from fastapi import APIRouter, Depends, Response

from walkie_api.integrations import get_apple_verifier, get_mail_sender
from walkie_api.integrations.apple import AppleVerifier
from walkie_api.integrations.mail import MailSender
from walkie_api.routing import ContractRoute
from walkie_api.schemas.generated import (
    AppleSignInRequest,
    AuthResult,
    EmailCodeRequest,
    EmailCodeSent,
    EmailCodeVerifyRequest,
    RefreshRequest,
    RegistrationDeclineRequest,
    RegistrationRequest,
    Session,
)
from walkie_api.security import CurrentPrincipal, DbSession
from walkie_api.services import auth
from walkie_api.services.email_codes import LOGIN, issue_code

router = APIRouter(tags=["auth"], route_class=ContractRoute)

Apple = t.Annotated[AppleVerifier, Depends(get_apple_verifier)]
Mail = t.Annotated[MailSender, Depends(get_mail_sender)]


@router.post("/v1/auth/apple", response_model=AuthResult, response_model_exclude_none=True)
async def sign_in_with_apple(request: AppleSignInRequest, db: DbSession, apple: Apple) -> AuthResult:
    return await auth.sign_in_with_apple(db, apple, request)


@router.post("/v1/auth/email/codes", status_code=202, response_model=EmailCodeSent)
async def request_email_code(request: EmailCodeRequest, db: DbSession, mail: Mail) -> EmailCodeSent:
    return await issue_code(db, mail, LOGIN, str(request.email), request.device_id, request.request_id, None)


@router.post("/v1/auth/email/verify", response_model=AuthResult, response_model_exclude_none=True)
async def verify_email_code(request: EmailCodeVerifyRequest, db: DbSession) -> AuthResult:
    return await auth.sign_in_with_email(db, request)


@router.post("/v1/auth/registrations", status_code=201, response_model=Session)
async def complete_registration(request: RegistrationRequest, db: DbSession, response: Response) -> Session:
    session, created = await auth.complete_registration(db, request)
    if not created:
        response.status_code = 200
    return session


@router.post("/v1/auth/registrations/decline", status_code=204)
async def decline_registration(request: RegistrationDeclineRequest, db: DbSession) -> Response:
    await auth.decline_registration(db, request.registration_token)
    return Response(status_code=204)


@router.post("/v1/auth/refresh", response_model=Session)
async def refresh_session(request: RefreshRequest, db: DbSession) -> Session:
    return await auth.refresh_session(db, request.refresh_token)


@router.post("/v1/auth/logout", status_code=204)
async def logout(principal: CurrentPrincipal, db: DbSession) -> Response:
    await auth.logout(db, principal.session_id)
    return Response(status_code=204)
