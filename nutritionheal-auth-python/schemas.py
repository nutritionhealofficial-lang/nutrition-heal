from pydantic import BaseModel, ConfigDict, Field


class _Base(BaseModel):
    model_config = ConfigDict(populate_by_name=True)


class SendOtpIn(_Base):
    email: str = ""


class SignupIn(_Base):
    email: str = ""
    otp: str = ""
    password: str = ""
    confirm_password: str = Field("", alias="confirmPassword")
    remember_me: bool = Field(False, alias="rememberMe")


class LoginIn(_Base):
    email: str = ""
    password: str = ""
    remember_me: bool = Field(False, alias="rememberMe")


class ForgotPasswordIn(_Base):
    email: str = ""


class ResetPasswordIn(_Base):
    email: str = ""
    otp: str = ""
    new_password: str = Field("", alias="newPassword")
    confirm_password: str = Field("", alias="confirmPassword")
