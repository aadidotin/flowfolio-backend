from typing import Annotated

from fastapi import APIRouter, Depends

from app.modules.auth.v1.dependency import CurrentUser
from app.modules.user.v1.dependency import get_user_service
from app.modules.user.v1.schema import UserRead, UserUpdate
from app.modules.user.v1.service import UserService

router = APIRouter()

Service = Annotated[UserService, Depends(get_user_service)]


@router.get(
    "/me",
    response_model=UserRead,
    summary="Get the current user's profile",
)
def read_me(current_user: CurrentUser, service: Service) -> UserRead:
    return service.get_profile(current_user)


@router.patch("/me", response_model=UserRead, summary="Update the current user's profile")
def update_me(payload: UserUpdate, current_user: CurrentUser, service: Service) -> UserRead:
    return service.update_profile(current_user, payload)
