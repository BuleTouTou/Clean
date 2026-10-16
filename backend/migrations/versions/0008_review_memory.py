"""Private source-scoped cleaning confirmations, additive and rollback safe."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
revision="0008_review_memory"
down_revision="0007_personnel_roles"
branch_labels=None
depends_on=None

def upgrade():
    jt=sa.JSON().with_variant(postgresql.JSONB(),"postgresql")
    op.create_table("review_memory_groups",sa.Column("id",sa.String(32),primary_key=True),sa.Column("user_id",sa.Integer(),sa.ForeignKey("users.id"),nullable=False),sa.Column("name",sa.String(100),nullable=False),sa.Column("revision",sa.Integer(),nullable=False),sa.Column("data",jt,nullable=False),sa.Column("updated_at",sa.String(40),nullable=False))
    op.create_index("ix_review_memory_groups_user_id","review_memory_groups",["user_id"])
    op.create_table("review_memory_events",sa.Column("id",sa.String(32),primary_key=True),sa.Column("group_id",sa.String(32),sa.ForeignKey("review_memory_groups.id"),nullable=False),sa.Column("revision",sa.Integer(),nullable=False),sa.Column("data",jt,nullable=False),sa.Column("created_at",sa.String(40),nullable=False))
    op.create_index("ix_review_memory_events_group_id","review_memory_events",["group_id"])

def downgrade():
    raise RuntimeError("database downgrade is disabled: 保留确认记忆和审计记录；回退应用镜像，不删除业务数据")
