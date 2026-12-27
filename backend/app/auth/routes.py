from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from app.auth.dependencies import get_authenticated_session, require_admin
from app.auth.models import (
    AuthenticatedSession,
    AuthenticationError,
    DuplicateUsernameError,
    InitialAdminAlreadyExistsError,
    InvalidAccountError,
    LastActiveAdminError,
    UserNotFoundError,
)
from app.auth.schemas import (
    BootstrapAdminRequest,
    ClaimAccessSummary,
    CreateUserRequest,
    GrantClaimAccessRequest,
    LoginRequest,
    LoginResponse,
    ResetPasswordRequest,
    UpdateUserRequest,
    UserSummary,
)


auth_router = APIRouter()


@auth_router.post(
    "/api/auth/bootstrap-admin",
    response_model=UserSummary,
    status_code=status.HTTP_201_CREATED,
)
def bootstrap_admin(
    request: Request,
    submission: BootstrapAdminRequest,
) -> UserSummary:
    if request.app.state.environment == "production":
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Not found",
        )
    try:
        user = request.app.state.identity_service.bootstrap_admin(
            submission.username,
            submission.password.get_secret_value(),
        )
    except InitialAdminAlreadyExistsError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Initial administrator is already configured",
        ) from None
    except DuplicateUsernameError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Username is unavailable",
        ) from None
    except InvalidAccountError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid account details",
        ) from None
    return UserSummary.model_validate(user)


@auth_router.post("/api/auth/login", response_model=LoginResponse)
def login(request: Request, submission: LoginRequest) -> LoginResponse:
    try:
        token = request.app.state.identity_service.login(
            submission.username,
            submission.password.get_secret_value(),
        )
    except AuthenticationError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password",
            headers={"WWW-Authenticate": "Bearer"},
        ) from None
    return LoginResponse(
        access_token=token.access_token,
        expires_in=token.expires_in,
    )


@auth_router.get("/api/auth/me", response_model=UserSummary)
def current_user(
    session: AuthenticatedSession = Depends(get_authenticated_session),
) -> UserSummary:
    return UserSummary.model_validate(session.user)


@auth_router.post(
    "/api/auth/logout",
    status_code=status.HTTP_204_NO_CONTENT,
)
def logout(
    request: Request,
    session: AuthenticatedSession = Depends(get_authenticated_session),
) -> Response:
    request.app.state.identity_service.revoke_session(session)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@auth_router.get("/api/admin/users", response_model=list[UserSummary])
def list_users(
    request: Request,
    _: AuthenticatedSession = Depends(require_admin),
) -> list[UserSummary]:
    return [
        UserSummary.model_validate(user)
        for user in request.app.state.identity_service.list_users()
    ]


@auth_router.post(
    "/api/admin/users",
    response_model=UserSummary,
    status_code=status.HTTP_201_CREATED,
)
def create_user(
    request: Request,
    submission: CreateUserRequest,
    _: AuthenticatedSession = Depends(require_admin),
) -> UserSummary:
    try:
        user = request.app.state.identity_service.create_user(
            submission.username,
            submission.password.get_secret_value(),
            submission.role,
        )
    except DuplicateUsernameError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Username is unavailable",
        ) from None
    except InvalidAccountError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid account details",
        ) from None
    return UserSummary.model_validate(user)


@auth_router.patch(
    "/api/admin/users/{user_id}",
    response_model=UserSummary,
)
def update_user(
    user_id: str,
    submission: UpdateUserRequest,
    request: Request,
    _: AuthenticatedSession = Depends(require_admin),
) -> UserSummary:
    try:
        user = request.app.state.identity_service.update_user(
            user_id,
            submission.role,
            submission.is_active,
        )
    except UserNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        ) from None
    except LastActiveAdminError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="At least one active administrator must remain",
        ) from None
    return UserSummary.model_validate(user)


@auth_router.post(
    "/api/admin/users/{user_id}/password",
    status_code=status.HTTP_204_NO_CONTENT,
)
def reset_user_password(
    user_id: str,
    submission: ResetPasswordRequest,
    request: Request,
    _: AuthenticatedSession = Depends(require_admin),
) -> Response:
    try:
        request.app.state.identity_service.reset_password(
            user_id,
            submission.password.get_secret_value(),
        )
    except UserNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        ) from None
    except InvalidAccountError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid password",
        ) from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@auth_router.get(
    "/api/admin/users/{user_id}/claim-access",
    response_model=list[ClaimAccessSummary],
)
def list_claim_access(
    user_id: str,
    request: Request,
    _: AuthenticatedSession = Depends(require_admin),
) -> list[ClaimAccessSummary]:
    if request.app.state.identity_service.get_user(user_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )
    assignments = request.app.state.identity_service.list_claim_access(user_id)
    return [
        ClaimAccessSummary.model_validate(assignment)
        for assignment in assignments
    ]


@auth_router.post(
    "/api/admin/users/{user_id}/claim-access",
    status_code=status.HTTP_204_NO_CONTENT,
)
def grant_claim_access(
    user_id: str,
    submission: GrantClaimAccessRequest,
    request: Request,
    admin: AuthenticatedSession = Depends(require_admin),
) -> Response:
    try:
        request.app.state.identity_service.grant_claim_access(
            user_id,
            submission.claim_id,
            admin.user.user_id,
        )
    except UserNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        ) from None
    except InvalidAccountError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid claim assignment",
        ) from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@auth_router.delete(
    "/api/admin/users/{user_id}/claim-access/{claim_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def revoke_claim_access(
    user_id: str,
    claim_id: str,
    request: Request,
    _: AuthenticatedSession = Depends(require_admin),
) -> Response:
    if request.app.state.identity_service.get_user(user_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )
    try:
        request.app.state.identity_service.revoke_claim_access(
            user_id,
            claim_id,
        )
    except InvalidAccountError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid claim assignment",
        ) from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)
