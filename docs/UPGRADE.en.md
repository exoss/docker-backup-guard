# Upgrade Docker Backup Guard from 1.3.0 to 2.1.0

[Turkish guide](UPGRADE.md) · [README](../README.md) · [Release notes](../v2.1.0_RELEASE_NOTES.md)

You can upgrade directly. Schedule a maintenance window and let all backup and recovery jobs finish. **Never run two versions against the same backup directory.** Keep your last verified full backup until you have restored data from both versions.

The commands below assume Linux, Docker Compose, the stock v1.3.0 project directory and a separate checkout of the new release. Run each step in order and stop on any error.

## Portainer and automatic preparation

The original v2.1.0 tag only supports the manual instructions below. For the new helpers, use this checkout as `../guard-2.1.0` and skip the clone command. Export the Portainer Stack and variables first. Check the [project name and host paths](AUTOMATIC_SOURCES.md). Run the updated pinning script with your original Compose project. It checks the image version label. If `latest` already moved, save the current deployment separately and recover the original image by verified digest or from an independent archive. Never label the new image as a rollback copy.

After steps 1 and 2, the following command replaces the two offline commands in step 3 for installations with an existing key. Set the actual project and approved roots. Pass any custom `GUARD_OLD_ENV` and `GUARD_OLD_RCLONE` values explicitly through `sudo env`.

```sh
sudo env COMPOSE_PROJECT_NAME=docker-backup-guard bash ../guard-2.1.0/tools/prepare_upgrade.sh --allow-root /opt
```

