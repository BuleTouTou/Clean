"""Persist source dictionaries, immutable versions and permanent user alias rows."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0006_estate_dictionary'
down_revision = '0005_miaodayun_count'
branch_labels = None
depends_on = None
json_type = sa.JSON().with_variant(postgresql.JSONB(), 'postgresql')


def upgrade():
    op.create_table('dictionary_sources',
        sa.Column('id', sa.String(32), primary_key=True), sa.Column('data', sa.LargeBinary(), nullable=False),
        sa.Column('files', json_type, nullable=False), sa.Column('counts', json_type, nullable=False),
        sa.Column('created_at', sa.Float(), nullable=False))
    op.create_table('dictionary_versions',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column('source_id', sa.String(32), sa.ForeignKey('dictionary_sources.id'), nullable=False),
        sa.Column('overlays', json_type, nullable=False), sa.Column('action', sa.String(40), nullable=False),
        sa.Column('actor_id', sa.Integer()), sa.Column('actor_name', sa.String(100), nullable=False),
        sa.Column('restored_from', sa.Integer()), sa.Column('created_at', sa.Float(), nullable=False))
    op.create_index('ix_dictionary_versions_source_id', 'dictionary_versions', ['source_id'])
    op.create_table('dictionary_head', sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('version_id', sa.Integer(), sa.ForeignKey('dictionary_versions.id'), nullable=False))
    op.create_table('dictionary_estates', sa.Column('id', sa.String(32), primary_key=True),
        sa.Column('candidate_id', sa.String(20), nullable=False), sa.Column('revision', sa.Integer(), nullable=False),
        sa.Column('active', sa.Boolean(), nullable=False), sa.Column('source_override', sa.Text()),
        sa.Column('override_base', sa.Text(), nullable=False), sa.Column('updated_at', sa.Float(), nullable=False),
        sa.Column('updated_by', sa.Integer()))
    op.create_index('ix_dictionary_estates_candidate_id', 'dictionary_estates', ['candidate_id'])
    op.create_table('dictionary_aliases', sa.Column('id', sa.String(32), primary_key=True),
        sa.Column('estate_id', sa.String(32), sa.ForeignKey('dictionary_estates.id'), nullable=False),
        sa.Column('value', sa.String(200), nullable=False), sa.Column('active', sa.Boolean(), nullable=False),
        sa.Column('created_at', sa.Float(), nullable=False), sa.Column('updated_at', sa.Float(), nullable=False),
        sa.Column('updated_by', sa.Integer()),
        sa.UniqueConstraint('estate_id', 'value', name='uq_dictionary_alias_value'))
    op.create_index('ix_dictionary_aliases_estate_id', 'dictionary_aliases', ['estate_id'])
    op.create_table('dictionary_audit', sa.Column('id', sa.String(32), primary_key=True),
        sa.Column('estate_id', sa.String(32)), sa.Column('version_id', sa.Integer(), nullable=False),
        sa.Column('action', sa.String(40), nullable=False), sa.Column('actor_id', sa.Integer()),
        sa.Column('actor_name', sa.String(100), nullable=False), sa.Column('before', json_type, nullable=False),
        sa.Column('after', json_type, nullable=False), sa.Column('created_at', sa.Float(), nullable=False))
    op.create_index('ix_dictionary_audit_estate_id', 'dictionary_audit', ['estate_id'])
    op.create_index('ix_dictionary_audit_version_id', 'dictionary_audit', ['version_id'])
    op.create_table('dictionary_imports', sa.Column('id', sa.String(32), primary_key=True),
        sa.Column('base_version', sa.Integer(), nullable=False), sa.Column('data', sa.LargeBinary(), nullable=False),
        sa.Column('preview', json_type, nullable=False), sa.Column('files', json_type, nullable=False),
        sa.Column('published_version', sa.Integer()), sa.Column('restored_from', sa.Integer()),
        sa.Column('actor_id', sa.Integer()), sa.Column('created_at', sa.Float(), nullable=False))


def downgrade():
    raise RuntimeError('database downgrade is disabled: 楼盘字典用户别名必须保留；仅回退应用镜像，不允许删除字典数据库表。')
