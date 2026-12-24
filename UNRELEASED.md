# Unreleased changes after v1.3.0

## Before upgrading

- Certificate verification now defaults to enabled for Portainer, Gotify, healthchecks and scheduler heartbeats. Existing explicit `VERIFY_SSL=false` remains effective. Prefer a trusted certificate or install the issuing CA. For a private CA, mount a combined CA bundle and set `REQUESTS_CA_BUNDLE` to its path. Test integrations before scheduling the next backup.
- Keep the archive password and a protected copy of `secret.key` outside the backup server. Confirm that you can access the remote independently.
- Use separate heartbeat and backup monitor URLs. A heartbeat using the same endpoint is suppressed to avoid masking a failed backup.

## Operations

- The dashboard and full backup success message identify running and stopped containers with eligible persistent mounts outside the backup plan. Mark intentional exclusions with `backup.enable=false`.
- Long backups run in a worker thread. The scheduler records a timestamp after each successful loop. Docker checks Streamlit and expects a timestamp younger than 90 seconds. A process exit stops the other service. Configure a restart policy such as `unless-stopped`. A stale healthcheck alone does not restart Docker containers.
- Images use Python 3.12 and rclone 1.76.1 with separate SHA-256 checks for AMD64 and ARM64. Direct Python dependencies are pinned. CI installs them before running tests.
