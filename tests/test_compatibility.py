from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import os
from io import StringIO
from unittest.mock import patch

from cryptography.fernet import Fernet, InvalidToken
from dotenv import dotenv_values

from app import migrate, settings
from app.layout import detect
from app.preflight import check
from app.security import SecretError, decrypt_value
from app.snapshot import Job


class CompatibilityTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.old = root / "legacy"
        self.old.mkdir()
        self.vault = root / "migration"
        self.layout = detect(root / "app", root / "backups", root / "keys/secret.key")
        self.layout.backups.mkdir()
        self.key = self.layout.backups / "secret.key"
        self.key.write_bytes(Fernet.generate_key())
        password = Fernet(self.key.read_bytes()).encrypt(b"archive password").decode()
        self.env = self.old / "env"
        self.env.write_text(f"BACKUP_PASSWORD=ENC({password})\nSCHEDULE_TIME=05:30\n"
                            "WEB_UI_PASSWORD=admin\nRCLONE_CONFIG_PATH=/app/rclone.conf\n")
        (self.old / "rclone").write_text("[remote]\ntype = local\n")

    def upgrade(self, action="apply", **kwargs):
        return migrate.migrate(action, self.layout, self.old, self.vault, **kwargs)

    def test_old_mounts(self):
        root = self.old
        for name in (".env", "rclone.conf"):
            (root / name).touch()
        direct = detect(root, self.layout.backups, self.layout.key)
        self.assertTrue(direct.legacy)
        self.assertEqual(direct.key, self.key)
        for path in (direct.config, direct.rclone):
            path.unlink()
            path.mkdir()
        nested = detect(root, self.layout.backups, self.layout.key)
        self.assertEqual(nested.config, root / ".env/config.env")
        self.assertEqual(nested.rclone, root / "rclone.conf/rclone.conf")
        with patch.object(settings, "CURRENT", nested), self.assertRaises(ValueError):
            settings.update_file(nested.config, {"LANGUAGE": "de"})

    def test_missing_config_with_archives_or_existing_key(self):
        self.key.unlink()
        self.layout.check_start()
        archive = self.layout.backups / "existing.7z"
        archive.touch()
        with self.assertRaises(RuntimeError):
            self.layout.check_start()
        archive.unlink()
        self.layout.key.parent.mkdir()
        self.layout.key.touch()
        with self.assertRaises(RuntimeError):
            self.layout.check_start()

    def test_copy_and_rollback(self):
        original = self.env.read_bytes()
        with self.assertRaises(RuntimeError):
            check(self.layout)
        self.upgrade("check")
        self.assertFalse(self.vault.exists())
        self.assertFalse(self.layout.key.exists())
        self.assertIn("login", self.upgrade())
        self.assertEqual(self.layout.key.read_bytes(), self.key.read_bytes())
        for path in (self.layout.key, self.layout.config, self.layout.rclone):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        config = dotenv_values(self.layout.config)
        self.assertEqual(config["SCHEDULE_TIME"], "05:30")
        self.assertFalse(config["WEB_UI_PASSWORD"])
        self.assertNotIn("RCLONE_CONFIG_PATH", config)
        with patch("app.security.KEY_FILE", self.layout.key):
            check(self.layout)
            self.assertEqual(decrypt_value(config["BACKUP_PASSWORD"]), "archive password")
            self.layout.key.write_bytes(Fernet.generate_key())
            with self.assertRaises(SecretError):
                check(self.layout)
            self.layout.key.write_bytes(self.key.read_bytes())
        self.layout.config.write_text(self.layout.config.read_text() + "LANGUAGE=tr\n")
        self.upgrade()
        self.assertIn("LANGUAGE=tr", self.layout.config.read_text())
        self.upgrade("rollback")
        with self.assertRaises(RuntimeError):
            check(self.layout)
        self.assertEqual(self.env.read_bytes(), original)
        self.assertEqual((self.vault / "v1.3.0/original/config.env").read_bytes(), original)

    def test_missing_and_wrong_key(self):
        self.key.write_bytes(Fernet.generate_key())
        with self.assertRaises(InvalidToken):
            self.upgrade()
        self.key.unlink()
        with self.assertRaises(migrate.MigrationError):
            self.upgrade(initialize_key=True)
        self.assertFalse(self.layout.key.exists())
        self.env.write_text("BACKUP_PASSWORD=plaintext\n")
        with self.assertRaises(migrate.MigrationError):
            self.upgrade()
        self.upgrade(initialize_key=True)
        self.assertNotIn("plaintext", self.layout.config.read_text())
        self.assertFalse(self.key.exists())

    def test_interrupted_install(self):
        real = migrate.install

        def interrupted(path, content):
            if path == self.layout.rclone:
                raise OSError("interrupted")
            real(path, content)

        with patch.object(migrate, "install", interrupted), self.assertRaises(OSError):
            self.upgrade()
        self.assertEqual(self.layout.marker.read_text(), "installing")
        with self.assertRaises(RuntimeError):
            check(self.layout)
        self.upgrade()
        self.assertEqual(self.layout.marker.read_text(), "ready")
        self.layout.rclone.unlink()
        with self.assertRaises(RuntimeError):
            check(self.layout)

    def test_conflicts_and_active_jobs(self):
        with Job(self.layout.backups), self.assertRaises(BlockingIOError):
            self.upgrade()
        for name in ("active_job.json", "restore_active.json"):
            path = self.layout.backups / name
            path.touch()
            with self.assertRaises(RuntimeError):
                self.upgrade()
            path.unlink()
        self.layout.key.parent.mkdir()
        self.layout.key.write_text("existing")
        with self.assertRaises(migrate.MigrationError):
            self.upgrade()
        self.assertEqual(self.layout.key.read_text(), "existing")

    def test_source_changes(self):
        self.upgrade()
        self.env.write_text("BACKUP_PASSWORD=other\n")
        self.upgrade("rollback")
        for action in ("check", "apply"):
            with self.assertRaises(migrate.MigrationError):
                self.upgrade(action)
        self.assertEqual(self.layout.marker.read_text(), "rolled-back")

    def test_resume_preserves_changed_settings(self):
        self.upgrade()
        self.layout.rclone.write_text("[remote]\ntype=local\n# refreshed\n")
        self.layout.config.write_text(self.layout.config.read_text() + "LANGUAGE=tr\n")
        self.upgrade("rollback")
        self.assertIn("resume", self.upgrade("check"))
        self.assertEqual(self.layout.marker.read_text(), "rolled-back")
        self.upgrade()
        self.assertEqual(self.layout.marker.read_text(), "ready")
        self.assertIn("refreshed", self.layout.rclone.read_text())
        self.assertIn("LANGUAGE=tr", self.layout.config.read_text())

    def test_resume_rejects_damaged_destination(self):
        self.upgrade()
        self.upgrade("rollback")
        self.layout.rclone.write_text("[wrong]\n")
        for action in ("check", "apply"):
            with self.assertRaises(migrate.MigrationError):
                self.upgrade(action)
        self.assertEqual(self.layout.marker.read_text(), "rolled-back")

    def test_legacy_environment_password(self):
        (self.old / ".env").write_text("LANGUAGE=tr\n")
        (self.old / "rclone.conf").touch()
        legacy = detect(self.old, self.layout.backups, self.layout.key)
        with patch.dict(os.environ, BACKUP_PASSWORD="only-in-compose"):
            check(legacy)
        with patch.dict(os.environ, BACKUP_PASSWORD=""), self.assertRaises(RuntimeError):
            check(legacy)

    def test_monitor_warnings(self):
        self.env.write_text(self.env.read_text() +
                            "HEARTBEAT_URL=https://monitor.example/job?x=1\n"
                            "HEALTHCHECK_URL=https://monitor.example/job\n")
        with patch("sys.stderr", new_callable=StringIO) as errors:
            self.upgrade("check")
        self.assertIn("VERIFY_SSL", errors.getvalue())
        self.assertIn("suppressed", errors.getvalue())
        self.assertNotIn("monitor.example", errors.getvalue())

    def test_invalid_settings(self):
        for extra in ("RCLONE_REMOTE_NAME=missing", "TARGET=${HOME}", "SCHEDULE_TIME=06:00"):
            with self.assertRaises(migrate.MigrationError):
                migrate.prepare(self.env.read_text() + extra, "[remote]", self.key.read_text())
