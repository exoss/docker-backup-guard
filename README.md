# Docker Backup Guard

![Docker](https://img.shields.io/badge/docker-%230db7ed.svg?style=for-the-badge&logo=docker&logoColor=white)
![Python](https://img.shields.io/badge/python-3670A0?style=for-the-badge&logo=python&logoColor=ffdd54)
![Streamlit](https://img.shields.io/badge/Streamlit-FF4B4B?style=for-the-badge&logo=Streamlit&logoColor=white)
![Rclone](https://img.shields.io/badge/Rclone-333333?style=for-the-badge&logo=rclone&logoColor=white)
![Version](https://img.shields.io/badge/version-v2.1.0--rc.2-blue?style=for-the-badge)

**Docker Backup Guard** is a robust, user-friendly backup automation tool for Docker containers. It combines a modern web interface with powerful background workers to ensure your data is safe, encrypted, and synced to the cloud.

Designed for **Raspberry Pi** and Linux servers, it supports both **Volume/Bind Mount backups** and **Portainer Configuration backups**.

## 🚀 Key Features

### 📦 Backup & Restore
*   **Smart Volume Detection:** Automatically finds volumes and bind mounts for containers labeled with `backup.enable=true`.
*   **Portainer API Integration:** Specifically designed to backup Portainer configurations via its API, avoiding database corruption risks.
*   **Grouped snapshots:** Stops active containers sharing a stack or overlapping mounts and restarts them before compression.
*   **AES-256 Encryption:** All backups are compressed and encrypted using standard libraries.
*   **Cloud Sync:** Built-in **Rclone** support to sync backups to Google Drive, S3, Dropbox, and 40+ other providers.

### 🖥️ Modern Web UI
*   **Dashboard:** View system status, last backup stats, and protected container list.
*   **Settings Editor:** Configure schedules, retention policies, and cloud settings directly from the browser.
*   **Rclone Config Editor:** Replace the rclone configuration without displaying the stored file.
*   **Action Center:** Manually trigger backups for specific containers or run a full system backup.
*   **Logs & Monitoring:** Read recent system logs.
*   **Multilingual:** Fully localized in **English**, **Türkçe**, and **Deutsch**.

### 🤖 Automation & Security
*   **Scheduled Backups:** Built-in scheduler runs daily backups at your specified time.
*   **Notifications:** Integrated **Gotify** support for success/failure alerts.
*   **Healthchecks:** Supports **Uptime Kuma** / Healthcheck.io pings to monitor backup job heartbeat.
*   **Secure:** Encrypted `.env` storage for sensitive tokens. Password-protected Web UI.

---

## 🛠️ Installation

### New installations

Run these commands from the checked-out release. Keep the supplied Compose file and `deploy/docker-proxy.cfg` together.

```sh
umask 077
mkdir -p config/guard keys backups logs
docker compose build
docker compose run --rm --no-deps docker-backup-guard python -m app.access
```

1. Keep the printed code private. It expires in 15 minutes. Rerun the command to replace it.
2. Add read-only source mounts in `docker-compose.yml` for every selected container. For example, map `/srv/git:/hostfs/srv/git:ro`. For a named volume, mount its actual Docker data directory at the same path inside the container. The default configuration grants no access to host backup sources.
3. Run `docker compose up -d` and open `http://127.0.0.1:8501` on the host. For remote use, tunnel the local port over SSH or configure a TLS reverse proxy. Keep the Docker control network private.
4. Enter the code, choose a web password of at least 12 characters and save your backup password separately. Configure the remote and optional monitoring services. Use final service URLs. Redirects are rejected.
5. Check the first backup and restore a sample before enabling scheduled backups.

### Upgrading from an earlier release

Stop the old project after its backup completes. Keep a protected copy of its configuration and keys. Prepare the new directories as above. Before the first start, migrate the following files with mode `0600`. Use the original paths from your previous mounts.

| Previous file | New host path |
| --- | --- |
| `.env` or `.env/config.env` | `config/guard/config.env` |
| `config/rclone/rclone.conf` | `config/guard/rclone.conf` |
| `backups/secret.key` | `keys/secret.key` |

Keep the original encryption key. Once migration and a test recovery are verified, remove the old copy from the backup directory. Use one setting per line. Configuration variables are read literally without interpolation. Recreate your source mounts explicitly and verify that the remote name and destination match the previous configuration. The rclone path is fixed.

If the backup password is missing, restore the original value first. For an existing configuration with missing or short web credentials, run `docker compose run --rm --no-deps docker-backup-guard python -m app.settings` locally. Restart the service after external edits. Saved secrets are hidden. Empty secret fields preserve their values. To remove an integration, clear its URL and token in the configuration file while stopped.

### Dependency maintenance

The Docker build installs the Python 3.12 lock with hashes. Update `requirements.in`, run `uv pip compile --python-version 3.12 --generate-hashes --no-header --only-binary=:all: -o requirements.txt requirements.in`, and test both architectures before publishing. Pillow 13.0.0 is still covered by [GHSA-rr9w-vmjp-9cg9](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9). Review the advisory before promoting this candidate.

---


## ⚙️ Configuration

### Label Your Containers
To tell Docker Backup Guard which containers to backup, simply add the label `backup.enable=true` to them in your `docker-compose.yml` or via Portainer.

```yaml
services:
  my-database:
    image: postgres:14
    labels:
      - "backup.enable=true"
```

### Environment Variables
The application manages these automatically via the UI, but you can manually edit `config/guard/config.env`:

| Variable | Description | Default |
| :--- | :--- | :--- |
| `BACKUP_PASSWORD` | Password for AES-256 backup encryption (required) | — |
| `PORTAINER_URL` | Portainer server URL (optional, for API backup) | — |
| `PORTAINER_TOKEN` | Portainer API access token | — |
| `GOTIFY_URL` | Gotify server URL for push notifications | — |
| `GOTIFY_TOKEN` | Gotify app token | — |
| `HEALTHCHECK_URL` | Healthcheck.io or Uptime Kuma push URL | — |
| `VERIFY_SSL` | `true` / `false` for strict TLS certificate verification on outbound monitoring/API requests | `true` |
| `HEARTBEAT_URL` | Uptime Kuma push URL for periodic "system alive" pings | — |
| `HEARTBEAT_INTERVAL` | Minutes between heartbeat pings (0 = disabled) | `0` |
| `SCHEDULE_ENABLE` | `true` / `false` to enable daily backups | `false` |
| `SCHEDULE_TIME` | Time of day to run backup (24h format) | `03:00` |
| `RETENTION_DAYS` | Days before verified remote backups expire (0 disables expiry) | `7` |
| `TZ` | Timezone for scheduler | `Europe/Berlin` |
| `LANGUAGE` | UI language: `en`, `tr`, or `de` | `en` |
| `WEB_UI_USERNAME` | Web dashboard login username | `admin` |
| `WEB_UI_PASSWORD` | Web dashboard login password | Required at setup |
| `RCLONE_REMOTE_NAME` | Name of the remote in `rclone.conf` | `remote` |
| `RCLONE_DESTINATION` | Cloud destination path for backups | `backups` |

---

## ☁️ Cloud Sync (Rclone) setup
If you don't have an `rclone.conf` yet:
1.  **Use the UI:** The Settings tab includes an editor where you can paste a config generated on another machine (Windows/Mac).
2.  **Generate Locally:** Run `rclone config` on your PC, follow the steps for Google Drive/S3/Dropbox, and copy the output to the Web UI.


---

## 🛡️ Security
*   **Web UI Access:** Sessions expire after 30 minutes idle or eight hours total. Five failed attempts in five minutes pause verification for the current UI process until the oldest failure expires.
*   **Encryption:** The UI hashes new web passwords and encrypts backup passwords, tokens and monitor URLs with Fernet. Keep the rclone file private.
*   **Backup Encryption:** Archives are encrypted with AES-256. You **must** remember your backup password to restore data!
*   **TLS Verification:** Certificate verification defaults to enabled for Portainer, Gotify, heartbeat and backup healthchecks. Existing explicit settings are preserved.

---

## 📜 Logs & Troubleshooting
*   Logs are viewable in the **Logs** tab of the dashboard.

---

## Release channels

Build this candidate locally from its tag. Stable versions update `latest`. The `edge` tag follows the default branch. Pre-release tags are intended for isolated testing.

---

## 📁 Project Structure
```
.
├── app/
│   ├── engine.py              # Core backup/restore logic
│   ├── api_handlers.py        # Portainer & Gotify API client
│   ├── scheduler_service.py   # Background scheduler + heartbeat
│   ├── ui.py                  # Streamlit web dashboard
│   ├── security.py            # Fernet encryption utilities
│   ├── languages.py           # i18n translations (en/tr/de)
│   └── tests/
├── tests/                     # Unit tests
├── main.py                    # Streamlit entry point
├── Dockerfile
├── docker-compose.yml
├── entrypoint.sh              # Launches scheduler + web UI
├── requirements.txt
└── .env.example               # Environment config template
```

---

**License:** MIT

## Verified backups and recovery

Set the following options in the environment or config file. Restart the service after changes.

| Option | Default | Purpose |
| --- | --- | --- |
| `RCLONE_TIMEOUT_SECONDS` | 10800 | Timeout per transfer or remote verification |
| `COPY_TIMEOUT_SECONDS` | 300 | Timeout per source path |
| `MIN_KEEP_BACKUPS` | 2 | Minimum verified copies per scope, at least one |
| `MIN_FREE_MB` | 512 | Free space reserve in MiB beyond the estimated three copies of source data |

Persist `/backups` across restarts. Keep `keys/secret.key` separately. The backup directory contains the job journal, the upload index and pending archives. Keep the backup password and a protected key copy off the server. Losing the key prevents reading encrypted settings. Restore the original key before retrying.

A full run includes stopped labeled containers, groups overlapping mounts, stops active members, copies data and restarts services before compression. Previously stopped members stay stopped. A symlink anywhere in the mount source path is reported as incomplete. Tar archives retain links inside the archive tree. Excluded external links produce a partial backup. New filesystem archives contain `hostfs.tar` inside encrypted 7z. The engine tests the archive and compares remote size and hashes. Without a common hash, verification downloads the object again. Budget for extra bandwidth and temporary disk use.

Failed uploads stay local for retry on the next run. Keep the same rclone destination until pending uploads finish. A missing pending file or changed target suspends automatic expiry. Investigate the archive index and preserve all remaining copies before manual reconciliation. Monitor free space and investigate persistent failures. Only verified uploads release their local copy. Expiry applies to indexed, complete remote backups separately for full runs, individual container IDs and Portainer. Partial and legacy archives require manual review. A partial backup never triggers expiry. Only full runs signal monitor success. If notification delivery fails, other failed jobs can also signal monitor failure.

### Restore to an empty directory

Use a trusted archive and enter the password when prompted. Inspect paths before restoring any live service.

```sh
7z t /path/to/Backup_example.7z
7z x /path/to/Backup_example.7z
tar -tf hostfs.tar
tar --numeric-owner --acls --xattrs -xpf hostfs.tar
```

Use appropriate privileges to restore ownership. Older 7z files may already contain the `hostfs/` tree. Check nested mounts for duplicate directories such as `data/data` or `logs/logs` before copying. Portainer archives retain their separate API export format.

Startup recovery retries recorded container starts and cleans abandoned staging. Reserve `temp_YYYYMMDD_HHMMSS` and `temp_portainer_YYYYMMDD_HHMMSS` in the backup directory for legacy staging only.

## Monitoring and backup coverage

Review the dashboard warning after deploying a new stack. Give each service with persistent data an explicit `backup.enable` label. Use the string `"true"` to include it or `"false"` to silence an intentional exclusion. A full backup can succeed while other services remain outside the selected scope.

Configure separate `HEARTBEAT_URL` and `HEALTHCHECK_URL` monitors. The first tracks scheduler availability, including during uploads. The second tracks backup results. Check Docker health as well as restart counts. A stalled scheduler fails the healthcheck even when Streamlit responds.

See [upgrade notes](v1.4.0_RELEASE_NOTES.md) for the TLS default and image changes.

## Recovery

Open **Recovery** to list local or cloud 7z files. Select an archive and restore it into a new private directory. The operation continues when the tab closes. Return to the results to see the output path. The default is `/backups/recovery/<id>`. Set `RECOVERY_ROOT` to a separate mounted disk for large jobs. Use the mount list or a relative file path to export selected data. Remove unneeded plaintext outputs manually.

A clean installation can run the following commands inside the image without a Docker socket or the old local index. Mount the rclone configuration, a private writable backup directory and the password file. Set the same remote name and destination as the source machine.

```sh
python -m app.recover --cloud
python -m app.recover --cloud --archive Backup_example.7z --password-file /run/secrets/archive
```

Omit `--cloud` for local archives and `--password-file` for an interactive prompt. Set `BACKUP_SOURCE_ID` to a stable, unique machine name before creating mapped archives. See [format limitations](v1.5.0_RELEASE_NOTES.md) and [disaster recovery design](docs/RECOVERY.md).

## Live directory recovery

Start with an offline restore. Test the data in a separate environment. In **Recovery → Live restore plan**, choose whole data directories and download `restore.json`. Include all related databases, files and shared mounts from one consistent recovery point. Use a single outer mapping for nested paths. Individual file mounts require manual replacement.

For example, to replace existing `/srv/demo/db` and `/srv/demo/git`, mount only their dedicated parent in a separate disposable helper. Set `start_order` to Docker container names in dependency order. The helper stops them in reverse order. Remaining users of the selected mounts are included automatically. For a local named volume map to its existing Docker source directory, with its dedicated parent mounted. Remote volume drivers and mount points that cannot be renamed are unsupported.

```json
{"mounts":{"/opt/db":"/srv/demo/db","/opt/git":"/srv/demo/git"},"start_order":["db","git"]}
```

Use the same backup directory as the application. Mount a custom recovery directory at the same path and set `RECOVERY_ROOT` if configured. Docker access is privileged. Run only on a trusted host. Keep this access separate from the dashboard.

```sh
restore_helper() {
  docker run --rm --network none \
    -v "$PWD/backups:/backups" -v "$PWD/restore.json:/etc/restore.json:ro" \
    -v /srv/demo:/targets/srv/demo -v /var/run/docker.sock:/var/run/docker.sock \
    --entrypoint python docker-backup-guard:local -m app.live "$@"
}
restore_helper preview --result "$RESULT_ID"
# After reviewing all replacements, affected containers and the change sample
restore_helper apply --result "$RESULT_ID" --confirm "$PLAN_CODE"
```

Build the local image with `docker build -t docker-backup-guard:local .`. The result ID comes from the recovery directory name. The plan code is the preview's `confirm` field. The preview lists up to 50 metadata differences per target. **Every selected directory is replaced in full**, including files outside the sample. Ensure service healthchecks test real readiness. Without one only running status is checked. Confirm application behavior independently.

The journal in `/backups/restore_active.json` blocks backups during interrupted recovery. After a power loss run `restore_helper resume` with the original configuration. If recovery fails, inspect the journal and retained directories before restarting anything. Completed jobs have a separate report under `/backups/restore_<run>.json`. Keep hidden sibling directories ending in `.old` or `.new` until the application has been independently verified. These contain plaintext. Remove them manually when safe.

## Optional incremental snapshots

Use a dedicated repository for each host. Keep `BACKUP_MODE=full` during setup. Set a unique `BACKUP_SOURCE_ID`, for example `home-pi`. Mount a **different**, randomly generated repository password as a read-only file and keep a second copy off the server. Set `RESTIC_PASSWORD_FILE=/run/secrets/restic`. Retain the application's 7z password for legacy jobs and Portainer.

The default repository is `rclone:<remote>:<destination>/restic/<BACKUP_SOURCE_ID>`. Set `RESTIC_REPOSITORY` to an explicit rclone location or a mounted absolute directory to override it. Use persistent storage. The Docker image includes Restic and rclone. Run these commands inside the application container.

```sh
# Once per new repository, after checking the destination and saving the password
python -m app.restic init
python -m app.restic list
```

Set `BACKUP_MODE=restic` and restart the service. Start a backup and inspect the new snapshot. To recover after reinstalling, supply the original repository, source ID and password file. **Do not initialize an existing repository.**

```sh
python -m app.restic list
python -m app.restic check --snapshot "$SNAPSHOT_ID"
python -m app.restic restore --snapshot "$SNAPSHOT_ID"
```

Alternatively use **Recovery → Restic**. Restores use the full snapshot ID, `--verify` and the file manifest. The same directory recovery helper works with complete mapped snapshots. Switch back to `full` to resume 7z uploads. This leaves existing snapshots in place.

Restic sends changed blocks from a local staging tree. Dashboard size represents processed bytes. A failed transfer requires a fresh capture. Each successful upload checks the restored map. Every seven days the scheduler checks the repository and restores a sample map when due. It avoids starting maintenance within three hours of a scheduled backup. A manual backup during a check can be rejected by the shared lock. Periodically test a full application recovery separately.

On the first complete backup per scope and after seven days, a successful check permits expiry of verified snapshot IDs in that scope. `RETENTION_DAYS=0` disables deletion. Missing local history, unknown snapshots and partial captures cannot authorize deletion. Keep free space for prune operations. Set `RESTIC_TIMEOUT_SECONDS` to adjust the per-command timeout (default 10800). A timed-out job may leave a repository lock. Verify no job is running before manual maintenance.

For a disposable offline trial of an image built from this checkout:

```sh
docker run --rm --network none --memory 900m -i --entrypoint python docker-backup-guard:local - < tools/restic_trial.py
```
