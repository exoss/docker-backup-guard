import unittest
from unittest.mock import patch, mock_open

import app.security


class TestSecurity(unittest.TestCase):
    def setUp(self):
        # Clear lru_cache for _get_key and _get_fernet
        if hasattr(app.security, '_get_fernet'):
            app.security._get_fernet.cache_clear()

    def test_get_key_file_unreadable_raises_exception(self):
        # Mock open to raise an exception (e.g., PermissionError)
        with patch('builtins.open', side_effect=PermissionError("Permission denied")):
            with self.assertRaises(RuntimeError) as context:
                app.security._get_key()

            self.assertIn("Failed to read existing encryption key: Permission denied", str(context.exception))

    def test_get_key_file_readable(self):
        mock_key = b'mocked_key_bytes'
        with patch('builtins.open', mock_open(read_data=mock_key)):
            key = app.security._get_key()
            self.assertEqual(key, mock_key)

    def test_get_key_file_not_exists_generates_new(self):
        with patch('builtins.open', mock_open()) as mock_file:
            with patch('os.makedirs') as mock_makedirs:
                # First open(rb) raises FileNotFoundError, second open(wb) succeeds
                mock_file.side_effect = [FileNotFoundError("key file missing"), mock_file.return_value]

                key = app.security._get_key()
                self.assertIsNotNone(key)
                self.assertEqual(len(key), 44)  # Fernet key is 44 bytes base64
                mock_makedirs.assert_called_once()
                self.assertEqual(mock_file.call_count, 2)


    def test_encrypt_value_empty(self):
        self.assertEqual(app.security.encrypt_value(""), "")
        self.assertEqual(app.security.encrypt_value(None), "")

    def test_encrypt_value_already_encrypted(self):
        self.assertEqual(app.security.encrypt_value("ENC(something)"), "ENC(something)")

    @patch('app.security._get_key')
    def test_encrypt_value_success(self, mock_get_key):
        from cryptography.fernet import Fernet
        key = Fernet.generate_key()
        mock_get_key.return_value = key

        result = app.security.encrypt_value("my_secret")
        self.assertTrue(result.startswith("ENC("))
        self.assertTrue(result.endswith(")"))

        # Verify it can be decrypted
        token = result[4:-1]
        f = Fernet(key)
        decrypted = f.decrypt(token.encode()).decode()
        self.assertEqual(decrypted, "my_secret")

    @patch('app.security._get_key')
    def test_encrypt_value_exception(self, mock_get_key):
        mock_get_key.side_effect = Exception("Mocked exception")
        with self.assertRaises(app.security.SecretError):
            app.security.encrypt_value("my_secret")


    def test_decrypt_value_empty(self):
        self.assertEqual(app.security.decrypt_value(""), "")
        self.assertEqual(app.security.decrypt_value(None), "")

    def test_decrypt_value_unencrypted(self):
        self.assertEqual(app.security.decrypt_value("not_encrypted"), "not_encrypted")

    @patch('app.security._get_key')
    def test_decrypt_value_success(self, mock_get_key):
        from cryptography.fernet import Fernet
        key = Fernet.generate_key()
        mock_get_key.return_value = key

        f = Fernet(key)
        encrypted_token = f.encrypt(b"my_secret").decode()
        encrypted_value = f"ENC({encrypted_token})"

        self.assertEqual(app.security.decrypt_value(encrypted_value), "my_secret")

    @patch('app.security._get_key')
    def test_decrypt_value_exception(self, mock_get_key):
        mock_get_key.side_effect = Exception("Mocked exception")
        with self.assertRaises(app.security.SecretError):
            app.security.decrypt_value("ENC(invalid_token)")

    def test_missing_key_is_not_replaced_on_decrypt(self):
        with patch("builtins.open", side_effect=FileNotFoundError) as reader:
            with self.assertRaises(app.security.SecretError):
                app.security.decrypt_value("ENC(invalid)")
            reader.assert_called_once()

    def test_save_key_failure(self):
        with patch("builtins.open", side_effect=[FileNotFoundError, PermissionError]), patch("os.makedirs"):
            with self.assertRaises(app.security.SecretError):
                app.security.encrypt_value("example")

if __name__ == '__main__':
    unittest.main()
