import sys
import unittest
from unittest.mock import MagicMock, patch

# Mock dependencies that are not available in the test environment
for mod in ['docker', 'dotenv', 'requests', 'urllib3', 'schedule', 'streamlit']:
    if mod not in sys.modules:
        sys.modules[mod] = MagicMock()

from app.scheduler_service import _prepare_heartbeat_url, send_heartbeat
from app import scheduler_service

class TestSchedulerService(unittest.TestCase):
    @patch.object(scheduler_service, "MARKER")
    @patch.object(scheduler_service, "BackupEngine")
    @patch.object(scheduler_service, "schedule")
    def test_heartbeat_change_keeps_backup_job(self, jobs, engine, marker):
        env = scheduler_service.os.environ
        with patch.dict(env, SCHEDULE_ENABLE="true", SCHEDULE_TIME="03:00",
                        HEARTBEAT_INTERVAL="1", HEARTBEAT_URL="https://example.com",
                        BACKUP_MODE="full"), patch.object(scheduler_service, "load_dotenv"), \
                patch.object(scheduler_service.time, "sleep", side_effect=[None, None, KeyboardInterrupt]):
            jobs.run_pending.side_effect = lambda: env.update(HEARTBEAT_INTERVAL="2")
            with self.assertRaises(KeyboardInterrupt):
                scheduler_service.scheduler_loop()
        jobs.every.return_value.day.at.assert_called_once_with("03:00")
        self.assertEqual(jobs.run_pending.call_count, 2)
        self.assertEqual([call.args for call in jobs.clear.call_args_list],
                         [("backup",), ("heartbeat",), ("heartbeat",)])

    def test_prepare_heartbeat_url_empty(self):
        self.assertEqual(_prepare_heartbeat_url(""), "")
        self.assertEqual(_prepare_heartbeat_url(None), "")

    def test_prepare_heartbeat_url_non_push(self):
        url = "http://example.com/api/status"
        self.assertEqual(_prepare_heartbeat_url(url), url)

    def test_prepare_heartbeat_url_push_valid(self):
        url = "http://uptime.kuma/api/push/xyz"
        expected_url = "http://uptime.kuma/api/push/xyz?status=up&msg=Scheduler+running"
        self.assertEqual(_prepare_heartbeat_url(url), expected_url)

    def test_prepare_heartbeat_url_push_with_existing_query(self):
        url = "http://uptime.kuma/api/push/xyz?foo=bar"
        expected_url = "http://uptime.kuma/api/push/xyz?foo=bar&status=up&msg=Scheduler+running"
        self.assertEqual(_prepare_heartbeat_url(url), expected_url)

    @patch('urllib.parse.urlparse', side_effect=Exception("Mocked parse exception"))
    def test_prepare_heartbeat_url_exception(self, _mock_parse):
        url = "http://uptime.kuma/api/push/xyz"
        self.assertEqual(_prepare_heartbeat_url(url), url)

    @patch('app.scheduler_service.BackupEngine')
    def test_run_backup_job_invokes_engine(self, mock_engine_class):
        engine_instance = mock_engine_class.return_value

        scheduler_service.run_backup_job()

        mock_engine_class.assert_called_once_with()
        engine_instance.perform_backup.assert_called_once_with()

    @patch('app.scheduler_service.logger.warning')
    @patch('app.scheduler_service._heartbeat_session.get')
    def test_send_heartbeat_success(self, mock_get, mock_warning):
        response = MagicMock()
        response.status_code = 200
        mock_get.return_value = response

        send_heartbeat("http://example.com/heartbeat")

        mock_get.assert_called_once_with("http://example.com/heartbeat", timeout=10, allow_redirects=False, verify=True)
        response.raise_for_status.assert_called_once()
        self.assertFalse(mock_warning.called)

    @patch('app.scheduler_service.get_env_bool', return_value=False)
    @patch('app.scheduler_service.logger.warning')
    @patch('app.scheduler_service._heartbeat_session.get')
    def test_send_heartbeat_respects_verify_ssl(self, mock_get, mock_warning, _mock_get_env_bool):
        response = MagicMock()
        response.status_code = 200
        mock_get.return_value = response

        send_heartbeat("https://example.com/heartbeat")

        mock_get.assert_called_once_with("https://example.com/heartbeat", timeout=10, allow_redirects=False, verify=False)
        response.raise_for_status.assert_called_once()
        self.assertFalse(mock_warning.called)

    @patch('app.scheduler_service.logger.warning')
    @patch('app.scheduler_service._heartbeat_session.get')
    def test_send_heartbeat_http_error_logs_warning(self, mock_get, mock_warning):
        response = MagicMock()
        response.raise_for_status.side_effect = Exception("404 Client Error")
        mock_get.return_value = response

        send_heartbeat("http://example.com/missing")

        mock_get.assert_called_once_with("http://example.com/missing", timeout=10, allow_redirects=False, verify=True)
        mock_warning.assert_called_once()
        self.assertEqual("Heartbeat failed", mock_warning.call_args[0][0])

if __name__ == '__main__':
    unittest.main()


class TestSchedulerHealth(unittest.TestCase):
    def test_backup_does_not_block_loop(self):
        from threading import Event
        started, release = Event(), Event()
        def job():
            started.set()
            release.wait(3)
        with patch.object(scheduler_service, "run_backup_job", job):
            worker = scheduler_service.start_backup_job()
            try:
                self.assertTrue(started.wait(1))
                self.assertTrue(worker.is_alive())
                self.assertIsNone(scheduler_service.start_backup_job())
            finally:
                release.set()
                worker.join(2)

    def test_health_marker(self):
        from app.healthcheck import healthy
        import os
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "alive"
            self.assertFalse(healthy(path))
            path.touch()
            self.assertTrue(healthy(path))
            os.utime(path, (0, 0))
            self.assertFalse(healthy(path))

    def test_shared_monitor_does_not_mask_failed_backups(self):
        with patch.dict("os.environ", HEALTHCHECK_URL="https://example.invalid/job?status=down"):
            with patch.object(scheduler_service._heartbeat_session, "get") as get:
                send_heartbeat("https://example.invalid/job?status=up")
                get.assert_not_called()
