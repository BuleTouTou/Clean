"""Memory persistence metadata; importing it must not initialize application services."""
from .db import Base, json_type
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy import String, Integer, ForeignKey

class MemoryGroup(Base):
    __tablename__ = "review_memory_groups"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    revision: Mapped[int] = mapped_column(Integer)
    data: Mapped[dict] = mapped_column(json_type)
    updated_at: Mapped[str] = mapped_column(String(40))

class MemoryEvent(Base):
    __tablename__ = "review_memory_events"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    group_id: Mapped[str] = mapped_column(ForeignKey("review_memory_groups.id"), index=True)
    revision: Mapped[int] = mapped_column(Integer)
    data: Mapped[dict] = mapped_column(json_type)
    created_at: Mapped[str] = mapped_column(String(40))

