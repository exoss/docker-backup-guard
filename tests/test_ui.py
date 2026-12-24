import sys
import unittest
from unittest.mock import MagicMock, patch


streamlit_stub = MagicMock()
streamlit_stub.cache_data = lambda func: func
streamlit_stub.session_state = {}

sys.modules.setdefault("streamlit", streamlit_stub)
sys.modules.setdefault("docker", MagicMock())

from app import ui


class TestUI(unittest.TestCase):
    def setUp(self):
        ui.st.session_state = {}

    @patch("app.ui.show_dashboard")
    @patch("app.ui.check_password")
    @patch("app.ui.show_setup_wizard")
    @patch("app.ui.load_config")
    @patch("app.ui.decrypt_value")
    @patch("app.ui.os.getenv")
    def test_run_missing_web_ui_credentials_blocks_setup(
        self,
        mock_getenv,
        mock_decrypt,
        mock_load_env,
        mock_show_setup,
        mock_check_password,
        mock_show_dashboard,
    ):
        def getenv_side_effect(key, default=None):
            values = {
                "BACKUP_PASSWORD": "ENC(backup)",
                "WEB_UI_USERNAME": "",
                "WEB_UI_PASSWORD": "",
            }
            return values.get(key, default)

        mock_getenv.side_effect = getenv_side_effect
        mock_decrypt.return_value = ""

        ui.run()

        mock_load_env.assert_called_once_with()
        mock_show_setup.assert_not_called()
        mock_check_password.assert_not_called()
        mock_show_dashboard.assert_not_called()


class TestAccess(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        from app import access
        self.access = access
        access._failures.clear()
        self.addCleanup(access._failures.clear)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_setup_requires_local_ticket(self):
        ui.st.session_state = {}
        with patch.dict("os.environ", {}, clear=True), patch.object(ui, "load_config"), \
                patch.object(ui, "setup_authorized", return_value=False) as gate, \
                patch.object(ui, "show_setup_wizard") as wizard:
            ui._run()
            gate.assert_called_once()
            wizard.assert_not_called()
            gate.return_value = True
            ui._run()
            wizard.assert_called_once()

    def test_ticket_expiry_and_reissue(self):
        a = self.access
        with patch.object(a, "TICKET", self.root / "ticket"):
            self.assertFalse(a.ticket())
            token = a.issue_ticket()
            self.assertEqual(a.ticket(), a.fingerprint(token))
            self.assertNotIn(token, a.TICKET.read_text())
            a.issue_ticket()
            self.assertNotEqual(a.ticket(), a.fingerprint(token))
            with patch.object(a.time, "time", return_value=a.TICKET.stat().st_mtime + 901):
                self.assertFalse(a.ticket())

    def test_unicode_and_session_rotation(self):
        a = self.access
        password = "İçerik şifresi 42"
        hashed = a.password_hash(password)
        self.assertTrue(a.matches("Özgür", password, "Özgür", hashed))
        self.assertFalse(a.matches("Özgür", "wrong", "Özgür", hashed))
        self.assertFalse(a.valid_password("admin"))
        with patch.object(a.time, "monotonic", return_value=100):
            state = dict(identity="a", issued=10, active=15)
            self.assertTrue(a.session_valid(state, "a"))
            self.assertFalse(a.session_valid(state, "b"))
            self.assertFalse(state)
        with patch.object(a.time, "monotonic", return_value=2000):
            self.assertFalse(a.session_valid(dict(identity="a", issued=10, active=10), "a"))

    def test_shared_attempt_limit(self):
        a = self.access
        with patch.object(a.time, "monotonic", return_value=20):
            for _ in range(a.MAX_FAILURES):
                self.assertFalse(a.allowed(lambda: False))
            self.assertFalse(a.allowed(lambda: True))
        with patch.object(a.time, "monotonic", return_value=20 + a.WINDOW):
            self.assertTrue(a.allowed(lambda: True))

    def test_private_atomic_config_preserves_secrets(self):
        from app import settings, security
        path = self.root / "config.env"
        path.write_text("# local settings\nexport TZ=UTC\n")
        with patch.object(security, "KEY_FILE", str(self.root / "secret.key")):
            settings.update_file(path, dict(BACKUP_PASSWORD="backup", HEARTBEAT_URL="private",
                                           WEB_UI_PASSWORD="a long test password"))
            original = path.read_text()
            self.assertIn("# local settings\nexport TZ=UTC", original)
            self.assertNotIn("private", original)
            self.assertNotIn("a long test password", original)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            settings.update_file(path, dict(BACKUP_PASSWORD="", WEB_UI_PASSWORD=""))
            self.assertEqual(path.read_text(), original)
            with patch("os.replace", side_effect=OSError):
                with self.assertRaises(OSError):
                    settings.update_file(path, dict(RETENTION_DAYS=7))
            self.assertEqual(path.read_text(), original)
            with self.assertRaises(ValueError):
                settings.update_file(path, dict(TZ="invalid\nvalue"))
            with patch("pathlib.Path.read_text", side_effect=PermissionError):
                with self.assertRaises(PermissionError):
                    settings.update_file(path, {})
            self.assertEqual(path.read_text(), original)


if __name__ == "__main__":
    unittest.main()
