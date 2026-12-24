# Automatic sources on Linux and Raspberry Pi

[Turkish instructions](#türkçe) · [Upgrade guide](UPGRADE.en.md)

Use the helper files from this checkout. The original v2.1.0 tag predates the timer. The helper works with the released image. It needs Python 3.9+, systemd, Docker Compose and a local rootful Docker daemon.

## Prepare the Stack

Save the existing Compose file. For Portainer, export the Stack and its variables, then keep a matching host copy with absolute bind paths. Use the same Compose project name. Check the running deployment with

```sh
docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.project.config_files"}}' docker-backup-guard
```

A path under `/data/compose/` typically belongs to Portainer. Keep both definitions aligned when editing the Stack. The timer uses the host copy. Resolve Portainer variables there because the timer ignores project .env files. Use sudo for Compose commands after installation because the generated override is private. It can reapply that copy after a Portainer redeploy. Keep the image pinned and preserve DNS overrides, ports and timezone. Remove manual `/hostfs/...` and Docker volume source mappings from both base definitions. Keep Guard's four storage mounts and the socket proxy. Reserve `docker-compose.override.yml` for generated sources.

## Install

Run from the checkout as a Docker administrator. Adjust the project and deployment path. Protect the base file and its parent from untrusted writes. The service runs as root.

```sh
sudo install -m 644 tools/guard_sources.py /usr/local/lib/guard-sources.py
sudo install -m 644 deploy/guard-sources.{service,timer} /etc/systemd/system/
sudo tee /etc/guard-sources.conf >/dev/null <<'CONFIG'
PROJECT=docker-backup-guard
BASE=/srv/guard/docker-compose.yml
ROOTS=""
CONFIG
sudo systemctl daemon-reload
sudo python3 -I /usr/local/lib/guard-sources.py -p docker-backup-guard -f /srv/guard/docker-compose.yml --prepare --apply
cd /srv/guard
sudo docker compose --env-file /dev/null -p docker-backup-guard up -d
sudo systemctl enable --now guard-sources.timer
sudo systemctl start guard-sources.service
sudo journalctl -u guard-sources.service -n 10
```

For an already running installation, skip the `up` command and let the service check for changes. A Portainer redeploy may temporarily remove mounts. Start the service immediately after redeploying and verify the journal before running a backup.

## Operation

Set `backup.enable: "true"` on the application and redeploy it. Within about two minutes the helper checks running and stopped containers. With `ROOTS=""`, Guard receives read-only access to the labeled containers’ local bind files, directories and Docker volumes, including volumes on a custom Docker data disk. No per-directory settings are needed. System mounts, the host root, Docker internals, symlink paths and Guard storage are excluded or rejected. Review all mounts before labeling a container, including configuration files.

When upgrading an existing timer, install the new helper and clear the old `ROOTS` value in `/etc/guard-sources.conf`. Run `sudo systemctl start guard-sources.service`. To restrict bind paths explicitly, use `ROOTS="--allow-root /srv/apps"` and pass the same option during preparation. A selected directory includes its entire subtree. Keep unrelated data outside it.

A source change briefly recreates Guard alone. Jobs and pending recovery markers defer changes. During preparation a rejected path stops the upgrade. During regular checks the timer applies valid sources and reports rejected sources as errors. Correct the path, rerun the service and check the log. Removing a label requires recreating the application container. The timer checks file identities to detect replacements at unchanged paths. If startup fails, it attempts to restore the previous override. A pending marker allows recovery after interruption. Otherwise a stopped Guard stays stopped. The timer never pulls an image.

Before rollback, run `sudo systemctl disable --now guard-sources.timer`, wait for the service to finish and move the generated override aside. Restore the saved base file and follow the rollback guide.

## Türkçe

Bu çalışma kopyasındaki araçları kullanın. İlk v2.1.0 etiketi zamanlayıcıyı içermez. Pi üzerinde Portainer Stack dosyasını ve değişkenlerini yedekleyin. Yukarıdaki `docker inspect` komutuyla proje adını bulun. Portainer ve sunucudaki Compose dosyalarında aynı mutlak yolları kullanın. Elle eklenen kaynakları çıkarın. Guard’ın dört veri bağlantısını, proxy ayarlarını, saat dilimini ve varsa `extra_hosts` değerini koruyun. Stack değişikliklerini sunucudaki dosyaya da uygulayın. Portainer değişkenlerini burada gerçek değerleriyle tanımlayın. Zamanlayıcı proje .env dosyasını okumaz. Özel ek dosya için kurulumdan sonra Compose komutlarını sudo ile çalıştırın.

[Kurulum komutlarında](#install) proje adını ve dosya yolunu uyarlayın. Servis root olarak çalışır. Dosyaları yalnızca yöneticiler değiştirebilsin. Guard zaten çalışıyorsa `up` adımını atlayın. Portainer üzerinden yeniden dağıtım sonrasında servisi hemen çalıştırıp günlüğü kontrol edin.

Uygulamaya `backup.enable: "true"` etiketini ekleyip yeniden dağıtın. Yaklaşık iki dakika içinde yalnızca etiketli kaynaklar salt okunur bağlanır. `ROOTS=""` ile uygulama dosyaları, dizinleri ve Docker birimleri hangi diskte olursa olsun otomatik bulunur. Kök dosya sistemi, sistem bağlantıları, Docker iç dizinleri, sembolik bağlantılar ve Guard’ın kendi verileri kapsam dışıdır. Etiketi eklemeden önce yapılandırma dosyaları dahil tüm bağlantıları gözden geçirin.

Mevcut zamanlayıcıyı güncellerken yeni betiği kurun, `/etc/guard-sources.conf` içinde `ROOTS=""` ayarlayın ve `sudo systemctl start guard-sources.service` çalıştırın. İsteğe bağlı dizin sınırı için `ROOTS="--allow-root /srv/apps"` ayarlayıp aynı seçeneği hazırlık komutuna ekleyin. Seçilen dizinin tüm alt ağacı okunabilir.

Yollar değişince yalnız Guard kısa süreliğine yeniden oluşturulur. Etkin işler veya bekleyen kurtarma işlemleri değişikliği erteler. Hazırlık sırasında geçersiz bir yol geçişi durdurur. Normal kontrollerde geçerli kaynaklar uygulanır ve hatalı yollar raporlanır. Aynı yoldaki dosya değişimleri de algılanır. Başlatma başarısız olursa araç önceki bağlantıları geri yüklemeyi dener. Günlüğü inceleyip hatayı düzeltin ve servisi yeniden çalıştırın. Geri dönüşten önce zamanlayıcıyı `sudo systemctl disable --now guard-sources.timer` ile kapatın. Servis bitince üretilen ek dosyayı ayırıp eski Stack’i geri yükleyin.
