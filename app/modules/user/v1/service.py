from sqlmodel import Session

from app.modules.user.model import User
from app.modules.user.v1.schema import UserRead, UserUpdate


class UserService:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get_profile(self, user: User) -> UserRead:
        return UserRead.model_validate(user)

    def update_profile(self, user: User, data: UserUpdate) -> UserRead:
        changes = data.model_dump(exclude_unset=True)
        try:
            for field, value in changes.items():
                setattr(user, field, value)
            self.session.add(user)
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        self.session.refresh(user)
        return UserRead.model_validate(user)
