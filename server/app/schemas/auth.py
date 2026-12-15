from pydantic import BaseModel, Field, field_validator

from app.schemas.user import SettingsOut, UserOut, _validate_password


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)
    remember_me: bool = False


class ForgotPasswordRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)


class ResetPasswordRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    security_answer: str = Field(min_length=1, max_length=255)


class ConfirmResetRequest(BaseModel):
    reset_token: str = Field(min_length=1)
    new_password: str = Field(min_length=8, max_length=256)

    # C1：复用注册时的密码强度校验，防止「8 个空格」
    # 通过找回密码流程变成合法密码。
    _password_strong = field_validator("new_password")(_validate_password)


class AuthData(BaseModel):
    access_token: str
    expires_in: int
    user: UserOut
    settings: SettingsOut
