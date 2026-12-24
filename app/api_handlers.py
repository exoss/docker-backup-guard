# This module manages API requests and Portainer integration.
import requests
import os
import urllib.parse
import logging
import urllib3
import re
from dotenv import load_dotenv
from app.config import get_env_bool, require_success
from app.security import decrypt_value
import warnings

# Logging settings
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

class APIHandler:
    _shared_session = None

    @classmethod
    def _get_session(cls):
        if cls._shared_session is None:
            cls._shared_session = requests.Session()
        return cls._shared_session

    def __init__(self):
        # Load .env file
        env_path = ".env/config.env" if os.path.isdir(".env") else ".env"
        load_dotenv(dotenv_path=env_path, interpolate=False)
        
        self.session = self._get_session()
        self.portainer_url = os.getenv("PORTAINER_URL")
        self.portainer_token = decrypt_value(os.getenv("PORTAINER_TOKEN"))
        self.gotify_url = os.getenv("GOTIFY_URL")
        self.gotify_token = decrypt_value(os.getenv("GOTIFY_TOKEN"))
        self.healthcheck_url = decrypt_value(os.getenv("HEALTHCHECK_URL"))
        self.verify_ssl = get_env_bool("VERIFY_SSL", True)

    def send_gotify_notification(self, title, message, priority=5):
        """Sends notification via Gotify."""
        if not self.gotify_url or not self.gotify_token:
            logger.warning("Gotify URL or Token missing. Notification could not be sent.")
            return False

        try:
            url = urllib.parse.urljoin(self.gotify_url.rstrip("/") + "/", "message")
            headers = {"X-Gotify-Key": self.gotify_token}
            payload = {
                "title": title,
                "message": message,
                "priority": priority
            }
            response = self.session.post(
                url,
                headers=headers,
                json=payload,
                timeout=10, allow_redirects=False,
                verify=self.verify_ssl,
            )
            require_success(response)
            logger.info(f"Gotify notification sent: {title}")
            return True
        except requests.exceptions.RequestException as e:
            logger.error(f"Gotify notification error ({type(e).__name__})")
            return False

    def send_healthcheck_ping(self, status="success"):
        """Pings the Healthcheck URL."""
        if not self.healthcheck_url:
            return

        try:
            # Simple logic to append /fail to the URL (HC.io standard)
            url = self.healthcheck_url.rstrip("/")
            if status == "fail":
                url = f"{url}/fail"
            
            response = self.session.get(url, timeout=10, allow_redirects=False, verify=self.verify_ssl)
            require_success(response)
            logger.info(f"Healthcheck ping sent ({status}).")
        except Exception as e:
            logger.error(f"Healthcheck ping error ({type(e).__name__})")

    def download_portainer_backup(self, output_path, _password=None):
        """
        Downloads Portainer configuration backup via API.
        POST /api/backup
        """
        if not self.portainer_url or not self.portainer_token:
            logger.warning("Portainer credentials missing. Cannot perform API backup.")
            return False

        headers = {"X-API-Key": self.portainer_token}
        
        # Ensure URL doesn't end with slash
        base_url = self.portainer_url.rstrip("/")
        url = f"{base_url}/api/backup"
        
        # Payload: Portainer expects a JSON with password if encryption is desired.
        # If password is None/Empty, it might return unencrypted or fail depending on version.
        # We'll use the provided password (usually system backup password) for security.
        payload = {}
            
        try:
            logger.info("Requesting Portainer backup")
            if self.verify_ssl:
                response = self.session.post(
                    url,
                    headers=headers,
                    json=payload,
                    stream=True,
                    timeout=60, allow_redirects=False,
                    verify=True,
                )
            else:
                with warnings.catch_warnings():
                    warnings.simplefilter(
                        "ignore", urllib3.exceptions.InsecureRequestWarning
                    )
                    response = self.session.post(
                        url,
                        headers=headers,
                        json=payload,
                        stream=True,
                        timeout=60, allow_redirects=False,
                        verify=False,
                    )
            
            # Log status code and headers for debugging
            logger.info(f"Portainer Backup Response Status: {response.status_code}")
            require_success(response)
            
            # Check Content-Type to ensure we didn't get a JSON error or HTML page
            content_type = response.headers.get("Content-Type", "").lower()
            logger.info(f"Received Content-Type: {content_type}")

            if "json" in content_type or "text" in content_type:
                logger.error("Unexpected Portainer response type")
                return None
            
            save_path = output_path
            try:
                if os.path.isdir(output_path):
                    disposition = response.headers.get("Content-Disposition") or ""
                    suggested = None
                    m = re.search(r'filename\\*?=(?:"?)([^";]+)', disposition, flags=re.IGNORECASE)
                    if m:
                        suggested = os.path.basename(m.group(1).strip())
                    if not suggested:
                        if "gzip" in content_type:
                            suggested = "portainer_backup.tar.gz"
                        elif "x-tar" in content_type:
                            suggested = "portainer_backup.tar"
                        else:
                            suggested = "portainer_backup.bin"
                    save_path = os.path.join(output_path, suggested)
            except Exception:
                pass

            with open(save_path, 'wb') as f:
                for chunk in response.iter_content(chunk_size=8192):
                    f.write(chunk)
            
            file_size = os.path.getsize(save_path)
            if file_size < 100:
                logger.error("Portainer backup is too small")
                return None
                    
            logger.info(f"Portainer backup downloaded successfully: {save_path}")
            return save_path
            
        except requests.exceptions.RequestException as e:
            logger.error(f"Portainer API Backup error ({type(e).__name__})")
            return None

    @classmethod
    def test_portainer_connection(cls, url, token, *, verify_ssl=None):
        """Tests connectivity to Portainer API using provided credentials."""
        if not url or not token:
            return None

        headers = {"X-API-Key": token}
        if verify_ssl is None:
            verify_ssl = get_env_bool("VERIFY_SSL", True)
        session = cls._get_session()
        try:
            # Ensure URL doesn't end with slash
            base_url = url.rstrip("/")
            # Fetch endpoints list as a test
            api_url = f"{base_url}/api/endpoints"
            if verify_ssl:
                response = session.get(api_url, headers=headers, timeout=5, allow_redirects=False, verify=True)
            else:
                with warnings.catch_warnings():
                    warnings.simplefilter(
                        "ignore", urllib3.exceptions.InsecureRequestWarning
                    )
                    response = session.get(
                        api_url, headers=headers, timeout=5, allow_redirects=False, verify=False
                    )
            require_success(response)
            return response.json()
        except requests.exceptions.RequestException as e:
            logger.error(f"Portainer Connection Test failed ({type(e).__name__})")
            return None

    @classmethod
    def test_gotify_connection(cls, url, token, *, verify_ssl=None):
        """Tests connectivity to Gotify API using provided credentials."""
        if not url or not token:
            return False

        try:
            # Send a test message
            api_url = urllib.parse.urljoin(url.rstrip("/") + "/", "message")
            headers = {"X-Gotify-Key": token}
            if verify_ssl is None:
                verify_ssl = get_env_bool("VERIFY_SSL", True)
            payload = {
                "title": "Test Notification",
                "message": "This is a test message from Docker Backup Guard.",
                "priority": 5
            }
            session = cls._get_session()
            response = session.post(
                api_url,
                headers=headers,
                json=payload,
                timeout=5, allow_redirects=False,
                verify=verify_ssl,
            )
            require_success(response)
            return True
        except requests.exceptions.RequestException as e:
            logger.error(f"Gotify Connection Test failed ({type(e).__name__})")
            return False
