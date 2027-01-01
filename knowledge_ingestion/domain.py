"""Validation shared by extraction, financial review and publication."""

import re
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

TAGS = {
    "GENERAL",
    "TRAVEL",
    "HOTEL",
    "TRAIN",
    "FLIGHT",
    "LOCAL_TRANSPORT",
    "MEAL_ALLOWANCE",
}
FEES = TAGS - {"TRAVEL", "GENERAL"}


class Input(BaseModel):
    model_config = ConfigDict(
        extra="forbid", str_strip_whitespace=True, str_max_length=4000
    )


class Registration(Input):
    code: str = Field(pattern=r"^[\w.-]{1,60}$")
    title: str = Field(min_length=1, max_length=120)
    version: str = Field(min_length=1, max_length=40)
    kind: Literal["BASE", "SUPPLEMENT"] = "BASE"
    scope: str = Field(default="*", pattern=r"^(?:\*|[\w.-]{1,64})$")
    starts: date
    ends: date | None = None
    base_id: int | None = Field(default=None, gt=0)
    reuse: bool = False

    @model_validator(mode="after")
    def valid(self):
        if self.ends and self.ends <= self.starts:
            raise ValueError("截止边界须晚于生效日")
        if bool(self.base_id) != (self.kind == "SUPPLEMENT"):
            raise ValueError("只有补充通知须指定基础版本")
        return self


class Standard(Input):
    kind: Literal["CITY", "LIMIT", "SEAT"]
    expense: (
        Literal["HOTEL", "LOCAL_TRANSPORT", "MEAL_ALLOWANCE", "TRAIN", "FLIGHT"] | None
    ) = None
    province: str = ""
    city: str = ""
    tier: Literal["T1", "T2", "T3", "OTHER", ""] = ""

    grade: str = ""
    mode: Literal["CAP", "FIXED", "ACTUAL", ""] = ""
    fen: int | None = Field(default=None, strict=True, ge=0, le=10**11)
    unit: Literal["间夜", "人晚", "天", ""] = ""
    seat: str = ""

    @model_validator(mode="after")
    def validate_shape(self):
        if self.kind == "CITY":
            valid = (
                self.province
                and self.city
                and self.tier in {"T1", "T2", "T3"}
                and not (
                    self.expense
                    or self.grade
                    or self.mode
                    or self.unit
                    or self.seat
                    or self.fen is not None
                )
            )
        elif self.kind == "SEAT":
            valid = (
                self.expense in {"TRAIN", "FLIGHT"}
                and self.grade
                and self.seat
                and not (
                    self.fen is not None
                    or self.mode
                    or self.unit
                    or self.city
                    or self.province
                    or self.tier
                )
            )
        else:
            valid = (
                self.expense in {"HOTEL", "LOCAL_TRANSPORT", "MEAL_ALLOWANCE"}
                and self.grade
                and not self.province
                and not self.seat
                and self.mode
                and (self.mode == "ACTUAL") == (self.fen is None)
                and (
                    self.unit in ("间夜", "人晚")
                    if self.expense == "HOTEL"
                    else self.unit == "天"
                )
                and (
                    bool(self.tier) != bool(self.city)
                    if self.expense != "MEAL_ALLOWANCE"
                    else not self.tier and not self.city
                )
            )
        if (
            not valid
            or any(":" in x for x in (self.province, self.city, self.grade))
            or self.kind != "CITY"
            and not self.grades
        ):
            raise ValueError("标准的城市、职级、金额、单位或席别不完整")
        return self

    @property
    def grades(self):
        return {g.strip() for g in re.split(r"[,、/，]", self.grade) if g.strip()}

    def key(self):
        if self.kind == "CITY":
            return f"CITY:{self.province}:{self.city}"
        return f"{self.expense}:{self.grade}:{self.tier or self.city or '*'}"

    def describe(self):
        tiers = {
            "T1": "一线城市",
            "T2": "二线城市",
            "T3": "三线城市",
            "OTHER": "其他城市",
            "": self.city,
        }
        if self.kind == "CITY":
            return f"{self.province} {self.city if self.city != '*' else '其他城市'} 属于{tiers[self.tier]}"
        if self.kind == "SEAT":
            return f"{self.grade} {'火车' if self.expense == 'TRAIN' else '飞机'} {self.seat}"
        name = {
            "HOTEL": "住宿费",
            "MEAL_ALLOWANCE": "用餐补助",
            "LOCAL_TRANSPORT": "市内交通费",
        }[self.expense]
        amount = (
            "实报实销"
            if self.fen is None
            else f"{self.fen // 100}.{self.fen % 100:02d} 元/{self.unit}"
        )
        return f"{name} {self.grade} {tiers[self.tier]} {amount}"


class Link(Input):
    key: str = Field(min_length=1, max_length=256)
    kind: Literal[
        "REQUIRES", "EXCEPTION", "REFERENCE", "MATERIAL", "DEFINITION", "CONSTRAINT"
    ]


class Change(Input):
    action: Literal["ADD", "REPLACE", "REPEAL"]
    target: str = ""
    expiry: Literal["RESTORE", "END", ""] = ""

    @model_validator(mode="after")
    def valid(self):
        if bool(self.target) == (self.action == "ADD"):
            raise ValueError("替换或废止需要指定目标，新增应留空")
        return self


class Edit(Input):
    revision: int
    reason: str = Field(min_length=1)
    body: str = Field(min_length=1)
    included: bool
    tags: list[str]
    spec: Standard | None = None
    change: Change | None = None
    links: list[Link] = Field(default_factory=list)

    @model_validator(mode="after")
    def valid(self):
        if not set(self.tags) <= TAGS or (self.included and not self.tags):
            raise ValueError("请选择有效的费用范围")
        if len({(l.key, l.kind) for l in self.links}) != len(self.links):
            raise ValueError("请清除重复关联")
        if self.spec and self.spec.expense and self.spec.expense not in self.tags:
            raise ValueError("费用标签应包含标准适用类型")
        return self


class Decision(Input):
    revision: int
    reason: str = Field(min_length=1)
    carry: dict[str, Literal["KEEP", "MERGED", "DROP"]] = Field(default_factory=dict)


class QueryLine(Input):
    day: date
    fee: Literal["HOTEL", "TRAIN", "FLIGHT", "LOCAL_TRANSPORT", "MEAL_ALLOWANCE"]
    grade: str = Field(default="", max_length=80)
    city: str = Field(default="", max_length=80)


class Batch(Input):
    lines: list[QueryLine] = Field(min_length=1, max_length=100)


class ReleaseRequest(Input):
    request_id: str = Field(min_length=8, max_length=100)
    expected_release: int | None
    reason: str = Field(min_length=1)
    stop_from: date | None = None


def clean(text):
    return re.sub(r"\s+", "", text or "")
