from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator


class ConversationMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)

    @field_validator("content")
    @classmethod
    def strip_content(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Message content cannot be empty")
        return value


class ChatRequest(BaseModel):
    video_id: str = Field(min_length=1, max_length=128)
    question: str = Field(min_length=1, max_length=2000)
    session_id: str | None = Field(default=None, min_length=1, max_length=128)
    history: list[ConversationMessage] = Field(default_factory=list, max_length=6)
    contextual: bool = True

    @field_validator("video_id", "question", "session_id")
    @classmethod
    def reject_whitespace(cls, value: str | None):
        if value is None:
            return value
        value = value.strip()
        if not value:
            raise ValueError("Field cannot be empty")
        return value

    @model_validator(mode="after")
    def validate_session_history(self):
        if self.history and not self.session_id:
            raise ValueError("session_id is required when history is provided")
        return self
