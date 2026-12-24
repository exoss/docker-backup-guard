# v1.3.0’dan doğrudan 2.1.0’a geçiş

[English upgrade and rollback guide](UPGRADE.en.md)

## Portainer ve otomatik hazırlık

İlk v2.1.0 etiketinde yeni yardımcı araçlar yok. Bu çalışma kopyasını `../guard-2.1.0` olarak kullanın. Portainer Stack dosyasını ve değişkenlerini dışa aktarın. [Proje adını ve sunucudaki yolları](AUTOMATIC_SOURCES.md#türkçe) doğrulayın. Güncel sabitleme aracı imajın sürüm etiketini kontrol eder. `latest` zaten değişmişse mevcut kurulumu ayrı saklayın. Doğrulanmış eski imajı özet kimliğiyle veya önceden alınmış arşivden bulun.

Eski kurulumu koruyup durdurduktan ve yeni dosyaları yerleştirdikten sonra mevcut anahtarınız varsa çevrimdışı `check` ve `apply` komutlarının yerine aşağıdaki komutu kullanabilirsiniz. Proje adını ve izin verilen dizinleri uyarlayın. Özel `GUARD_OLD_ENV` ve `GUARD_OLD_RCLONE` değerlerini de `sudo env` ile geçirin.

```sh
sudo env COMPOSE_PROJECT_NAME=docker-backup-guard bash ../guard-2.1.0/tools/prepare_upgrade.sh --allow-root /opt
```

Araç geçişi çevrimdışı yapar, kaynak bağlantılarını üretir ve ayrı bir konteynerden Portainer API erişimini, Gotify sertifikasını ve uzak dizin listesini denetler. Guard kapalı kalır. Kontrol başarısız olursa aktarılan ayarlar korunur. Adresi, sertifikayı veya DNS kaydını düzeltip tekrarlayın. Yerel ters proxy için sertifikadaki alan adını `extra_hosts` ile eşleştirmek gerekebilir. Panel girişini hazırlayıp elle kaynak eklemek yerine [zamanlayıcıyı kurun](AUTOMATIC_SOURCES.md#türkçe). Geri dönüşten önce zamanlayıcıyı kapatın.

## Önce eski kurulumu koruyun

Ara sürüm kurmanız gerekmez. Yedekleme ve kurtarma işlemlerinin bitmesini bekleyin. Eski proje dizininde, konteynerleri kaldırmadan önce 2.1.0 kaynaklarındaki `tools/preserve_legacy.sh` dosyasını çalıştırın. Özel bir Compose proje adı veya dosyası kullandıysanız aynı `COMPOSE_PROJECT_NAME` ve `COMPOSE_FILE` değerlerini kullanın. Aşağıdaki örnekte yeni kod `../guard-2.1.0` dizinindedir.

```sh
umask 077
bash ../guard-2.1.0/tools/preserve_legacy.sh
cp -n docker-compose.yml compose.v130.yml
docker image save -o guard-v130-images.tar $(docker compose -f compose.v130.yml -f compose.v130-pinned.yml config --images)
docker compose down
```

Her komutun başarılı olduğunu doğrulayın. Aynı isimde eski bir kopya varsa önce ayrı bir dizinde koruyun. Araç, uygulama ve proxy imajlarını mevcut konteynerlerin kimliklerinden etiketler. `compose.v130-pinned.yml`, `compose.v130.yml` ve imaj arşivini depo dışında koruyun. Özel Compose ek dosyalarını da saklayın. İmaj arşivi büyük olabilir. Gerekirse doğrudan başka bir diske yazın.

Eski imajı, Compose dosyasını, ayarları, rclone dosyasını ve `backups/secret.key` dosyasını güvenli bir yerde saklayın. Arşiv parolasını ayrıca koruyun. Bu anahtar ayarlardaki şifreli değerleri açar. Arşivi açmak için parola gerekir.

Aynı yedek dizininde iki sürümü birlikte çalıştırmayın. Özel bağlama yollarını ve saat dilimini kaydedin.

## Geçici uyumluluk

Yeni imaj, eski Compose bağlamaları korunursa `/app/.env` ve `/app/rclone.conf` dosyalarını okur. Bunlar dizinse sırasıyla `config.env` ve `rclone.conf` kullanılır. Anahtar `/backups/secret.key` konumundan okunur. Panelde ayar değişikliği kapalıdır. Geçerli giriş bilgileri ve zamanlama kullanılabilir. Kısa veya varsayılan web parolasını değiştirmek için kalıcı geçiş yapın.

Eski Compose dosyasının geniş disk erişimi ve port ayarları da korunur. Kalıcı kullanım için aşağıdaki adımları izleyin.

## Çevrimdışı geçiş

Eski dosyaları koruyarak yeni kaynakları aynı proje dizinine yerleştirin. Sonraki komutları bu dizinde çalıştırın. `./backups` eski yedek dizini olmalı. Yeni hedefleri boş bırakın. Eski `.env` dosyasını Compose değişkeni olarak yüklememek için komutlarda `--env-file /dev/null` kullanılır.

| Eski kaynak | Yeni hedef |
| --- | --- |
| `.env` veya `.env/config.env` | `config/guard/config.env` |
| `config/rclone/rclone.conf` veya altındaki `rclone.conf` | `config/guard/rclone.conf` |
| `backups/secret.key` | `keys/secret.key` |

Yayın öncesi yerel denemede `pull` komutu yerine [yerel imaj adımlarını](../README.md#release-channels) kullanın. Her iki Compose dosyası da aynı `GUARD_IMAGE` değerini kullanır. Eski kurulumda parola yalnızca Compose ortamından veriliyorsa geçici uyumluluk modu bunu okuyabilir. Kalıcı geçişte parola ve diğer harici ayarları izinleri `0600` olan özel bir yapılandırma kopyasına ekleyin ve `GUARD_OLD_ENV` ile o dosyayı seçin.

Önceki README örneğindeki yolları kullanıyorsanız aynı terminalde `export GUARD_OLD_ENV=./app/.env GUARD_OLD_RCLONE=./rclone.conf` çalıştırın. Özel yollar için bu değişkenlere gerçek kaynakları verin.

```sh
umask 077
mkdir -p config/guard keys migration
docker compose --env-file /dev/null pull
docker compose --env-file /dev/null -f compose.migrate.yml run --rm --no-deps migrate check
```

`check` ayarları değiştirmeden anahtarı, kayıtlı değerleri ve rclone hedef adını denetler. Buluta bağlanmaz. `VERIFY_SSL` belirtilmemişse sertifika denetimi etkinleşir. Aynı adresi kullanan iki izleme servisi varsa heartbeat durur. Sertifikaları ve ayrı izleme adreslerini doğrulayın. Değişken başvurularını, tekrarlanan anahtarları veya çok satırlı değerleri özel bir kopyada düzeltin. Eski anahtar hiç oluşturulmadıysa ve tüm değerler düz metinse hem `check` hem `apply` sonuna `--initialize-key` eklenebilir. Şifreli değerler için özgün anahtar gerekir.

```sh
docker compose --env-file /dev/null -f compose.migrate.yml run --rm --no-deps migrate apply
```

Araç `migration/v1.3.0/` altında özgün ve hazırlanmış dosyaları saklar. Bu dizin gizli bilgiler içerir. İşlem kesilirse aynı kaynaklarla `apply` komutunu tekrarlayın. Araç çakışan dosyaları ezmez. Yarım kalan geçişte yeni servis açılmaz.

Giriş bilgileri eksikse veya web parolası kabul edilmediyse paneli başlatmadan yeni kullanıcı adı ve en az 12 karakterli parola belirleyin.

```sh
docker compose --env-file /dev/null run --rm --no-deps docker-backup-guard python -m app.settings
```

## İlk çalıştırma ve doğrulama

Zamanlama ilk açılışta etkin olabilir. Önce `docker-compose.yml` içinde saat dilimini ve her kaynağın salt okunur bağlamasını kontrol edin. Elle bağlantı kullanıyorsanız eksik dizinin Docker tarafından boş oluşturulmaması için `volumes` listesine şu biçimde ekleyin.

```yaml
- type: bind
  source: /srv/git
  target: /hostfs/srv/git
  read_only: true
  bind:
    create_host_path: false
```

Docker birimlerinin gerçek veri dizinlerini aynı mutlak yola bağlayın. Uzak hedefi ve saklama süresini doğrulayın.

```sh
docker compose --env-file /dev/null up -d
docker compose --env-file /dev/null ps
```

Paneli sunucuda `http://127.0.0.1:8501` üzerinden açın. Eski bir arşivi ayrı kurtarma dizinine çıkarın. Yeni bir yedek alıp örnek bir dosyayı karşılaştırın. Eski arşivlerde canlı geri yükleme için gereken eşleme bulunmaz. Eski tar arşivlerinde dış sembolik bağlantılar veya FIFO dosyaları varsa isteğe bağlı kısmi kurtarmayı seçebilirsiniz. Atlanan yolları `omissions.json` dosyasından kontrol edin.

Yeni yedeklerde eksik kaynak, soket, FIFO veya tar dışına çıkan bağlantı kısmi sonuç üretir. Başarılı kopyalar saklanır ve eski yedekler otomatik silinmez. Yalnızca vazgeçilebilir özel dosyalar için `config.env` içine örneğin `APPROVED_OMISSIONS=["hostfs/srv/git/run.sock"]` eklenebilir. Bu durumda saklama kuralları yeniden işler. Kaydedilen istisnalar canlı dizin değişimine izin vermez. [Kurtarma kılavuzu](RECOVERY.md) ayrıntıları açıklar.

## Eski sürüme dönüş

İşlemlerin bitmesini bekleyin. Özgün kaynaklar ve geçiş kopyası korunmuş olmalıdır.

```sh
docker compose --env-file /dev/null down
docker compose --env-file /dev/null -f compose.migrate.yml run --rm --no-deps migrate rollback
```

`rollback` yeni servisin açılışını engeller. Eski proje dizininde, gerekirse imajları `docker image load -i guard-v130-images.tar` ile geri alın. İki imajın kimliğini ilk adımda kaydettiklerinizle karşılaştırın.

```sh
docker compose -f compose.v130.yml -f compose.v130-pinned.yml up -d --no-build --pull never
docker compose -f compose.v130.yml -f compose.v130-pinned.yml images
```

Dönüş, arşivleri, silinen yedekleri veya bulut tarafındaki değişiklikleri geri almaz. Geri dönüş gereksinimi sona erene kadar eski dosyaları koruyun.

## 2.1.0’a yeniden geçiş

Eski projeyi aynı iki `-f` seçeneğiyle `down` komutunu kullanarak durdurun. Geçişte kullandığınız kaynak yollarıyla `check` ve `apply` işlemlerini tekrarlayın. Yeni paneldeki değişiklikler ve yenilenen rclone bilgileri korunur.

Eski sürüm çalışırken onun dosyaları da değiştiyse iki kopya otomatik birleştirilmez. Önce ikisini ayrı ayrı saklayın. Yeni ayarlarla eski dosyaları karşılaştırıp hangi bilgilerin geçerli olduğunu doğrulayın. İlk kaynaklar için `migration/v1.3.0/original/` içindeki `config.env` ve `rclone.conf` dosyalarını `GUARD_OLD_ENV` ve `GUARD_OLD_RCLONE` olarak seçebilirsiniz. Bunu yalnızca yeni yapılandırmanın güncel olduğundan ve eski anahtarın değişmediğinden eminseniz yapın. Anahtar farklıysa eski ve yeni kopyaları ayrı tutun ve doğru anahtarı doğrulamadan başlatmayın.

## Geçişi deneme verileriyle sınama

Kaynak kodun kökünde Docker, Compose, Git ve yerel `v1.3.0` etiketi gerekir. Eski uygulama imajını ve yeni proxy imajını önceden indirin. Deneme geçici bir Compose projesi oluşturur. Eski Compose dosyasındaki geniş disk bağlamalarını ve portları kaldırır. İmaj kimliklerini sınarken eski servisleri uyku komutuyla çalıştırır.

```sh
docker pull ghcr.io/exoss/docker-backup-guard:1.3.0
docker compose --env-file /dev/null pull socket-proxy
docker build -t dbg:trial-210 .
bash tools/upgrade_trial.sh
docker run --rm --network none -i dbg:trial-210 python - < tools/restic_trial.py
```

Geçiş denemesi yalnızca oluşturduğu konteynerin verisini değiştirir. Zamanlayıcıda görevi vadesi gelmiş duruma getirir. Eski arşivden kısmi kurtarmayı, yeni yedekten canlı dizin değişimini, eski imajlara dönüşü ve yeniden yükseltmeyi sınar. Rclone hedefi yereldir. Gerçek uzak hedefte bağlantıyı ve örnek kurtarmayı ayrıca doğrulayın.
