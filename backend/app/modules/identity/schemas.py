"""Authentication request bodies and the public user representation."""

import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from pydantic import BaseModel, Field, field_serializer, field_validator

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_CONTRACT_OFFSET = timezone(timedelta(hours=8))


@dataclass(frozen=True)
class CurrentUser:
    id: uuid.UUID
    email: str
    display_name: str
    role: str
    created_at: datetime


class RegisterIn(BaseModel):
    email: str
    password: str = Field(min_length=8)
    display_name: str = Field(min_length=1, max_length=40)

    @field_validator("email")
    @classmethod
    def _email(cls, value: str) -> str:
        return _normalize_email(value)

    @field_validator("display_name")
    @classmethod
    def _display_name(cls, value: str) -> str:
        name = value.strip()
        if not 1 <= len(name) <= 40:
            raise ValueError("invalid display name")
        return name


class LoginIn(BaseModel):
    email: str
    password: str

    @field_validator("email")
    @classmethod
    def _email(cls, value: str) -> str:
        return _normalize_email(value)

    @field_validator("password")
    @classmethod
    def _password(cls, value: str) -> str:
        if value == "":
            raise ValueError("invalid password")
        return value


class UserDTO(BaseModel):
    id: uuid.UUID
    email: str
    display_name: str
    role: str
    created_at: datetime

    @field_serializer("created_at")
    def serialize_created_at(self, value: datetime) -> str:
        return format_contract_time(value)


def user_dto(current: CurrentUser) -> UserDTO:
    return UserDTO(
        id=current.id,
        email=current.email,
        display_name=current.display_name,
        role=current.role,
        created_at=current.created_at,
    )


def format_contract_time(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(_CONTRACT_OFFSET).isoformat(timespec="seconds")


def _normalize_email(value: str) -> str:
    email = value.strip()
    if not email or len(email) > 320 or _EMAIL.fullmatch(email) is None:
        raise ValueError("invalid email")
    return email
