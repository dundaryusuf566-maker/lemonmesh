# Bağlantı sınırı ve kuyruk sağlığı — 0.2.3

> English: [resource-limits.md](resource-limits.md)

## HTTP bağlantı sınırı

`--max-connections` her dinleyicide aynı anda en fazla kaç HTTP handler'ının
çalışabileceğini belirler. Varsayılan 64, geçerli aralık 1..1024'tür. Henüz
HTTP başlığı göndermeyen bağlantılar, kuyrukta bekleyenler, çıkarım akışları ve
durum istekleri bu sayıya dahildir. Düğümün `max_inflight` değeri ve FIFO
`queue_capacity` ayrı sınırlardır.

Sınır doluysa yeni handler/thread oluşturulmaz. Accept döngüsünde bloklamayan
bir 503 ve `Retry-After: 1` yanıtı gönderilmeye çalışılır, sonra soket kapatılır.
Yavaş okuyucu veya TCP reset nedeniyle tam HTTP yanıtı alınması garanti değildir;
istemci bağlantı hatası da görebilir. Bu durumdaki POST otomatik tekrarlanmaz.
Bağlantı bittikten veya thread başlatılamadıktan sonra slot geri verilir.

```powershell
python -m lemonmesh serve --config config.local.toml --port 8081 --max-connections 64 --queue-capacity 8
```

`/mesh/status` içindeki `connections`, `active`, `limit`, `rejected` değerlerini
döndürür. Durum isteği de aktif handler sayılır. Yönetim uçları için ayrılmış
slot yoktur; tam doygunlukta onlar da reddedilebilir. İşletim sisteminin TCP
backlog'u, watchdog thread'leri ve Python dışı süreçler bu sayacın kapsamında
değildir. İnference watchdog sayısı aktif inference sayısıyla sınırlıdır.

## Kuyrukta model durumu

Kuyrukta beklerken iki saniyelik sağlık önbelleği eskirse havuz başına en fazla
bir arka plan yenilemesi başlatılır. Güncelleme sürerken eski hazır bilgisiyle
bekleyen istek gönderilmez; bekleme sebebi `health` olur. Probe kapasite kilidini
tutmaz. Mevcut iş slot bırakabilir; bekleyen istek kendi queue timeout'unda 504
alabilir veya istemci ayrılırsa iptal olabilir.

Güncellemeden sonra istenen modeli hazır tutan düğüm kalmamışsa 503 döner. FIFO
sırası korunur. `waiting_reasons.health` ve `timed_out_health` sayaçları eklendi.
Hazırlık yine anlık bir görüntüdür; probe sonrasında model çökebilir. Çıkarım
hatalarında POST tekrar oynatılmaz.

İlk admission ve `/mesh/status` sağlık kontrolü hâlâ senkrondur; bu çalışma
onlara bütün düğümleri kapsayan mutlak bir süre sınırı eklemez. Sağlık soketinin
timeout'u ve DNS çözümlemesinin önceki sınırlamaları devam eder. Kuyruktaki bir
yenileme uzun sürse de yeni yenileme thread'leri birikmez.

## Doğrulama

Altı yeni test:

- İki slot doluyken 12 ek TCP bağlantısının handler sayısını artırmadan reddi.
- Bağlantılar kapandıktan sonra yeni isteğin kabul edilmesi.
- Geçersiz sınırların reddi ve thread başlatma hatasında slotun geri verilmesi.
- Beklerken model kaldırıldığında yeni dispatch yapılmaması.
- Yavaş probe sırasında slot bırakılabilmesi, kuyruk süresinin dolması ve tek
  probe worker'ı kullanılması.
- Yavaş probe sırasında istemci iptalinin kuyruktan çıkabilmesi.

Toplam 88 Python testi geçti. Yeni kod gerçek Lemonade JSON/SSE ile geçici
geçitte ayrıca doğrulandı; boşta olan kalıcı geçit 0.2.3'e güncellendi. Çalışan
geçitte bağlantı limiti/sayaçları ve JSON/SSE yanıtları yeniden doğrulandı.
Bu bir kaynak yaşam döngüsü kontrolüdür; geniş ölçekli yük testi veya 9/10
üretim kalitesi kanıtı değildir. Yavaş başlık/gövde yüklemesine mutlak süre bütçesi
[0.2.4'te eklendi](upload-limits.tr.md). Kod/uzun bağlam/çoklu ajan iş yüklerinde
daha kapsamlı doğrulama sonraki işlerdir.
