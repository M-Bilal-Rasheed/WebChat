"""
Fixtures specific to provider and database tests.

Provider tests focus on storage, vector, and database providers.
Global fixtures from the parent conftest.py are automatically available.
"""
import pytest
from unittest.mock import MagicMock, AsyncMock
from datetime import datetime


@pytest.fixture
def mock_storage_provider():
    """Mock storage provider for testing."""
    mock = MagicMock()
    mock.upload = AsyncMock(return_value="https://storage.example.com/file.pdf")
    mock.download = AsyncMock(return_value=b"file content")
    mock.delete = AsyncMock(return_value=True)
    return mock


@pytest.fixture
def sample_site():
    """Sample site data for provider tests."""
    return {
        "site_id": "test_site_123",
        "name": "Test Site",
        "url": "https://example.com",
        "status": "active",
        "user_id": "test_user_id_123",
        "config": {},
        "global_cooldown_ms": 30000,
        "handoff_config": {
            "enabled": True,
            "confidence_threshold": 0.3,
            "business_hours": {
                "enabled": False,
                "timezone": "UTC"
            }
        },
        "created_at": datetime.utcnow(),
        "updated_at": datetime.utcnow()
    }


@pytest.fixture
def sample_user():
    """Sample user data for provider tests."""
    return {
        "_id": "test_user_id_123",
        "user_id": "test_user_id_123",
        "email": "user@example.com",
        "name": "Test User",
        "role": "user",
        "password_hash": "$2b$12$test_hash",
        "created_at": datetime.utcnow(),
        "updated_at": datetime.utcnow()
    }
