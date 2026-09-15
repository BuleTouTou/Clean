from __future__ import annotations

from unittest.mock import Mock

import pytest

from backend.storage import MinioStorage, StorageConfigError, get_storage


def test_private_minio_stream_releases_connection_on_read_failure() -> None:
    storage = MinioStorage('http://minio:9000', 'test', 'test-secret', 'clean', False)
    response = Mock()
    response.read.side_effect = [b'abc', OSError('interrupted')]
    storage.client = Mock()
    storage.client.get_object.return_value = response
    iterator = storage.iter_object('reports/example.xlsx', chunk_size=3)
    assert next(iterator) == b'abc'
    with pytest.raises(OSError):
        next(iterator)
    response.close.assert_called_once()
    response.release_conn.assert_called_once()
    storage.client.get_object.assert_called_once_with('clean', 'reports/example.xlsx')


def test_cloudbase_config_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('STORAGE_BACKEND', 'cloudbase')
    with pytest.raises(StorageConfigError, match='不支持'):
        get_storage()


def test_minio_requires_complete_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('STORAGE_BACKEND', 'minio')
    monkeypatch.setenv('MINIO_ACCESS_KEY', '')
    monkeypatch.setenv('MINIO_USERNAME', '')
    with pytest.raises(StorageConfigError, match='未完整配置'):
        get_storage()
