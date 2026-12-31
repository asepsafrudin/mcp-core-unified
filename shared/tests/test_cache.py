"""Unit tests for shared.cache"""

from unittest.mock import MagicMock, patch

import redis

from shared.cache import DEFAULT_TTL_SECONDS, MAX_CONNECTIONS, REDIS_URL, delete, get, ping, set


class TestCache:
    """Test cases for cache.py"""

    def test_get_key_exists(self):
        """Test get returns value when key exists"""
        mock_redis = MagicMock()
        mock_redis.get.return_value = b"test_value"

        with patch("shared.cache._redis_client", mock_redis):
            result = get("test_key")
            assert result == b"test_value"
            mock_redis.get.assert_called_once_with("test_key")

    def test_get_key_not_exists(self):
        """Test get returns None when key doesn't exist"""
        mock_redis = MagicMock()
        mock_redis.get.return_value = None

        with patch("shared.cache._redis_client", mock_redis):
            result = get("nonexistent_key")
            assert result is None

    def test_get_fail_open_on_redis_error(self):
        """Test get returns None on RedisError (fail-open)"""
        mock_redis = MagicMock()
        mock_redis.get.side_effect = redis.RedisError("connection lost")

        with patch("shared.cache._redis_client", mock_redis):
            assert get("test_key") is None

    def test_set_uses_default_ttl(self):
        """Test set uses DEFAULT_TTL_SECONDS when ttl is None"""
        mock_redis = MagicMock()
        mock_redis.set.return_value = True

        with patch("shared.cache._redis_client", mock_redis):
            result = set("key", "value")
            assert result is True
            mock_redis.set.assert_called_once_with(
                name="key", value="value", ex=DEFAULT_TTL_SECONDS
            )

    def test_set_without_ttl_explicit_zero(self):
        """Test set with ttl=0 disables expiration"""
        mock_redis = MagicMock()
        mock_redis.set.return_value = True

        with patch("shared.cache._redis_client", mock_redis):
            result = set("key", "value", ttl=0)
            assert result is True
            mock_redis.set.assert_called_once_with(name="key", value="value", ex=None)

    def test_set_with_ttl(self):
        """Test set with custom TTL"""
        mock_redis = MagicMock()
        mock_redis.set.return_value = True

        with patch("shared.cache._redis_client", mock_redis):
            result = set("key", "value", ttl=120)
            assert result is True
            mock_redis.set.assert_called_once_with(name="key", value="value", ex=120)

    def test_set_failure(self):
        """Test set returns False on failure"""
        mock_redis = MagicMock()
        mock_redis.set.return_value = False

        with patch("shared.cache._redis_client", mock_redis):
            result = set("key", "value")
            assert result is False

    def test_delete_and_ping(self):
        """Test delete and ping helpers"""
        mock_redis = MagicMock()
        mock_redis.delete.return_value = 1
        mock_redis.ping.return_value = True

        with patch("shared.cache._redis_client", mock_redis):
            assert delete("key") is True
            assert ping() is True

    def test_redis_config_loaded(self):
        """Test Redis config values loaded from redis.yaml or defaults"""
        assert REDIS_URL == "redis://localhost:6379/0"
        assert DEFAULT_TTL_SECONDS == 3600
        assert MAX_CONNECTIONS == 10