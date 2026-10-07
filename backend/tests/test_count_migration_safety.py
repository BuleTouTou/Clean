"""Migration/rollback checks use isolated databases and never contact a provider."""
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path

from alembic import command
from alembic.config import Config
import pytest
import sqlalchemy as sa

from backend.phone_models import PhoneAttempt, PhoneCountLedger, PhoneProviderAccount, PhoneTask


HEAD = '0006_estate_dictionary'
COUNT_COLUMNS = {
    PhoneProviderAccount: ('initial_count', 'adjustment_count', 'confirmed_count', 'reserved_count',
                           'uncertain_count', 'task_limit_count', 'last_calibrated_balance'),
    PhoneTask: ('task_limit_count',),
    PhoneAttempt: ('reserved_count',),
    PhoneCountLedger: ('delta_available', 'delta_confirmed', 'delta_reserved', 'delta_uncertain',
                       'available_after', 'confirmed_after', 'reserved_after', 'uncertain_after'),
}


def migration_config():
    return Config(str(Path(__file__).parents[1] / 'alembic.ini'))


def seed_legacy_history(engine):
    metadata = sa.MetaData()
    metadata.reflect(bind=engine)
    with engine.begin() as connection:
        connection.execute(metadata.tables['users'].insert().values(
            id=1, username='migration-fixture', password_hash='not-a-real-password', name='Fixture',
            role='admin', must_change_password=False, is_active=True,
            created_at=datetime.now(timezone.utc), updated_at=datetime.now(timezone.utc)))
        for provider, unit, limit, used, task_limit in (
            ('ALIYUN', 5, 20000, 12660, 10000), ('MIAODAYUN', 7, 100000, 14, 700),
        ):
            connection.execute(metadata.tables['phone_provider_accounts'].update().where(
                metadata.tables['phone_provider_accounts'].c.provider == provider).values(
                    enabled=True, configured=True, unit_cents=unit, limit_cents=limit,
                    used_cents=used, task_limit_cents=task_limit))
            connection.execute(metadata.tables['phone_tasks'].insert().values(
                id=provider, user_id=1, client_key=provider, original_name='fixture.xlsx', source_id='',
                provider=provider, state='completed', sheet='Sheet1', header_row=1, start_row=2,
                end_row=2, columns=[1], headers=['fixture'], preview={'unique': 1}, events=[], reason='',
                unit_cents=unit, budget_cents=task_limit, used_cents=unit, created_at=1,
                updated_at=1, started_at=1, completed_at=1, expires_at=9999999999, expired=False))
            connection.execute(metadata.tables['phone_numbers'].insert().values(
                id=provider, task_id=provider, phone='fixture', status='NORMAL', reason='', carrier='',
                available_at=0, lease_until=0, active_attempt=provider, throttle_retries=0))
            connection.execute(metadata.tables['phone_attempts'].insert().values(
                id=provider, task_id=provider, number_id=provider, provider=provider, state='billed',
                reserved_cents=unit, code='', request_id='', started_at=1, finished_at=1))
            connection.execute(metadata.tables['phone_artifacts'].insert().values(
                id=provider, task_id=provider, name='result.xlsx', kind='result', object_key='',
                payload=b'unchanged-historical-file', snapshot={'unitCents': unit}, created_at=1))


