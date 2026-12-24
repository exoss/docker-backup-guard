# Docker Backup Guard v1.3.0-rc.1

Release candidate for ARM64 and AMD64. Test with a separate backup directory and remote destination. Verify a restore before switching production jobs.

`docker pull ghcr.io/exoss/docker-backup-guard:1.3.0-rc.1`

- Full, single-container and Portainer backups track independent results. Failed and partial runs alert operators. The full monitor reports success only after cloud verification.
- Filesystem archives now wrap a metadata-preserving tar in 7z. See the README for both restore layouts.
- Existing archives remain untouched. Remote expiry respects `MIN_KEEP_BACKUPS=2` per scope. Set `RETENTION_DAYS=0` to disable expiry. Pending uploads retry automatically.
- Tune `RCLONE_TIMEOUT_SECONDS=10800`, `COPY_TIMEOUT_SECONDS=300` and `MIN_FREE_MB=512` for the host. Hashless providers require an extra download.
- Persist the backup directory for locking and restart recovery. Back up the key and password separately. Unreadable encrypted settings now stop affected operations.
