"""Immutable source/version storage and independently retained user aliases."""
from __future__ import annotations

from sqlalchemy import Boolean, Float, ForeignKey, Integer, LargeBinary, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base, json_type


class DictionarySource(Base):
    __tablename__ = 'dictionary_sources'
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    # Compressed lossless source rows include every original unit row, including duplicates.
    data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    files: Mapped[dict] = mapped_column(json_type, nullable=False)
    counts: Mapped[dict] = mapped_column(json_type, nullable=False)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)


class DictionaryVersion(Base):
    __tablename__ = 'dictionary_versions'
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_id: Mapped[str] = mapped_column(ForeignKey('dictionary_sources.id'), nullable=False, index=True)
    overlays: Mapped[dict] = mapped_column(json_type, nullable=False)
    action: Mapped[str] = mapped_column(String(40), nullable=False)
    actor_id: Mapped[int | None] = mapped_column(Integer)
    actor_name: Mapped[str] = mapped_column(String(100), nullable=False, default='')
    restored_from: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)


class DictionaryHead(Base):
    __tablename__ = 'dictionary_head'
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    version_id: Mapped[int] = mapped_column(ForeignKey('dictionary_versions.id'), nullable=False)


class DictionaryEstate(Base):
    __tablename__ = 'dictionary_estates'
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    candidate_id: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    source_override: Mapped[str | None] = mapped_column(Text)
    override_base: Mapped[str] = mapped_column(Text, nullable=False, default='')
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)
    updated_by: Mapped[int | None] = mapped_column(Integer)


class DictionaryAlias(Base):
    __tablename__ = 'dictionary_aliases'
    __table_args__ = (UniqueConstraint('estate_id', 'value', name='uq_dictionary_alias_value'),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    estate_id: Mapped[str] = mapped_column(ForeignKey('dictionary_estates.id'), nullable=False, index=True)
    value: Mapped[str] = mapped_column(String(200), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)
    updated_by: Mapped[int | None] = mapped_column(Integer)


class DictionaryAudit(Base):
    __tablename__ = 'dictionary_audit'
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    estate_id: Mapped[str | None] = mapped_column(String(32), index=True)
    version_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(40), nullable=False)
    actor_id: Mapped[int | None] = mapped_column(Integer)
    actor_name: Mapped[str] = mapped_column(String(100), nullable=False)
    before: Mapped[dict] = mapped_column(json_type, nullable=False)
    after: Mapped[dict] = mapped_column(json_type, nullable=False)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)


class DictionaryImport(Base):
    __tablename__ = 'dictionary_imports'
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    base_version: Mapped[int] = mapped_column(Integer, nullable=False)
    data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    preview: Mapped[dict] = mapped_column(json_type, nullable=False)
    files: Mapped[dict] = mapped_column(json_type, nullable=False)
    published_version: Mapped[int | None] = mapped_column(Integer)
    restored_from: Mapped[int | None] = mapped_column(Integer)
    actor_id: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
