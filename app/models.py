"""ORM-модель payments: ровно поля раздела 4 PRD + CHECK-ограничения Data Model.

S1 (safeguard): не переименовывать и не добавлять колонки — в схему пишут
тикеты 03-06, читают тикеты 04, 06, 07, 11.
"""

import datetime
import enum
from typing import Optional

from sqlalchemy import CheckConstraint, Index
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class PaymentCategory(enum.StrEnum):
    """Категория платежа: русские ярлыки ровно из PRD (решение Q2)."""

    MORTGAGE = "ипотека"
    CREDIT = "кредит"
    SHARED_EXPENSES = "общие расходы"
    OTHER = "другое"


class PaymentType(enum.StrEnum):
    """Тип платежа: конечный (остаток/счетчик/дата конца) или бесконечный."""

    FINITE = "finite"
    INFINITE = "infinite"


class PaymentPeriodicity(enum.StrEnum):
    """Периодичность платежа."""

    MONTH = "month"
    YEAR = "year"
    WEEK = "week"
    NDAYS = "ndays"


class Base(DeclarativeBase):
    pass


def _in_clause(values: type[enum.StrEnum]) -> str:
    """Текст CHECK-ограничения «IN (...)» по значениям enum (единый источник)."""
    literals = ", ".join(f"'{value.value}'" for value in values)
    return f"IN ({literals})"


class Payment(Base):
    """Платеж реестра (таблица payments)."""

    __tablename__ = "payments"
    __table_args__ = (
        CheckConstraint(
            f"category {_in_clause(PaymentCategory)}",
            name="ck_payments_category",
        ),
        CheckConstraint(
            f"type {_in_clause(PaymentType)}",
            name="ck_payments_type",
        ),
        CheckConstraint(
            f"periodicity {_in_clause(PaymentPeriodicity)}",
            name="ck_payments_periodicity",
        ),
        CheckConstraint(
            "amount > 0",
            name="ck_payments_amount_positive",
        ),
        # ndays — только у periodicity='ndays', и тогда 1..365
        # (NULL-безопасно: в SQLite CHECK с результатом NULL не отклоняет строку)
        CheckConstraint(
            f"(periodicity = '{PaymentPeriodicity.NDAYS}' AND ndays IS NOT NULL "
            "AND ndays BETWEEN 1 AND 365) "
            f"OR (periodicity <> '{PaymentPeriodicity.NDAYS}' AND ndays IS NULL)",
            name="ck_payments_ndays",
        ),
        # remaining_balance / remaining_count / end_date — только у finite
        CheckConstraint(
            f"type = '{PaymentType.FINITE}' OR "
            "(remaining_balance IS NULL AND remaining_count IS NULL AND end_date IS NULL)",
            name="ck_payments_finite_fields",
        ),
        # индекс под ежедневный скан напоминаний (тикет 07)
        Index("ix_payments_active_next_due", "active", "next_due_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    category: Mapped[str]
    type: Mapped[str]
    periodicity: Mapped[str]
    ndays: Mapped[Optional[int]]
    amount: Mapped[int]
    first_due_date: Mapped[datetime.date]
    next_due_date: Mapped[datetime.date]
    last_reminded_for_date: Mapped[Optional[datetime.date]]
    remaining_balance: Mapped[Optional[int]]
    remaining_count: Mapped[Optional[int]]
    end_date: Mapped[Optional[datetime.date]]
    active: Mapped[bool] = mapped_column(default=True)
