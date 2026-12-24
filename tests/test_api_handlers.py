import unittest
from unittest.mock import patch, MagicMock

# We need to mock dependencies that might not be installed in the test environment,
# but we MUST NOT do it globally in sys.modules, otherwise we pollute the environment.
# Instead, we will patch them where they are used.

class TestAPIHandlers(unittest.TestCase):
    @patch('app.api_handlers.APIHandler._get_session')
    @patch.dict('os.environ', {'GOTIFY_URL': 'http://gotify.example.com', 'GOTIFY_TOKEN': 'enc_token'})
    @patch('app.api_handlers.decrypt_value', return_value='test_token')
    def test_send_gotify_notification_secure_headers(self, _mock_decrypt, mock_get_session):
        # Local mock of the Session instance
        mock_session_instance = MagicMock()
        mock_get_session.return_value = mock_session_instance

        from app.api_handlers import APIHandler
        APIHandler._shared_session = None

        handler = APIHandler()

        handler.send_gotify_notification("Test", "Message")

        mock_session_instance.post.assert_called_once()
        args, kwargs = mock_session_instance.post.call_args

        # Verify URL doesn't contain token
        self.assertEqual(args[0], "http://gotify.example.com/message")

        # Verify header contains token
        self.assertIn("headers", kwargs)
        self.assertEqual(kwargs["headers"]["X-Gotify-Key"], "test_token")

    @patch('app.api_handlers.APIHandler._get_session')
    def test_gotify_connection_secure_headers(self, mock_get_session):
        mock_session_instance = MagicMock()
        mock_get_session.return_value = mock_session_instance

        from app.api_handlers import APIHandler
        APIHandler._shared_session = None
        APIHandler.test_gotify_connection('http://gotify.example.com', 'test_token')

        mock_session_instance.post.assert_called_once()
        args, kwargs = mock_session_instance.post.call_args

        # Verify URL doesn't contain token
        self.assertEqual(args[0], "http://gotify.example.com/message")

        # Verify header contains token
        self.assertIn("headers", kwargs)
        self.assertEqual(kwargs["headers"]["X-Gotify-Key"], "test_token")

    @patch('app.api_handlers.get_env_bool', return_value=True)
    @patch('app.api_handlers.APIHandler._get_session')
    def test_portainer_connection_respects_verify_ssl(self, mock_get_session, _mock_get_env_bool):
        from app.api_handlers import APIHandler
        APIHandler._shared_session = None

        mock_session_instance = MagicMock()
        mock_get_session.return_value = mock_session_instance

        response = MagicMock()
        response.json.return_value = [{"Id": 1}]
        mock_session_instance.get.return_value = response

        result = APIHandler.test_portainer_connection('https://portainer.example.com', 'test_token')

        self.assertEqual(result, [{"Id": 1}])
        mock_session_instance.get.assert_called_once()
        _, kwargs = mock_session_instance.get.call_args
        self.assertTrue(kwargs["verify"])

    @patch("app.api_handlers.APIHandler._get_session")
    def test_tls_default_and_explicit_opt_out(self, session):
        import os
        from app.api_handlers import APIHandler
        with patch.dict(os.environ, {}, clear=True), patch("app.api_handlers.load_dotenv"):
            self.assertTrue(APIHandler().verify_ssl)
            os.environ["VERIFY_SSL"] = "false"
            self.assertFalse(APIHandler().verify_ssl)

    @patch("app.api_handlers.logger.error")
    def test_monitor_error_does_not_log_address(self, log):
        from app.api_handlers import APIHandler
        handler = APIHandler.__new__(APIHandler)
        handler.healthcheck_url = "https://example.invalid/monitor"
        handler.verify_ssl = True
        handler.session = MagicMock()
        handler.session.get.side_effect = OSError(handler.healthcheck_url)
        handler.send_healthcheck_ping()
        self.assertNotIn(handler.healthcheck_url, str(log.call_args))

    @patch("app.api_handlers.APIHandler._get_session")
    def test_connection_tests_use_current_checkbox(self, session):
        from app.api_handlers import APIHandler
        for verify in (True, False):
            with patch("app.api_handlers.get_env_bool", return_value=not verify):
                APIHandler.test_portainer_connection("https://example.invalid", "sample", verify_ssl=verify)
                APIHandler.test_gotify_connection("https://example.invalid", "sample", verify_ssl=verify)
                self.assertIs(session.return_value.get.call_args.kwargs["verify"], verify)
                self.assertIs(session.return_value.post.call_args.kwargs["verify"], verify)


class RedirectPolicy(unittest.TestCase):
    @patch("app.api_handlers.requests.exceptions.HTTPError", OSError)
    @patch("app.api_handlers.requests.exceptions.RequestException", OSError)
    def test_service_calls_disable_redirects(self):
        from app.api_handlers import APIHandler
        with patch.object(APIHandler, "_get_session") as session:
            session.return_value.get.return_value.status_code = 302
            session.return_value.post.return_value.status_code = 307
            self.assertFalse(APIHandler.test_portainer_connection("https://example.invalid", "sample"))
            self.assertFalse(APIHandler.test_gotify_connection("https://example.invalid", "sample"))
            for method in (session.return_value.get, session.return_value.post):
                self.assertIs(method.call_args.kwargs["allow_redirects"], False)
