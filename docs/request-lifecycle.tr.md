# İstek yaşam döngüsü — 0.2.2

> English: [request-lifecycle.md](request-lifecycle.md)

Çıkarım istekleri artık kendilerine ait HTTP/TLS bağlantısını kullanır. İstek
başına bir watchdog, 50 ms aralıklarla istemci bağlantısını ve süre bütçelerini
kontrol eder. Süre dolunca veya istemci ayrılınca upstream soketini shutdown/close
ile keser. Böylece HTTP başlığı veya akış verisi bekleyen okuma uyanır ve
kapasite handler'ın `finally` bloğunda serbest bırakılır. POST tekrarlanmaz;
yönlendirme takip edilmez, ortam proxy'si kullanılmaz. TLS doğrulaması açıktır.

## Ayrı süre sınırları

| CLI seçeneği | Varsayılan | Kapsam |
| --- | --- | --- |
| `--connect-timeout` | 10 s | Upstream bağlantısı ve varsa TLS el sıkışması |
| `--first-token-timeout` | 60 s | Bağlantı kurulduktan sonra ilk gerçek model çıktısı |
| `--idle-timeout` | 30 s | İlk çıktıdan sonra upstream gövdesinin sessiz kalması |
| `--total-timeout` | 300 s | Düğüm kapasitesi alındıktan sonraki tüm upstream işlemi |

Değerler sonlu, pozitif ve en fazla 3600 saniye olmalıdır. Toplam sınır diğer
sınırları da kesebilir. İstemcinin gövde yüklemesi ve admission/health kuyruğu
bu toplam süreye dahil değildir; mevcut bağlantı/queue sınırları ayrıdır.

SSE role bildirimi veya heartbeat ilk çıktı sayılmaz. İçerik, reasoning ya da
araç çağrısı delta'sı ilk çıktı sayılır. İlk çıktıdan sonra herhangi bir gövde
verisi idle sayacını yeniler; kesintisiz heartbeat bile toplam sınırı aşamaz.
Normal JSON yanıtında ilk gövde parçası kullanılır: JSON içindeki ilk token'ın
üretim anı ağdan ayrı olarak ölçülemez.

```powershell
python -m lemonmesh serve --config config.local.toml --port 8081 --connect-timeout 10 --first-token-timeout 60 --idle-timeout 30 --total-timeout 300
```

## İstemci ve sayaç davranışı

- Henüz yanıt başlamamışsa upstream süre aşımı 504 döner.
- Yanıt başladıysa ikinci durum kodu veya yapay `[DONE]` eklenmez; bağlantı
  kapatılır. İstemci tamamlanmamış akışı hata olarak ele almalıdır.
- İstemci ayrılmışsa ona yeni hata yanıtı gönderilmez.
- `/mesh/status`, `upstream_timeouts` ve `lifecycle` sayaçlarını içerir:
  connect/first_token/idle/total timeout ile client_disconnected.
- Bir istek aynı anda iki sebeple kesilse bile ilk sebep saklanır. Kapasite,
  upstream işlemi gerçekten çıktıktan sonra bırakılır.

## Doğrulanan durumlar ve sınırlar

Yerel gerçek TCP fixture'larıyla başlık göndermeyen sunucu, çıktı vermeden
heartbeat gönderen sunucu, içerikten sonra sessizleşme, kesintisiz çıktı sırasında
toplam sınır, başlıktan önce ve akış ortasında istemci kopması sınandı.
Upstream'in bağlantının kapandığını görmesi ve kapasitenin serbest kalması
kontrol edildi. Sessiz TLS el sıkışması da connect sınırında kesildi.
10 yaşam döngüsü testi dahil toplam 82 Python testi geçti. Çalışan geçit 0.2.2'ye
güncellendi; varsayılanlarla gerçek Lemonade JSON/SSE akışı ayrıca doğrulandı.
`/mesh/status` dört süre ayarını ve kesilme sayaçlarını döndürdü. Bunlar işletim
sisteminden bağımsız gecikme garantisi değildir.

Python'un işletim sistemi DNS çözümlemesi soket kapatılarak kesilemez. DNS
takılırsa süre sebebi kaydedilir ama kapasite çözümleme döndükten sonra bırakılır.
Mevcut `127.0.0.1` adresi bu sınırlamayı önler. HTTP handler üst sınırı ve kuyrukta
yeniden sağlık değerlendirmesi [0.2.3'te eklendi](resource-limits.tr.md). Mutlak istemci
yükleme bütçeleri [0.2.4'te eklendi](upload-limits.tr.md). Şimdilik 9/10 üretim kalitesi iddiası yoktur.
