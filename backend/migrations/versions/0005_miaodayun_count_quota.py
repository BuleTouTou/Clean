"""Add COUNT-mode quota ledger for Miaodayun."""
from alembic import op
import sqlalchemy as sa


revision = '0005_miaodayun_count'
down_revision = '0004_phone_providers'
branch_labels = None
depends_on = None


def upgrade():
    account_columns = [
        sa.Column('billing_mode', sa.String(length=16), nullable=False, server_default='AMOUNT'),
        sa.Column('count_initialized', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('initial_count', sa.BigInteger(), nullable=False, server_default='0'),
        sa.Column('adjustment_count', sa.BigInteger(), nullable=False, server_default='0'),
        sa.Column('confirmed_count', sa.BigInteger(), nullable=False, server_default='0'),
        sa.Column('reserved_count', sa.BigInteger(), nullable=False, server_default='0'),
        sa.Column('uncertain_count', sa.BigInteger(), nullable=False, server_default='0'),
        sa.Column('task_limit_count', sa.BigInteger(), nullable=False, server_default='0'),
        sa.Column('calibrating', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('config_version', sa.Integer(), nullable=False, server_default='1'),
        sa.Column('last_calibrated_at', sa.Float(), nullable=True),
        sa.Column('last_calibrated_balance', sa.BigInteger(), nullable=True),
        sa.Column('last_calibrated_by', sa.Integer(), nullable=True),
        sa.Column('calibration_note', sa.Text(), nullable=False, server_default=''),
        sa.Column('interface_verified', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('verified_by', sa.Integer(), nullable=True),
        sa.Column('verification_note', sa.Text(), nullable=False, server_default=''),
        sa.Column('verification_config_version', sa.Integer(), nullable=True),
    ]
    for column in account_columns:
        op.add_column('phone_provider_accounts', column)
    op.execute(sa.text(
        "UPDATE phone_provider_accounts SET billing_mode = 'COUNT', configured = false, enabled = false, "
        "task_limit_count = 100, provider_state = '待核验', "
        "safe_reason = '接口核验与次数额度待配置' WHERE provider = 'MIAODAYUN'"
    ))

    op.add_column('phone_tasks', sa.Column('billing_mode', sa.String(length=16), nullable=False, server_default='AMOUNT'))
    op.add_column('phone_tasks', sa.Column('task_limit_count', sa.BigInteger(), nullable=False, server_default='0'))
    op.add_column('phone_tasks', sa.Column('config_version_snapshot', sa.Integer(), nullable=False, server_default='0'))
    op.add_column('phone_attempts', sa.Column('billing_mode', sa.String(length=16), nullable=False, server_default='AMOUNT'))
    op.add_column('phone_attempts', sa.Column('reserved_count', sa.BigInteger(), nullable=False, server_default='0'))
    op.add_column('phone_attempts', sa.Column('evidence', sa.Text(), nullable=False, server_default=''))
    with op.batch_alter_table('phone_provider_accounts') as batch:
        batch.create_check_constraint('ck_phone_provider_billing_mode', "billing_mode IN ('AMOUNT','COUNT')")
        batch.create_check_constraint('ck_phone_provider_count_nonnegative', 'initial_count >= 0 AND confirmed_count >= 0 AND reserved_count >= 0 AND uncertain_count >= 0 AND task_limit_count >= 0 AND config_version >= 1')
        batch.create_check_constraint('ck_phone_provider_count_available', 'initial_count + adjustment_count - confirmed_count - reserved_count - uncertain_count >= 0')
    with op.batch_alter_table('phone_tasks') as batch:
        batch.create_check_constraint('ck_phone_task_billing_mode', "billing_mode IN ('AMOUNT','COUNT')")
        batch.create_check_constraint('ck_phone_task_count_nonnegative', 'task_limit_count >= 0 AND config_version_snapshot >= 0')
    with op.batch_alter_table('phone_attempts') as batch:
        batch.create_check_constraint('ck_phone_attempt_billing_mode', "billing_mode IN ('AMOUNT','COUNT')")
        batch.create_check_constraint('ck_phone_attempt_reserved_count', 'reserved_count >= 0')

    op.create_table(
        'phone_count_ledger',
        sa.Column('id', sa.String(length=32), primary_key=True),
        sa.Column('provider', sa.String(length=32), nullable=False),
        sa.Column('task_id', sa.String(length=32), nullable=False, server_default=''),
        sa.Column('attempt_id', sa.String(length=32), nullable=False, server_default=''),
        sa.Column('event_type', sa.String(length=32), nullable=False),
        sa.Column('delta_available', sa.BigInteger(), nullable=False, server_default='0'),
        sa.Column('delta_confirmed', sa.BigInteger(), nullable=False, server_default='0'),
        sa.Column('delta_reserved', sa.BigInteger(), nullable=False, server_default='0'),
        sa.Column('delta_uncertain', sa.BigInteger(), nullable=False, server_default='0'),
        sa.Column('available_after', sa.BigInteger(), nullable=False, server_default='0'),
        sa.Column('confirmed_after', sa.BigInteger(), nullable=False, server_default='0'),
        sa.Column('reserved_after', sa.BigInteger(), nullable=False, server_default='0'),
        sa.Column('uncertain_after', sa.BigInteger(), nullable=False, server_default='0'),
        sa.Column('idempotency_key', sa.String(length=120), nullable=False, unique=True),
        sa.Column('actor_id', sa.Integer(), nullable=True),
        sa.Column('reason', sa.Text(), nullable=False, server_default=''),
        sa.Column('evidence', sa.Text(), nullable=False, server_default=''),
        sa.Column('created_at', sa.Float(), nullable=False),
    )
    op.create_index('ix_phone_count_ledger_provider', 'phone_count_ledger', ['provider'])
    op.create_index('ix_phone_count_ledger_provider_time', 'phone_count_ledger', ['provider', 'created_at'])


def downgrade():
    # Count records must outlive application rollbacks and personal-data cleanup.
    # Roll back only the app image, with PHONE_WORKER_ENABLED=false and the
    # Miaodayun production gate closed; do not run the old migration service.
    raise RuntimeError(
        'COUNT quota data must be retained: database downgrade is disabled. '
        'Stop phone dispatch and roll back only the application image.'
    )
