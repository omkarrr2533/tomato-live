from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, model_validator


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)


class Point(Input):
    lat: float = Field(ge=-90, le=90, strict=True)
    lng: float = Field(ge=-180, le=180, strict=True)


class Seed(Input):
    riders: int = Field(ge=0, le=500, strict=True)
    restaurants: int = Field(ge=0, le=100, strict=True)
    customers: int = Field(ge=0, le=500, strict=True)
    near: Point
    rider_capacity: int = Field(default=2, ge=1, le=10, strict=True)


class Item(Input):
    name: str = Field(min_length=1, max_length=100, validation_alias=AliasChoices("name", "item_id"))
    quantity: int = Field(default=1, ge=1, le=100, strict=True,
                          validation_alias=AliasChoices("quantity", "qty"))
    price: int = Field(gt=0, le=10_000_000, strict=True,
                       validation_alias=AliasChoices("price", "unit_price"))


class NewOrder(Input):
    restaurant_id: UUID
    delivery: Point = Field(validation_alias=AliasChoices(
        "delivery", "delivery_location", "dropoff", "dropoff_location", "delivery_address"))
    items: list[Item] = Field(default_factory=list, max_length=100)
    total: int | None = Field(default=None, gt=0, le=1_000_000_000, strict=True,
                              validation_alias=AliasChoices("total", "amount"))

    @model_validator(mode="after")
    def calculate(self):
        if self.items:
            cost = sum(item.quantity * item.price for item in self.items)
            if cost > 1_000_000_000 or self.total not in (None, cost):
                raise ValueError("Total does not match the items or is too large")
            self.total = cost
        if self.total is None:
            raise ValueError("Include a total in minor units or priced items")
        return self


Status = Literal["PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED"]


class Transition(Input):
    status: Status


class Payment(Input):
    order_id: UUID
    amount: int = Field(gt=0, strict=True, le=1_000_000_000)


class Webhook(Input):
    id: str = Field(min_length=1, max_length=200)
    type: Literal["payment.succeeded"]
    data: Payment


class Question(Input):
    order_id: UUID
    question: str = Field(min_length=1, max_length=500,
                          validation_alias=AliasChoices("question", "message", "query"))


class OrderView(BaseModel):
    id: UUID
    customer_id: UUID
    restaurant_id: UUID
    rider_id: UUID | None
    status: Status
    total: int
    paid: bool
    delivery: Point
    rider_location: Point | None
    eta_seconds: int | None
    created_at: datetime
    status_at: datetime
