"""Provider-scoped phone detection settings and audit fields."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = '0004_multi_provider_phone_detection'
down_revision = '0003_phone_detection'
branch_labels = None
depends_on = None


json_type = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql')


def upgrade():
    op.create_table(
        'phone_provider_accounts',
        sa.Column('provider', sa.String(length=32), primary_key=True),
        sa.Column('enabled', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('configured', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('provider_state', sa.String(length=32), nullable=False, server_default='未配置'),
        sa.Column('safe_reason', sa.String(length=255), nullable=False, server_default=''),
        sa.Column('unit_cents', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('limit_cents', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('used_cents', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('task_limit_cents', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('qps', sa.Integer(), nullable=False, server_default='1'),
        sa.Column('next_call', sa.Float(), nullable=False, server_default='0'),
        sa.Column('last_verified_at', sa.Float(), nullable=True),
        sa.Column('touch', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('events', json_type, nullable=False, server_default=sa.text("'[]'")),
    )
    op.add_column('phone_tasks', sa.Column('provider', sa.String(length=32), nullable=False, server_default='ALIYUN'))
    op.create_index('ix_phone_tasks_provider', 'phone_tasks', ['provider'])
    op.add_column('phone_attempts', sa.Column('provider', sa.String(length=32), nullable=False, server_default='ALIYUN'))
    op.create_index('ix_phone_attempts_provider', 'phone_attempts', ['provider'])

    op.execute(sa.text(
        "INSERT INTO phone_provider_accounts (provider, enabled, configured, provider_state, safe_reason, unit_cents, "
        "limit_cents, used_cents, task_limit_cents, qps, next_call, touch) "
        "SELECT 'ALIYUN', true, configured, provider_state, '', unit_cents, limit_cents, used_cents, "
        "task_limit_cents, qps, next_call, 0 FROM phone_accounts WHERE id = 1"
    ))
    op.execute(sa.text(
        "INSERT INTO phone_provider_accounts (provider, enabled, configured, provider_state, safe_reason, unit_cents, "
        "limit_cents, used_cents, task_limit_cents, qps, next_call, touch) "
        "SELECT 'ALIYUN', true, false, '待验证', '', 5, 0, 0, 250000, 5, 0, 0 "
        "WHERE NOT EXISTS (SELECT 1 FROM phone_provider_accounts WHERE provider = 'ALIYUN')"
    ))
    op.execute(sa.text(
        "INSERT INTO phone_provider_accounts (provider, enabled, configured, provider_state, safe_reason, unit_cents, "
        "limit_cents, used_cents, task_limit_cents, qps, next_call, touch) "
        "VALUES ('MIAODAYUN', false, false, '未配置', '正式参数、白名单、计费与限流待确认', 0, 0, 0, 0, 1, 0, 0)"
    ))


def downgrade():
    op.drop_index('ix_phone_attempts_provider', table_name='phone_attempts')
    op.drop_column('phone_attempts', 'provider')
    op.drop_index('ix_phone_tasks_provider', table_name='phone_tasks')
    op.drop_column('phone_tasks', 'provider')
    op.drop_table('phone_provider_accounts')
