"""Versioned personnel dictionaries and account-owned replacement rules."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
revision='0007_personnel_roles'
down_revision='0006_estate_dictionary'
branch_labels=None
depends_on=None
json_type=sa.JSON().with_variant(postgresql.JSONB(),'postgresql')

def upgrade():
    op.create_table('role_groups',sa.Column('id',sa.String(32),primary_key=True),sa.Column('user_id',sa.Integer(),sa.ForeignKey('users.id'),nullable=False),sa.Column('name',sa.String(200),nullable=False),sa.Column('source',sa.String(200),nullable=False),sa.Column('revision',sa.Integer(),nullable=False),sa.Column('data',json_type,nullable=False),sa.Column('updated_at',sa.String(40),nullable=False))
    op.create_index('ix_role_groups_user_id','role_groups',['user_id'])
    op.create_table('role_versions',sa.Column('id',sa.String(32),primary_key=True),sa.Column('group_id',sa.String(32),sa.ForeignKey('role_groups.id'),nullable=False),sa.Column('revision',sa.Integer(),nullable=False),sa.Column('data',json_type,nullable=False),sa.Column('action',sa.String(40),nullable=False),sa.Column('actor_id',sa.Integer(),nullable=False),sa.Column('actor_name',sa.String(100),nullable=False),sa.Column('created_at',sa.String(40),nullable=False),sa.UniqueConstraint('group_id','revision',name='uq_role_version'))
    op.create_index('ix_role_versions_group_id','role_versions',['group_id'])
    op.create_table('role_uploads',sa.Column('id',sa.String(32),primary_key=True),sa.Column('user_id',sa.Integer(),sa.ForeignKey('users.id'),nullable=False),sa.Column('kind',sa.String(20),nullable=False),sa.Column('name',sa.String(200),nullable=False),sa.Column('digest',sa.String(64),nullable=False),sa.Column('data',sa.LargeBinary()),sa.Column('created_at',sa.String(40),nullable=False))
    op.create_index('ix_role_uploads_user_id','role_uploads',['user_id'])
    op.create_table('role_receipts',sa.Column('id',sa.String(32),primary_key=True),sa.Column('user_id',sa.Integer(),sa.ForeignKey('users.id'),nullable=False),sa.Column('request_key',sa.String(100),nullable=False),sa.Column('digest',sa.String(64),nullable=False),sa.Column('result',json_type,nullable=False),sa.UniqueConstraint('user_id','request_key',name='uq_role_request'))
    op.create_index('ix_role_receipts_user_id','role_receipts',['user_id'])

def downgrade():
    raise RuntimeError('database downgrade is disabled: 人员字典和替换关系必须保留；回退应用镜像，不删除数据表')
