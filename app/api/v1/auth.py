from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.api.dependencies import get_auth_service, get_current_user
from app.api.schemas import (
    AUTH_REQUIRED,
    LoginRequest,
    LogoutResponse,
    TokenResponse,
    UserResponse,
    error_response,
)
from app.domain.exceptions import UnauthorizedException
from app.services.auth_service import AuthService

# Route cong khai (khong can token)
router = APIRouter(prefix="/auth", tags=["Auth"])

# Route can xac thuc, gan get_current_user o cap router
auth_protected_router = APIRouter(
    prefix="/auth",
    tags=["Auth"],
    dependencies=[Depends(get_current_user)],
    responses={401: AUTH_REQUIRED},
)


@router.post(
    "/login",
    response_model=TokenResponse,
    summary="Dang nhap",
    responses={401: error_response("Sai tên đăng nhập hoặc mật khẩu.")},
)
def login(payload: LoginRequest, auth_service: AuthService = Depends(get_auth_service)):
    """Dang nhap he thong va tra ve access token."""
    try:
        token, _ = auth_service.authenticate_user(payload.username, payload.password)
        return TokenResponse(access_token=token)
    except UnauthorizedException as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc))


@auth_protected_router.post("/logout", response_model=LogoutResponse, summary="Dang xuat")
def logout():
    """Xác nhận đăng xuất. JWT đã cấp vẫn còn hiệu lực đến khi hết hạn."""
    return {"message": "Dang xuat thanh cong"}


users_router = APIRouter(
    prefix="/users",
    tags=["Users"],
    dependencies=[Depends(get_current_user)],
    responses={401: AUTH_REQUIRED},
)


@users_router.get("/me", response_model=UserResponse, summary="Xem thong tin ca nhan")
def get_current_user_info(request: Request):
    """Xem thong tin chi tiet cua tai khoan dang dang nhap."""
    current_user = request.state.user
    return UserResponse(
        id=current_user.id,
        username=current_user.username,
        full_name=current_user.full_name,
        role=current_user.role,
        created_at=current_user.created_at,
    )
