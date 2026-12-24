# Restic ile artımlı yedekleme önerisi

**Karar bekliyor.** İlk hedef mevcut 7z yedeklerini geri açabilmek. Restic sonradan aynı kurtarma ekranına bağlanacak. Bu belgede önerilen ayarlar henüz uygulamada yok.

## Kararlar

- `BACKUP_MODE=full` varsayılan kalır. `restic` seçimi yeni dosya sistemi yedeklerini etkiler. Portainer dışa aktarımları ve bekleyen 7z yüklemeleri kendi akışlarında devam eder.
- Ayrı bir depo kullanılır. Örnek hedef `rclone:remote:backups/restic/<sunucu-kimliği>`. Depo ilk kurulumda açık onayla oluşturulur. Erişim hatasında otomatik yeni depo açılmaz.
- Depo parolası arşiv parolasından ayrıdır. Kullanıcı dışarıda sakladığı kurtarma kopyasını doğrular. Çalışan sürece salt okunur parola dosyası verilir. Komut satırına, günlüğe veya arşiv haritasına parola yazılmaz.
- Mevcut kilit, disk kontrolü, çakışan mount grupları ve servisleri yeniden başlatma mantığı korunur. Servisler açıldıktan sonra sabit göreli yollarla `hostfs/` ağacı ve `restore_map.json` doğrudan Restic'e gider. Tar veya 7z ara katmanı oluşturulmaz. Yerel kopyalama maliyeti devam eder.
- Her çalışmaya kimlik verilir. Tam ve tek servis kapsamları, kaynak sunucu ve snapshot kimliği kayıt altında tutulur. Snapshot oluşması tek başına yeterli değildir. Çıkış kodu sıfır, eksiksiz kopya, doğru harita ve depodan örnek dosya doğrulaması gerekir. Aksi halde işlem başarısız veya eksik kaydedilir. 7z kuyruğundan bağımsız olarak yeni deneme yeni bir tutarlı kopya alır.
- Silme yalnızca doğrulanmış snapshot sonrası ve aynı kapsamda yapılır. Önce adaylar önizlenir, `MIN_KEEP_BACKUPS` korunur. Başarısız, bilinmeyen ve eksik kopyalar sağlam sayılmaz. `RETENTION_DAYS=0` temizliği kapatır. `forget --prune` bakım penceresinde, yedek ve kurtarmayla ortak kilit altında çalışır.

## Kabul testi

Aynı ağacın iki yedeği arasında bir dosyayı değiştir. İki sürümü ayrı dizinlere geri yükle ve karşılaştır. Transfer miktarını ve süreyi kaydet. Haftalık `restic check` ve örnek kurtarmanın sonucu ayrı bildirilir. Başarısız kontrolde temizlik askıya alınır. Pi'de Restic, rclone ve uygulamanın toplam bellek tepe değeri 1 GiB altında ölçülmeden varsayılan değişmez.

[Restic depo kurulumu](https://restic.readthedocs.io/en/stable/030_preparing_a_new_repo.html) · [Geri yükleme](https://restic.readthedocs.io/en/stable/050_restore.html) · [Saklama](https://restic.readthedocs.io/en/stable/060_forget.html)
