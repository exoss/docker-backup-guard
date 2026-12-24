# Docker Backup Guard kurtarma tasarımı

**Durum** · v1.5.0 ile çevrimdışı kurtarma, v2.0.0 ile canlı yardımcı ve v2.1.0 ile Restic desteği eklendi. Bu belge hedef tasarımdır. Uygulanan komutlar ve sınırlar için [README](../README.md#recovery) esas alınır.

## Bir sunucu kaybolduğunda

Örnek olayda Git sunucusu ve veritabanı aynı Pi'de çalışıyor. Disk bozulduğu için Docker, yerel indeks, ayarlar ve `secret.key` kayıp. Operatör yeni sunucuda aşağıdaki sırayı izler.

1. Temiz bir kurulum başlatır. Zamanlayıcı ve saklama temizliği kapalı kalır. Yeni ve boş bir kurtarma diski bağlar.
2. Sunucu dışında tuttuğu rclone erişimini yeniden tanımlar. Arşiv parolasını girer. Eski `secret.key` yalnızca şifrelenmiş uygulama ayarlarını okumak için gereklidir.
3. Bulut klasörünü salt okunur tarar. Yerel indeks olmadan da kayıtlar bulunur. Git deposu ile veritabanının aynı tam yedekte bulunduğunu kontrol eder.
4. İki veri kümesini boş dizine çıkarır. Dosyaları, sahipliği ve tutarlılığı sınar. Ayrı bir test ağı üzerinde doğru sürümdeki veritabanını ve Git servisini çalıştırıp örnek bir depoyu klonlar.
5. İşlev testi geçince canlı geçişi ayrıca onaylar. Önceki sürüm saklanır. Yeni sunucuda ilk doğrulanmış tam yedeğe kadar otomatik silme kapalı kalır.

**Kurtarma kiti** · Yedek parolaları ve geçmiş sürümleri, rclone erişimini yeniden kurma yöntemi, varsa Restic parolası, Compose tanımları, imaj sürümleri, bağımsız saklanan gizli ayarlar ve ağ gereksinimleri. Mevcut veri yedeklerinden eksik Compose dosyaları, kullanıcı hesapları veya sırlar otomatik üretilemez.

## Tek ekran, üç adım

| Adım | Gösterilen bilgiler | İlerleme şartı |
| --- | --- | --- |
| 1. Yedek seç | Yerel veya bulut, sunucu, tarih, boyut, kapsam, son doğrulama, eksikler | Sabit bir arşiv kimliği veya tam snapshot kimliği |
| 2. İçerik ve hedef | Stack, servis, mount veya dosya seçimi, paylaşılan veriler, hedef yol, gerekli alan ve değişiklik listesi | Boş hedef, okunabilir kaynak, açık eşleştirme ve yeterli alan |
| 3. Kurtar ve doğrula | İndirilen bayt, açılan dosya, uyuşmazlıklar, kalan iş, rapor | Yeni dizindeki içerik doğrulanır. Canlı uygulama ayrı onay gerektirir |

Ekran dili İngilizce, Türkçe ve Almanca olur. Özet, **arşiv kontrolü**, **dosya doğrulaması** ve **servis testi** sonuçlarını ayrı gösterir. Yapılmamış teste başarılı yazılmaz. Bitmiş bir işlem için kaynak kimliği, süre, kurtarılan veri boyutu, hatalar ve varsa geri alma konumu kaydedilir. Parola, token ve dosya içerikleri rapora girmez.

## Desteklenecek kaynaklar

| Kaynak | Nasıl tanınır ve işlenir | Sınır |
| --- | --- | --- |
| Eski 7z | İçinde doğrudan `hostfs/` ağacı | `data/data` ve `logs/logs` gibi yinelenen dizinleri işaretle. Kullanıcı kararı olmadan düzeltme yapma. |
| v1.3.0 | Şifreli 7z içinde `hostfs.tar` | Önce 7z bütünlüğü, ardından tar listesi. Harita yoksa yalnızca yol bazlı önizleme. |
| Haritalı 7z | Tar kökünde `restore_map.json` ile `hostfs/` | Harita servis ve mount seçimini destekler. |
| Portainer | Ayrı dışa aktarım paketi | İlk aşamada doğrula ve dışa aktar. Sürüm uyumu kontrol edilmeden canlı içe aktarma yapma. |
| Restic | Depo ve tam snapshot kimliği | Onay sonrası [Restic tasarımındaki](../RESTIC_DESIGN.md) kaynak aynı önizlemeyi kullanır. |

`Backup_*.7z` adı tek başına tam yedek kanıtı değildir. Yerel indeks eksikse uzaktaki içerik yeniden incelenir. İndeks varsa kayıtlı boyut ve özet karşılaştırılır. Eski yedekte kaynak manifesti yoksa rapor, doğrulanabilen arşiv bütünlüğü ile sınırlı kalır. Eksik ve bilinmeyen kayıtlar otomatik önerilmez. Dosya kurtarmak için açık uyarıyla seçilebilirler.

## Veri haritası

Yeni yedeklerde harita, kopyalama tamamlandıktan sonra sıkıştırmadan önce üretilir. Aynı dizin bir kez kopyalansa da her kullanıcısı kaydedilir. Örnek bir kaydın biçimi aşağıdadır.

```json
{
  "schema": 1,
  "source": "pi-home",
  "run_id": "example-20261224",
  "created_utc": "2026-12-24T02:00:00Z",
  "scope": "full",
  "capture": "complete",
  "issues": [],
  "mounts": [{
    "archive_path": "hostfs/opt/git/data",
    "type": "bind",
    "source": "/opt/git/data",
    "consumers": [{"project": "git", "service": "server", "destination": "/data"}]
  }]
}
```

Named volume için mantıksal volume adı ve sürücüsü eklenir. Hedef sunucudaki Docker dizini yeniden çözülür. Kaynak yolları bilgi amaçlıdır. Yazılacak hedefi operatör belirler. Dosya bazlı doğrulama için ayrı bir akış dosyasında göreli yol, tür, boyut, UID/GID, mod, mtime, bağlantı hedefi ve normal dosya için SHA-256 tutulur. Büyük dizinlerde tüm liste RAM'e alınmaz. Kopyalama sonucu ile sonradan oluşan bulut doğrulama sonucu ayrı kaydedilir.

## Yürütme ve kesinti

- `RecoveryCatalog` yerel ve rclone listelerini birleştirir. `ArchiveReader` ve ileride `ResticReader` aynı listeleme, çıkarma ve doğrulama işlemlerini sağlar. Restic için [yerleşik geri yükleme](https://restic.readthedocs.io/en/stable/050_restore.html) kullanılır.
- `RestorePlan` kaynak kimliği, filtreler, hedefler, uyarılar ve alan tahminini sabitler. Kaynak, hedef veya içerik değişirse önizleme yenilenir. Disk hesabında şifreli arşiv, tar, açılmış boyut, gerektiğinde geri alma kopyası ve boş alan payı ayrı hesaplanır. Boyut bilinmiyorsa otomatik canlı işlem engellenir.
- İş Streamlit oturumundan bağımsız yürür. Yedek ve kurtarma aynı dosya kilidini kullanır. Kalıcı kurtarma günlüğü yedekleme günlüğünden ayrıdır. Çalışma alanı `/recovery/<job-id>/` altında bulunur. Yedek temizliği bu alana erişmez.
- Okuma aşamasında `/hostfs` ve Docker volume kaynakları salt okunur kalır. Boş, özel çalışma alanına çıkarma yapılır. Mutlak yollar, üst dizine geçiş, hedef dışına yazan bağlantılar, aygıt dosyaları ve yinelenen hedefler reddedilir. İç bağlantılar korunur. Başarısız veya iptal edilmiş işin çıktısı doğrulanmış olarak sunulmaz.
- İş durumları sırayla `planned → staging → verifying → ready` olur. Her adımda `failed` veya `cancelled` mümkündür. Tekrar açılan arayüz günlükten devam eden işi gösterir. Yeniden başlatmada yarım kalmış canlı işlem varsa önce geri alma ele alınır.

## Canlı geri yükleme için ikinci teslimat

1. Yalnızca seçili hedeflerin yazılabilir bağlandığı ayrı bir yardımcı işlem kullan. Ana uygulamaya kalıcı host yazma yetkisi verme. Dosya değişikliklerini ve etkilenen tüm servisleri listele.
2. Paylaşılan mount'ları kullanan diğer projeleri de kontrol et. Veritabanının tek dosyasını canlı olarak değiştirmeyi engelle. İlgili servisler, bağımlılıklar ve tutarlı veri grubu birlikte seçilmeli.
3. Kaynak ve hedefi yeniden doğrula. Kullanıcı hedef adını onayladıktan sonra çalışan servisleri günlüğe kaydet ve durdur. Mevcut veriyi aynı dosya sisteminde geri alınabilir biçimde koru.
4. Her hedef için işlem öncesi ve sonrası kalıcı kayıt yaz. Farklı diskler ve volume'ler arasında tek atomik işlem garantisi yoktur. Bir adım hata verirse tamamlanan işlemleri ters sırayla geri al.
5. Yalnızca önceden çalışan servisleri bağımlılık sırasıyla başlat. Sağlık ve uygulama kontrolü başarısız olursa önceki verilere dön. Geri alma başarısızsa etkilenen servisleri kapalı tut, iki kopyayı da koru ve acil bildirim gönder.

## Kabul ölçütleri

- Boş bir kurulumda sadece uzak hedef ve parola ile v1.3.0 arşivinden dosya kurtarılabilir. Eski 7z ve Portainer örnekleri doğru ayrılır.
- Yanlış parola, kesik indirme, bozuk tar, eksik alan, mevcut hedef, sorunlu bağlantı ve hatalı harita canlı dosyalarda değişiklik yapmaz.
- Önizlemede container durmaz. Kurtarma ile yedekleme aynı anda çalışmaz. Arayüzün kapanması işi kaybettirmez.
- Aynı örnek ağaçta içerik, izin, UID/GID, mtime, symlink ve hardlink ilişkileri doğrulanır. Önceden durmuş servisler kapalı kalır.
- Canlı aşamadan önce iki volume kullanan örnek bir stack üzerinde her geçişte kesinti ve geri alma testi geçer. Veri tabanı sorgusu ve Git klonu başarıyla tamamlanır.
- Pi üzerinde indirme, doğrulama, açma ve servis kesinti süreleri ile tepe RAM ayrı raporlanır. Haftalık küçük kurtarma testi ve düzenli tam tatbikat ayrı sonuçlar üretir.
