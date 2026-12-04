"""ORM-модель payments: ровно поля раздела 4 PRD + CHECK-ограничения Data Model.

S1 (safeguard): не переименовывать и не добавлять колонки — в схему пишут
тикеты 03-06, читают тикеты 04, 06, 07, 11.
"""

import datetime
from typing import Optional

from sqlalchemy import CheckConstraint, Index
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Payment(Base):
    """Платеж реестра (таблица payments)."""

    __tablename__ = "payments"
    __table_args__ = (
        CheckConstraint(
            "category IN ('ипотека', 'кредит', 'общие расходы', 'другое')",
            name="ck_payments_category",
        ),
        CheckConstraint(
            "type IN ('finite', 'infinite')",
            name="ck_payments_type",
        ),
        CheckConstraint(
            "periodicity IN ('month', 'year', 'week', 'ndays')",
            name="ck_payments_periodicity",
        ),
        CheckConstraint(
            "amount > 0",
            name="ck_payments_amount_positive",
        ),
        # ndays — только у periodicity='ndays', и тогда 1..365
        # (NULL-безопасно: в SQLite CHECK с результатом NULL не отклоняет строку)
        CheckConstraint(
            "(periodicity = 'ndays' AND ndays IS NOT NULL AND ndays BETWEEN 1 AND 365) "
            "OR (periodicity <> 'ndays' AND ndays IS NULL)",
            name="ck_payments_ndays",
        ),
        # remaining_balance / remaining_count / end_date — только у finite
        CheckConstraint(
            "type = 'finite' OR "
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