def test_upgrade_preserves_amount_history_and_refuses_destructive_downgrade(tmp_path, monkeypatch):
    database_url = f"sqlite:///{tmp_path / 'migration.sqlite3'}"
    monkeypatch.setenv('DATABASE_URL', database_url)
    monkeypatch.setenv('DB_SCHEMA', '')
    monkeypatch.setenv('ENV_FILE', '/dev/null')
    config = migration_config()
    command.upgrade(config, '0004_phone_providers')
    engine = sa.create_engine(database_url)
    try:
        seed_legacy_history(engine)
        with engine.connect() as connection:
            before = connection.execute(sa.text(
                'SELECT provider,unit_cents,limit_cents,used_cents,task_limit_cents '
                'FROM phone_provider_accounts ORDER BY provider')).all()
        command.upgrade(config, 'head')
        command.upgrade(config, 'head')
        with engine.connect() as connection:
            assert connection.execute(sa.text(
                'SELECT provider,unit_cents,limit_cents,used_cents,task_limit_cents '
                'FROM phone_provider_accounts ORDER BY provider')).all() == before
            assert connection.execute(sa.text(
                "SELECT billing_mode,count_initialized,enabled,configured,initial_count,adjustment_count,"
                "confirmed_count,reserved_count,uncertain_count,task_limit_count "
                "FROM phone_provider_accounts WHERE provider='MIAODAYUN'"
            )).one() == ('COUNT', 0, 0, 0, 0, 0, 0, 0, 0, 100)
            assert connection.execute(sa.text(
                'SELECT provider,billing_mode,unit_cents,budget_cents,used_cents,task_limit_count '
                'FROM phone_tasks ORDER BY provider')).all() == [
                    ('ALIYUN', 'AMOUNT', 5, 10000, 5, 0), ('MIAODAYUN', 'AMOUNT', 7, 700, 7, 0)]
            assert connection.execute(sa.text(
                'SELECT provider,billing_mode,reserved_cents,reserved_count FROM phone_attempts '
                'ORDER BY provider')).all() == [('ALIYUN', 'AMOUNT', 5, 0), ('MIAODAYUN', 'AMOUNT', 7, 0)]
            assert connection.execute(sa.text('SELECT payload FROM phone_artifacts')).scalars().all() == [
                b'unchanged-historical-file', b'unchanged-historical-file']
        for model, names in COUNT_COLUMNS.items():
            reflected = {column['name']: column['type'] for column in sa.inspect(engine).get_columns(model.__tablename__)}
            for name in names:
                assert isinstance(reflected[name], sa.BigInteger), (model.__tablename__, name)
        with engine.begin() as connection:
            connection.execute(sa.text(
                "UPDATE phone_provider_accounts SET count_initialized=true,initial_count=10,"
                "adjustment_count=3000000000,confirmed_count=3000000000 WHERE provider='MIAODAYUN'"))
            connection.execute(sa.text(
                "INSERT INTO phone_count_ledger (id,provider,event_type,idempotency_key,created_at,"
                "confirmed_after,available_after) VALUES ('retained','MIAODAYUN','FIXTURE','retained',1,3000000000,10)"))
        with pytest.raises(sa.exc.IntegrityError):
            with engine.begin() as connection:
                connection.execute(sa.text(
                    "UPDATE phone_provider_accounts SET reserved_count=11 WHERE provider='MIAODAYUN'"))
        with pytest.raises(RuntimeError, match='database downgrade is disabled'):
            command.downgrade(config, '0004_phone_providers')
        with engine.connect() as connection:
            assert connection.execute(sa.text('SELECT version_num FROM alembic_version')).scalar_one() == HEAD
            assert connection.execute(sa.text(
                "SELECT confirmed_after,available_after FROM phone_count_ledger WHERE id='retained'"
            )).one() == (3000000000, 10)
            assert connection.execute(sa.text(
                "SELECT initial_count+adjustment_count-confirmed_count-reserved_count-uncertain_count "
                "FROM phone_provider_accounts WHERE provider='MIAODAYUN'"
            )).scalar_one() == 10
    finally:
        engine.dispose()


def test_postgresql_upgrade_compiles_bigint_without_amount_rewrite(monkeypatch):
    monkeypatch.setenv('DATABASE_URL', 'postgresql+psycopg://fixture:fixture@invalid/fixture')
    monkeypatch.setenv('DB_SCHEMA', 'clean')
    monkeypatch.setenv('ENV_FILE', '/dev/null')
    output = StringIO()
    config = migration_config()
    config.output_buffer = output
    command.upgrade(config, '0004_phone_providers:head', sql=True)
    sql = output.getvalue()
    assert sql.count('BIGINT') >= sum(len(names) for names in COUNT_COLUMNS.values())
    assert 'DROP ' not in sql
    assert 'unit_cents =' not in sql and 'limit_cents =' not in sql
    assert 'ck_phone_provider_count_available' in sql
    assert f"'{HEAD}'" in sql
    for model, names in COUNT_COLUMNS.items():
        for name in names:
            assert isinstance(model.__table__.c[name].type, sa.BigInteger), (model.__tablename__, name)
