"""Frozen v0.2.0 schema: phone tasks, attempts, artifacts and account budget."""
from alembic import op, context
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
revision = '0003_phone_detection'
down_revision = '0002_users_and_report_ownership'
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if context.is_offline_mode() or not sa.inspect(bind).has_table('phone_accounts'):
        op.create_table('phone_accounts',
            sa.Column('id', sa.Integer(), nullable=False, primary_key=True),
            sa.Column('configured', sa.Boolean(), nullable=False, primary_key=False),
            sa.Column('unit_cents', sa.Integer(), nullable=False, primary_key=False),
            sa.Column('limit_cents', sa.Integer(), nullable=False, primary_key=False),
            sa.Column('used_cents', sa.Integer(), nullable=False, primary_key=False),
            sa.Column('task_limit_cents', sa.Integer(), nullable=False, primary_key=False),
            sa.Column('qps', sa.Integer(), nullable=False, primary_key=False),
            sa.Column('retention_days', sa.Integer(), nullable=False, primary_key=False),
            sa.Column('next_call', sa.Float(), nullable=False, primary_key=False),
            sa.Column('touch', sa.Integer(), nullable=False, primary_key=False),
            sa.Column('events', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False, primary_key=False),
            sa.Column('provider_state', sa.String(length=32), nullable=False, primary_key=False),
        )
    if context.is_offline_mode() or not sa.inspect(bind).has_table('phone_tasks'):
        op.create_table('phone_tasks',
            sa.Column('id', sa.String(length=32), nullable=False, primary_key=True),
            sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=False, primary_key=False),
            sa.Column('client_key', sa.String(length=80), nullable=False, primary_key=False),
            sa.Column('original_name', sa.String(length=255), nullable=False, primary_key=False),
            sa.Column('source_report_id', sa.Integer(), nullable=True, primary_key=False),
            sa.Column('source_id', sa.String(length=32), nullable=False, primary_key=False),
            sa.Column('state', sa.String(length=32), nullable=False, primary_key=False),
            sa.Column('sheet', sa.String(length=255), nullable=False, primary_key=False),
            sa.Column('header_row', sa.Integer(), nullable=False, primary_key=False),
            sa.Column('start_row', sa.Integer(), nullable=False, primary_key=False),
            sa.Column('end_row', sa.Integer(), nullable=False, primary_key=False),
            sa.Column('columns', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False, primary_key=False),
            sa.Column('headers', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False, primary_key=False),
            sa.Column('preview', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False, primary_key=False),
            sa.Column('events', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False, primary_key=False),
            sa.Column('reason', sa.Text(), nullable=False, primary_key=False),
            sa.Column('unit_cents', sa.Integer(), nullable=False, primary_key=False),
            sa.Column('budget_cents', sa.Integer(), nullable=False, primary_key=False),
            sa.Column('used_cents', sa.Integer(), nullable=False, primary_key=False),
            sa.Column('created_at', sa.Float(), nullable=False, primary_key=False),
            sa.Column('updated_at', sa.Float(), nullable=False, primary_key=False),
            sa.Column('started_at', sa.Float(), nullable=True, primary_key=False),
            sa.Column('completed_at', sa.Float(), nullable=True, primary_key=False),
            sa.Column('expires_at', sa.Float(), nullable=False, primary_key=False),
            sa.Column('expired', sa.Boolean(), nullable=False, primary_key=False),
            sa.UniqueConstraint('user_id', 'client_key'),
        )
        op.create_index('ix_phone_tasks_expires_at', 'phone_tasks', ['expires_at'], unique=False)
        op.create_index('ix_phone_tasks_state', 'phone_tasks', ['state'], unique=False)
        op.create_index('ix_phone_tasks_user_id', 'phone_tasks', ['user_id'], unique=False)
    if context.is_offline_mode() or not sa.inspect(bind).has_table('phone_rows'):
        op.create_table('phone_rows',
            sa.Column('id', sa.String(length=32), nullable=False, primary_key=True),
            sa.Column('task_id', sa.String(length=32), sa.ForeignKey('phone_tasks.id', ondelete='CASCADE'), nullable=False, primary_key=False),
            sa.Column('row_index', sa.Integer(), nullable=False, primary_key=False),
            sa.Column('cells', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False, primary_key=False),
            sa.UniqueConstraint('task_id', 'row_index'),
        )
        op.create_index('ix_phone_rows_task_id', 'phone_rows', ['task_id'], unique=False)
    if context.is_offline_mode() or not sa.inspect(bind).has_table('phone_numbers'):
        op.create_table('phone_numbers',
            sa.Column('id', sa.String(length=32), nullable=False, primary_key=True),
            sa.Column('task_id', sa.String(length=32), sa.ForeignKey('phone_tasks.id', ondelete='CASCADE'), nullable=False, primary_key=False),
            sa.Column('phone', sa.String(length=20), nullable=False, primary_key=False),
            sa.Column('status', sa.String(length=32), nullable=False, primary_key=False),
            sa.Column('reason', sa.Text(), nullable=False, primary_key=False),
            sa.Column('carrier', sa.String(length=20), nullable=False, primary_key=False),
            sa.Column('detected_at', sa.Float(), nullable=True, primary_key=False),
            sa.Column('available_at', sa.Float(), nullable=False, primary_key=False),
            sa.Column('lease_until', sa.Float(), nullable=False, primary_key=False),
            sa.Column('active_attempt', sa.String(length=32), nullable=False, primary_key=False),
            sa.Column('throttle_retries', sa.Integer(), nullable=False, primary_key=False),
            sa.UniqueConstraint('task_id', 'phone'),
        )
        op.create_index('ix_phone_claim', 'phone_numbers', ['task_id', 'status', 'available_at'], unique=False)
        op.create_index('ix_phone_numbers_task_id', 'phone_numbers', ['task_id'], unique=False)
    if context.is_offline_mode() or not sa.inspect(bind).has_table('phone_occurrences'):
        op.create_table('phone_occurrences',
            sa.Column('id', sa.Integer(), nullable=False, primary_key=True),
            sa.Column('task_id', sa.String(length=32), sa.ForeignKey('phone_tasks.id', ondelete='CASCADE'), nullable=False, primary_key=False),
            sa.Column('row_id', sa.String(length=32), sa.ForeignKey('phone_rows.id', ondelete='CASCADE'), nullable=False, primary_key=False),
            sa.Column('number_id', sa.String(length=32), sa.ForeignKey('phone_numbers.id', ondelete='CASCADE'), nullable=True, primary_key=False),
            sa.Column('column_index', sa.Integer(), nullable=False, primary_key=False),
            sa.Column('ordinal', sa.Integer(), nullable=False, primary_key=False),
            sa.Column('local_status', sa.String(length=32), nullable=False, primary_key=False),
            sa.Column('phone_masked', sa.String(length=80), nullable=False, primary_key=False),
        )
        op.create_index('ix_phone_occurrences_number_id', 'phone_occurrences', ['number_id'], unique=False)
        op.create_index('ix_phone_occurrences_row_id', 'phone_occurrences', ['row_id'], unique=False)
        op.create_index('ix_phone_occurrences_task_id', 'phone_occurrences', ['task_id'], unique=False)
    if context.is_offline_mode() or not sa.inspect(bind).has_table('phone_attempts'):
        op.create_table('phone_attempts',
            sa.Column('id', sa.String(length=32), nullable=False, primary_key=True),
            sa.Column('task_id', sa.String(length=32), sa.ForeignKey('phone_tasks.id', ondelete='CASCADE'), nullable=False, primary_key=False),
            sa.Column('number_id', sa.String(length=32), sa.ForeignKey('phone_numbers.id', ondelete='CASCADE'), nullable=False, primary_key=False),
            sa.Column('state', sa.String(length=20), nullable=False, primary_key=False),
            sa.Column('reserved_cents', sa.Integer(), nullable=False, primary_key=False),
            sa.Column('code', sa.String(length=120), nullable=False, primary_key=False),
            sa.Column('request_id', sa.String(length=120), nullable=False, primary_key=False),
            sa.Column('started_at', sa.Float(), nullable=False, primary_key=False),
            sa.Column('finished_at', sa.Float(), nullable=True, primary_key=False),
        )
        op.create_index('ix_phone_attempts_number_id', 'phone_attempts', ['number_id'], unique=False)
        op.create_index('ix_phone_attempts_task_id', 'phone_attempts', ['task_id'], unique=False)
    if context.is_offline_mode() or not sa.inspect(bind).has_table('phone_artifacts'):
        op.create_table('phone_artifacts',
            sa.Column('id', sa.String(length=32), nullable=False, primary_key=True),
            sa.Column('task_id', sa.String(length=32), sa.ForeignKey('phone_tasks.id', ondelete='CASCADE'), nullable=False, primary_key=False),
            sa.Column('name', sa.String(length=255), nullable=False, primary_key=False),
            sa.Column('kind', sa.String(length=20), nullable=False, primary_key=False),
            sa.Column('object_key', sa.Text(), nullable=False, primary_key=False),
            sa.Column('payload', sa.LargeBinary(), nullable=True, primary_key=False),
            sa.Column('snapshot', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False, primary_key=False),
            sa.Column('created_at', sa.Float(), nullable=False, primary_key=False),
        )
        op.create_index('ix_phone_artifacts_task_id', 'phone_artifacts', ['task_id'], unique=False)


def downgrade():
    for name in ['phone_artifacts', 'phone_attempts', 'phone_occurrences', 'phone_numbers', 'phone_rows', 'phone_tasks', 'phone_accounts']:
        op.drop_table(name)
