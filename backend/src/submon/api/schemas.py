from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, SecretStr


def _is_text(value: SecretStr) -> SecretStr:
    # JSON can hold half a surrogate pair, which cannot be encoded, and Pydantic lets it through.
    value.get_secret_value().encode()
    return value


class ErrorDetail(BaseModel):
    code: str
    message: str
    retryable: bool
    correlation_id: str


class ErrorBody(BaseModel):
    error: ErrorDetail


class PasswordBody(BaseModel):
    password: Annotated[SecretStr, AfterValidator(_is_text)]


class SessionState(BaseModel):
    state: Literal["setup", "signed_out", "signed_in"]
