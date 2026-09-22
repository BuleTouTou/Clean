"""Durable phone detection state; no credentials are stored here."""
from sqlalchemy import Boolean, Float, ForeignKey, Index, Integer, LargeBinary, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from .db import Base, json_type


class PhoneAccount(Base):
    __tablename__ = 'phone_accounts'
    id: Mapped[int] = mapped_column(primary_key=True)
    configured: Mapped[bool] = mapped_column(Boolean, default=False)
    unit_cents: Mapped[int] = mapped_column(default=5)
    limit_cents: Mapped[int] = mapped_column(default=0)
    used_cents: Mapped[int] = mapped_column(default=0)
    task_limit_cents: Mapped[int] = mapped_column(default=250000)
    qps: Mapped[int] = mapped_column(default=5)
    retention_days: Mapped[int] = mapped_column(default=30)
    next_call: Mapped[float] = mapped_column(Float, default=0)
    touch: Mapped[int] = mapped_column(default=0)
    events: Mapped[list] = mapped_column(json_type, default=list)
    provider_state: Mapped[str] = mapped_column(String(32), default='待验证')


class PhoneProviderAccount(Base):
    """Provider-scoped budget and throttle state; credentials stay in environment variables."""
    __tablename__ = 'phone_provider_accounts'
    provider: Mapped[str] = mapped_column(String(32), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    configured: Mapped[bool] = mapped_column(Boolean, default=False)
    provider_state: Mapped[str] = mapped_column(String(32), default='未配置')
    safe_reason: Mapped[str] = mapped_column(String(255), default='')
    unit_cents: Mapped[int] = mapped_column(default=0)
    limit_cents: Mapped[int] = mapped_column(default=0)
    used_cents: Mapped[int] = mapped_column(default=0)
    task_limit_cents: Mapped[int] = mapped_column(default=0)
    qps: Mapped[int] = mapped_column(default=1)
    next_call: Mapped[float] = mapped_column(Float, default=0)
    last_verified_at: Mapped[float | None] = mapped_column(Float)
    touch: Mapped[int] = mapped_column(default=0)
    events: Mapped[list] = mapped_column(json_type, default=list)


class PhoneTask(Base):
    __tablename__ = 'phone_tasks'
    __table_args__ = (UniqueConstraint('user_id', 'client_key'),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id'), index=True)
    client_key: Mapped[str] = mapped_column(String(80))
    original_name: Mapped[str] = mapped_column(String(255))
    source_report_id: Mapped[int | None] = mapped_column(Integer)
    source_id: Mapped[str] = mapped_column(String(32), default='')
    provider: Mapped[str] = mapped_column(String(32), default='ALIYUN', index=True)
    state: Mapped[str] = mapped_column(String(32), default='draft', index=True)
    sheet: Mapped[str] = mapped_column(String(255), default='')
    header_row: Mapped[int] = mapped_column(default=1)
    start_row: Mapped[int] = mapped_column(default=2)
    end_row: Mapped[int] = mapped_column(default=1)
    columns: Mapped[list] = mapped_column(json_type, default=list)
    headers: Mapped[list] = mapped_column(json_type, default=list)
    preview: Mapped[dict] = mapped_column(json_type, default=dict)
    events: Mapped[list] = mapped_column(json_type, default=list)
    reason: Mapped[str] = mapped_column(Text, default='')
    unit_cents: Mapped[int] = mapped_column(default=5)
    budget_cents: Mapped[int] = mapped_column(default=0)
    used_cents: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[float] = mapped_column(Float)
    updated_at: Mapped[float] = mapped_column(Float)
    started_at: Mapped[float | None] = mapped_column(Float)
    completed_at: Mapped[float | None] = mapped_column(Float)
    expires_at: Mapped[float] = mapped_column(Float, index=True)
    expired: Mapped[bool] = mapped_column(Boolean, default=False)


class PhoneRow(Base):
    __tablename__ = 'phone_rows'
    __table_args__ = (UniqueConstraint('task_id', 'row_index'),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    task_id: Mapped[str] = mapped_column(ForeignKey('phone_tasks.id', ondelete='CASCADE'), index=True)
    row_index: Mapped[int] = mapped_column(Integer)
    cells: Mapped[list] = mapped_column(json_type)


class PhoneNumber(Base):
    __tablename__ = 'phone_numbers'
    __table_args__ = (UniqueConstraint('task_id', 'phone'), Index('ix_phone_claim', 'task_id', 'status', 'available_at'))
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    task_id: Mapped[str] = mapped_column(ForeignKey('phone_tasks.id', ondelete='CASCADE'), index=True)
    phone: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(32), default='PENDING')
    reason: Mapped[str] = mapped_column(Text, default='')
    carrier: Mapped[str] = mapped_column(String(20), default='')
    detected_at: Mapped[float | None] = mapped_column(Float)
    available_at: Mapped[float] = mapped_column(Float, default=0)
    lease_until: Mapped[float] = mapped_column(Float, default=0)
    active_attempt: Mapped[str] = mapped_column(String(32), default='')
    throttle_retries: Mapped[int] = mapped_column(default=0)


class PhoneOccurrence(Base):
    __tablename__ = 'phone_occurrences'
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(ForeignKey('phone_tasks.id', ondelete='CASCADE'), index=True)
    row_id: Mapped[str] = mapped_column(ForeignKey('phone_rows.id', ondelete='CASCADE'), index=True)
    number_id: Mapped[str | None] = mapped_column(ForeignKey('phone_numbers.id', ondelete='CASCADE'), index=True)
    column_index: Mapped[int] = mapped_column(Integer)
    ordinal: Mapped[int] = mapped_column(Integer)
    local_status: Mapped[str] = mapped_column(String(32), default='')
    phone_masked: Mapped[str] = mapped_column(String(80), default='')


class PhoneAttempt(Base):
    __tablename__ = 'phone_attempts'
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    task_id: Mapped[str] = mapped_column(ForeignKey('phone_tasks.id', ondelete='CASCADE'), index=True)
    number_id: Mapped[str] = mapped_column(ForeignKey('phone_numbers.id', ondelete='CASCADE'), index=True)
    provider: Mapped[str] = mapped_column(String(32), default='ALIYUN', index=True)
    state: Mapped[str] = mapped_column(String(20), default='running')
    reserved_cents: Mapped[int] = mapped_column(Integer)
    code: Mapped[str] = mapped_column(String(120), default='')
    request_id: Mapped[str] = mapped_column(String(120), default='')
    started_at: Mapped[float] = mapped_column(Float)
    finished_at: Mapped[float | None] = mapped_column(Float)


class PhoneArtifact(Base):
    __tablename__ = 'phone_artifacts'
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    task_id: Mapped[str] = mapped_column(ForeignKey('phone_tasks.id', ondelete='CASCADE'), index=True)
    name: Mapped[str] = mapped_column(String(255))
    kind: Mapped[str] = mapped_column(String(20))
    object_key: Mapped[str] = mapped_column(Text, default='')
    payload: Mapped[bytes | None] = mapped_column(LargeBinary)
    snapshot: Mapped[dict] = mapped_column(json_type, default=dict)
    created_at: Mapped[float] = mapped_column(Float)