The helper checks and applies migration offline, generates read-only mounts, then tests Portainer API access, Gotify TLS and remote listing from a separate container. It leaves Guard stopped. A failed probe leaves migrated settings in place. Correct the endpoint, certificate or DNS mapping and retry. A reverse proxy may require an explicit `extra_hosts` mapping to resolve its certificate hostname locally. Finish login setup and [install the timer](AUTOMATIC_SOURCES.md#install) instead of entering sources manually. Disable the timer before rollback.

## 1. Preserve the running installation

From the old project directory, download the new files into an unused sibling directory. Leave the old containers in place until the pinning script finishes.

```sh
umask 077
git clone --branch v2.1.0 --depth 1 https://github.com/exoss/docker-backup-guard.git ../guard-2.1.0
bash ../guard-2.1.0/tools/preserve_legacy.sh
cp -n docker-compose.yml compose.v130.yml
docker image save -o guard-v130-images.tar $(docker compose -f compose.v130.yml -f compose.v130-pinned.yml config --images)
```

The script tags the exact application and proxy images used by the containers. Record both printed IDs. Check that the copied Compose file is current and the image archive is nonempty. If you already have files with these names, move those copies to safe storage before starting. For custom projects, preserve your original project name, Compose overrides, timezone and mount paths. Use the same `COMPOSE_PROJECT_NAME` and `COMPOSE_FILE` when locating the old containers.

Store the two Compose files, image archive, original settings, rclone configuration and `backups/secret.key` privately off the host. Save the **archive password** separately. The key decrypts settings. Restoring a 7z archive requires its password.

Stop the old project using its original configuration.

```sh
docker compose down
```

## 2. Install the new Compose files

Stay in the old project directory so that `./backups` still points to your original data. After saving custom files, install just the deployment files from the new checkout.

```sh
mkdir -p deploy config/guard keys migration logs
cp ../guard-2.1.0/deploy/docker-proxy.cfg deploy/
cp ../guard-2.1.0/docker-compose.yml ../guard-2.1.0/compose.migrate.yml .
unset GUARD_IMAGE COMPOSE_FILE
docker compose --env-file /dev/null pull
```

Keep the new configuration and key directories empty for the first migration. Both services use the same pinned 2.1.0 image. The commands use `--env-file /dev/null` to prevent Compose from interpreting the old application settings.

| Original host path | New host path |
| --- | --- |
| `.env` or `.env/config.env` | `config/guard/config.env` |
| `config/rclone/rclone.conf` or its child `rclone.conf` | `config/guard/rclone.conf` |
| `backups/secret.key` | `keys/secret.key` |
| `backups/` | Shared in place, including the archive index and pending uploads |

If you used the alternate layout from the previous README, run `export GUARD_OLD_ENV=./app/.env GUARD_OLD_RCLONE=./rclone.conf`. For custom paths, set these variables to the actual files. Keep them set for rollback. If you supplied the backup password through Compose alone, add it to a private copy of the old settings with mode `0600` and point `GUARD_OLD_ENV` to that copy.

## 3. Check and apply offline

```sh
docker compose --env-file /dev/null -f compose.migrate.yml run --rm --no-deps migrate check
```

The check validates the saved values, key and rclone remote name locally. Test cloud connectivity separately. Resolve variable references, duplicate keys and multiline values in a private copy. If the original installation never had a key and **all** settings are plaintext, append `--initialize-key` to both commands. Encrypted values require the original key.

```sh
docker compose --env-file /dev/null -f compose.migrate.yml run --rm --no-deps migrate apply
```

Protect `migration/v1.3.0/`. It contains original and prepared secrets. If interrupted, repeat `apply` with unchanged inputs. The helper refuses conflicting files and blocks normal startup until migration completes. Leave the marker in place.

If the helper reports a missing or weak dashboard login, set a username and a password of at least 12 characters locally.

```sh
docker compose --env-file /dev/null run --rm --no-deps docker-backup-guard python -m app.settings
```

## 4. Restore source access before startup

The old schedule can run as soon as the application starts. Check the timezone, retention period and rclone destination. Finish pending transfers before changing destinations. TLS verification defaults to enabled. Test certificates and use separate endpoints for scheduler heartbeats and backup results.

For manual installations, add every selected source to the application service's `volumes` list in `docker-compose.yml`. This example fails if the host directory is missing.

```yaml
- type: bind
  source: /srv/git
  target: /hostfs/srv/git
  read_only: true
  bind:
    create_host_path: false
```

For named volumes, bind their actual Docker data directories read-only at the same absolute paths inside the container. Keep the new proxy and loopback port settings. The old Compose layout is supported temporarily with read-only dashboard settings, but retains the old disk access and port exposure.

## 5. Verify the upgrade

```sh
docker compose --env-file /dev/null config -q
docker compose --env-file /dev/null up -d
docker compose --env-file /dev/null ps
```

1. Check container health and open `http://127.0.0.1:8501` on the host. From another machine, use an SSH tunnel such as `ssh -L 8501:127.0.0.1:8501 user@server`.
2. Check the protected containers, schedule, destination and monitor delivery.
3. In **Recovery**, restore an old archive into a private directory. Old archives lack a live restore map. For an unmapped tar containing external symlinks or FIFOs, opt into partial recovery only after reviewing the consequences. Check `omissions.json`.
4. Run a new backup. Restore a sample from the remote and compare the contents with the source. Review any partial result before relying on it. [Recovery and retention](../README.md#verified-backups-and-recovery) explains omissions and expiry.

## 6. Roll back if needed

Wait for jobs to finish. Keep the original inputs and migration snapshot available. Run these commands from the same directory.

```sh
docker compose --env-file /dev/null down
docker compose --env-file /dev/null -f compose.migrate.yml run --rm --no-deps migrate rollback
```

Rollback blocks 2.1.0 startup. It cannot reverse cloud changes, expired backups or application data changes. If the pinned images are missing, run `docker image load -i guard-v130-images.tar`. Restore any original overrides and verify the image IDs against your records.

```sh
docker compose -f compose.v130.yml -f compose.v130-pinned.yml up -d --no-build --pull never
docker compose -f compose.v130.yml -f compose.v130-pinned.yml images
```

To return to 2.1.0, stop the old stack with `docker compose -f compose.v130.yml -f compose.v130-pinned.yml down`. Repeat steps 3–5. The helper retains newer settings and refreshed rclone credentials when the original files are unchanged.

If both copies changed, keep both private and reconcile them before resuming. Do not overwrite a changed key. When you have verified that the new configuration is current and the original key is unchanged, you can select the saved files under `migration/v1.3.0/original/` using `GUARD_OLD_ENV` and `GUARD_OLD_RCLONE` for the original inputs.
