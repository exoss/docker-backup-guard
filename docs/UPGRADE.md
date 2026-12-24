# v1.3.0’dan 2.1’e geçiş

## Önce eski kurulumu koruyun

Yedekleme ve kurtarma işlemlerinin bitmesini bekleyin. Eski Compose projesini durdurun. Eski imajı, Compose dosyasını, ayarları, rclone dosyasını ve `backups/secret.key` dosyasını güvenli bir yerde saklayın. Arşiv parolasını ayrıca koruyun. Bu anahtar ayarlardaki şifreli değerleri açar. Arşivi açmak için parola gerekir.

Aynı yedek dizininde iki sürümü birlikte çalıştırmayın. Özel bağlama yollarını ve saat dilimini kaydedin.

## Geçici uyumluluk

Yeni imaj, eski Compose bağlamaları korunursa `/app/.env` ve `/app/rclone.conf` dosyalarını okur. Bunlar dizinse sırasıyla `config.env` ve `rclone.conf` kullanılır. Anahtar `/backups/secret.key` konumundan okunur. Panelde ayar değişikliği kapalıdır. Geçerli giriş bilgileri ve zamanlama kullanılabilir. Kısa veya varsayılan web parolasını değiştirmek için kalıcı geçiş yapın.

Eski Compose dosyasının geniş disk erişimi ve port ayarları da korunur. Kalıcı kullanım için aşağıdaki adımları izleyin.

## Çevrimdışı geçiş

Yeni kaynak kodunun kökünde çalışın. `./backups` eski yedek dizini olmalı. Yeni hedefleri boş bırakın. Eski `.env` dosyasını Compose değişkeni olarak yüklememek için komutlarda `--env-file /dev/null` kullanılır.

| Eski kaynak | Yeni hedef |
| --- | --- |
| `.env` veya `.env/config.env` | `config/guard/config.env` |
| `config/rclone/rclone.conf` veya altındaki `rclone.conf` | `config/guard/rclone.conf` |
| `backups/secret.key` | `keys/secret.key` |

Önceki README örneğindeki yolları kullanıyorsanız aynı terminalde `export GUARD_OLD_ENV=./app/.env GUARD_OLD_RCLONE=./rclone.conf` çalıştırın. Özel yollar için bu değişkenlere gerçek kaynakları verin.

```sh
umask 077
mkdir -p config/guard keys migration
docker compose --env-file /dev/null build
docker compose --env-file /dev/null -f compose.migrate.yml run --build --rm --no-deps migrate check
```

`check` ayarları değiştirmeden anahtarı, kayıtlı değerleri ve rclone hedef adını denetler. Buluta bağlanmaz. Değişken başvurularını, tekrarlanan anahtarları veya çok satırlı değerleri özel bir kopyada düzeltin. Eski anahtar hiç oluşturulmadıysa ve tüm değerler düz metinse hem `check` hem `apply` sonuna `--initialize-key` eklenebilir. Şifreli değerler için özgün anahtar gerekir.

```sh
docker compose --env-file /dev/null -f compose.migrate.yml run --rm --no-deps migrate apply
```

Araç `migration/v1.3.0/` altında özgün ve hazırlanmış dosyaları saklar. Bu dizin gizli bilgiler içerir. İşlem kesilirse aynı kaynaklarla `apply` komutunu tekrarlayın. Araç çakışan dosyaları ezmez. Yarım kalan geçişte yeni servis açılmaz.

Giriş bilgileri eksikse veya web parolası kabul edilmediyse paneli başlatmadan yeni kullanıcı adı ve en az 12 karakterli parola belirleyin.

```sh
docker compose --env-file /dev/null run --rm --no-deps docker-backup-guard python -m app.settings
```

## İlk çalıştırma ve doğrulama

Zamanlama ilk açılışta etkin olabilir. Önce `docker-compose.yml` içinde saat dilimini ve her kaynağın salt okunur bağlamasını kontrol edin. Örneğin `/srv/git:/hostfs/srv/git:ro` kullanın. Docker birimlerinin gerçek veri dizinlerini aynı mutlak yola bağlayın. Uzak hedefi ve saklama süresini doğrulayın.

```sh
docker compose --env-file /dev/null up -d
docker compose --env-file /dev/null ps
```

Paneli sunucuda `http://127.0.0.1:8501` üzerinden açın. Eski bir arşivi ayrı kurtarma dizinine çıkarın. Yeni bir yedek alıp örnek bir dosyayı karşılaştırın. Eski arşivlerde canlı geri yükleme için gereken eşleme bulunmaz. Dışarıya işaret eden sembolik bağlantılar içeren tar arşivleri reddedilir. [Kurtarma kılavuzu](RECOVERY.md) ayrıntıları açıklar.

## Eski sürüme dönüş

İşlemlerin bitmesini bekleyin. Özgün kaynaklar ve geçiş kopyası korunmuş olmalıdır.

```sh
docker compose --env-file /dev/null down
docker compose --env-file /dev/null -f compose.migrate.yml run --rm --no-deps migrate rollback
```

`rollback` yeni servisin açılışını engeller. Eski proje dizininde sakladığınız Compose dosyasını ve özgün v1.3.0 imajını kullanarak eski kurulumu başlatın. Yeni kodu eski Compose dosyasıyla yeniden derlemeyin. Bu işlem arşivleri, silinen yedekleri, bulut değişikliklerini veya yenilenen erişim bilgilerini geri almaz. Geri dönüş gereksinimi sona erene kadar eski dosyaları koruyun.
