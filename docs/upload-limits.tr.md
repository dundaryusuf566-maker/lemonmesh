# İstemci yükleme sınırları — 0.2.4

> English: [upload-limits.md](upload-limits.md)

HTTP handler slotu alan istemci, artık veri göndererek soket bekleme süresini
süresiz yenileyemez. İstek satırı/başlık ve POST gövdesi ayrı **mutlak süre
bütçeleriyle** okunur. Her düşük seviyeli okuma yalnızca bütçede kalan süreyi
kullanır. Ara bellek, tek TCP parçasında gelen başlık ve gövde baytlarını korur.

| Seçenek | Varsayılan | Başlangıç ve bitiş |
| --- | --- | --- |
| `--header-timeout` | 10 s | Handler kurulumundan istek satırı ve başlıkların tamamlanmasına kadar |
| `--body-timeout` | 30 s | Başlıklar tamamlandıktan sonra POST gövdesinin tamamlanmasına kadar |

Değerler sonlu, pozitif ve en fazla 3600 saniyedir. İlk baytı göndermeyen
bağlantılar da başlık sınırına tabidir. Başlık bittiğinde gövde için ayrı bütçe
başlar. Gövde bittikten sonra yükleme bütçesi kapatılır; kuyruk ve upstream'in
[ayrı süre sınırları](request-lifecycle.tr.md) uygulanır. Handler başlamadan önceki
işletim sistemi TCP backlog bekleyişi bu bütçenin kapsamında değildir.

```powershell
python -m lemonmesh serve --config config.local.toml --port 8081 --header-timeout 10 --body-timeout 30
```

## Hata ve sayaçlar

- Başlık süresi dolarsa bağlantı kapatılır. Eksik HTTP başlığına 408 yanıtı
  garanti edilmez; istemci bağlantı kapanması görür.
- Başlıkları tamamlanmış POST gövdesi zaman aşımına uğrarsa 408 döner ve
  bağlantı kapanır. İstemci kopmuşsa yanıtın ulaşması garanti değildir.
- Tamamlanmayan gövde düğüm kapasitesi almaz, kuyrukta yer tutmaz ve upstream'e
  gönderilmez. Handler slotu kapanışta geri verilir.
- Birden fazla veya eksik Content-Length 400 ile reddedilir. Chunked istek
  gövdeleri desteklenmez. Önceki 1 MiB gövde üst sınırı korunur.
- `/mesh/status` içindeki `upload_timeouts` ayarları, `uploads.header_timeout`
  ve `uploads.body_timeout` sayaçları yeni davranışı görünür kılar.

## Doğrulama

Altı yeni test; başlığı hiç göndermeyen istemci, başlık/gövdeyi küçük parçalarla
damlatan istemci, tek pakette başlık+gövde, yinelenen Content-Length ve geçersiz
süre ayarlarını kapsar. Slotların tekrar boşaldığı ve yükleme hatalarının
admission kuyruğuna girmediği kontrol edilir. Gerçek Lemonade JSON/SSE akışı
yeni okuyucuyla geçici geçitte ayrıca doğrulandı. Toplam 94 Python testi geçti.
Çalışan geçit 0.2.4'e güncellendi; 10/30 saniyelik ayarlar ve yükleme sayaçları
durum uç noktasından okundu, gerçek JSON/SSE sohbet yeniden doğrulandı.

Bu adım bağlantıların yükleme aşamasında tutulmasını sınırlar. Kaynak IP başına
oran sınırlama, ayrı yönetim kapasitesi ve bütün kabul/sağlık aşamasını kapsayan
tek mutlak süre bütçesi eklenmedi. Kod, belge bağlamı ve eşzamanlı ajan
senaryoları için kapsamlı yük/doğruluk testleri sonraki aşamadır.
