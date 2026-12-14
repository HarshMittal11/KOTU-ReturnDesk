"""Request body schemas (pydantic v2, strict: "1" is not an int, true is not an int)."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

MAX_BIGINT = 2**63 - 1

TICKET_STATUSES = ("LODGED", "WAREHOUSE_PENDING", "TO_BE_REFUNDED", "CLOSED", "REJECTED")
RETURN_REASONS = ("WRONG_SIZE", "DEFECTIVE", "QUALITY_ISSUE", "OTHER")

Reason = Literal["WRONG_SIZE", "DEFECTIVE", "QUALITY_ISSUE", "OTHER"]


class _Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")


class StaffLoginIn(_Strict):
    email: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=256)


class TicketItemIn(_Strict):
    line_item_id: int = Field(gt=0, le=MAX_BIGINT)
    quantity: int = Field(ge=1, le=1_000_000)


class CreateTicketIn(_Strict):
    order_id: int = Field(gt=0, le=MAX_BIGINT)
    type: Literal["RETURN"]  # only RETURN is in scope; anything else is 422
    reason: Reason
    items: list[TicketItemIn] = Field(min_length=1, max_length=100)
    note: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def _unique_lines(self) -> "CreateTicketIn":
        ids = [i.line_item_id for i in self.items]
        if len(ids) != len(set(ids)):
            raise ValueError("each line_item_id may appear only once in items")
        return self


class TransitionIn(_Strict):
    to: Literal["LODGED", "WAREHOUSE_PENDING", "TO_BE_REFUNDED", "CLOSED", "REJECTED"]
    note: str | None = Field(default=None, max_length=1000)
