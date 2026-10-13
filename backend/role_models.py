"""Account-owned personnel groups with immutable revision and request receipts."""
from sqlalchemy import ForeignKey, Integer, JSON, LargeBinary, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from .db import Base

json_type = JSON().with_variant(JSONB(), 'postgresql')

class RoleGroup(Base):
    __tablename__ = 'role_groups'
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id'), index=True)
    name: Mapped[str] = mapped_column(String(200))
    source: Mapped[str] = mapped_column(String(200))
    revision: Mapped[int] = mapped_column(Integer, default=1)
    data: Mapped[dict] = mapped_column(json_type)
    updated_at: Mapped[str] = mapped_column(String(40))

class RoleVersion(Base):
    __tablename__ = 'role_versions'
    __table_args__ = (UniqueConstraint('group_id', 'revision', name='uq_role_version'),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    group_id: Mapped[str] = mapped_column(ForeignKey('role_groups.id'), index=True)
    revision: Mapped[int] = mapped_column(Integer)
    data: Mapped[dict] = mapped_column(json_type)
    action: Mapped[str] = mapped_column(String(40))
    actor_id: Mapped[int] = mapped_column(Integer)
    actor_name: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[str] = mapped_column(String(40))

class RoleUpload(Base):
    __tablename__ = 'role_uploads'
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id'), index=True)
    kind: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(200))
    digest: Mapped[str] = mapped_column(String(64))
    data: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    created_at: Mapped[str] = mapped_column(String(40))

class RoleReceipt(Base):
    __tablename__ = 'role_receipts'
    __table_args__ = (UniqueConstraint('user_id', 'request_key', name='uq_role_request'),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id'), index=True)
    request_key: Mapped[str] = mapped_column(String(100))
    digest: Mapped[str] = mapped_column(String(64))
    result: Mapped[dict] = mapped_column(json_type)
