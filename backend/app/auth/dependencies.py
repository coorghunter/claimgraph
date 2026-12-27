from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.auth.models import (
    AuthenticatedSession,
    AuthenticationError,
    UserRole,
)


_BEARER = HTTPBearer(auto_error=False)


def get_authenticated_session(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_BEARER),
) -> AuthenticatedSession:
    session = get_optional_authenticated_session(request, credentials)
    if session is None:
        raise _authentication_required()
    return session


def get_optional_authenticated_session(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_BEARER),
) -> AuthenticatedSession | None:
    if credentials is None:
        return None
    if credentials.scheme.casefold() != "bearer":
        raise _authentication_required()
    try:
        return request.app.state.identity_service.authenticate_access_token(
            credentials.credentials
        )
    except AuthenticationError:
        raise _authentication_required() from None


def get_claim_submission_identity(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_BEARER),
) -> AuthenticatedSession | None:
    if request.app.state.test_hook_enabled:
        return None
    return get_authenticated_session(request, credentials)


def require_admin(
    session: AuthenticatedSession = Depends(get_authenticated_session),
) -> AuthenticatedSession:
    if session.user.role is not UserRole.ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator role required",
        )
    return session


def require_authenticated_session(
    session: AuthenticatedSession | None,
) -> AuthenticatedSession:
    if session is None:
        raise _authentication_required()
    return session


def require_claim_access(
    request: Request,
    session: AuthenticatedSession,
    claim_id: str,
) -> None:
    if session.user.role is UserRole.ADMIN:
        return
    if not request.app.state.identity_service.has_claim_access(
        session.user.user_id,
        claim_id,
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Claim not found",
        )


def _authentication_required() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required",
        headers={"WWW-Authenticate": "Bearer"},
    )
