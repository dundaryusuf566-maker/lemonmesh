# Lemonade entegrasyonu ve kazanç sınırı

> English: [lemonade-integration.md](lemonade-integration.md)

## Çalışan ürün yolu

`İstemci → LemonMesh :8081/v1 → Lemonade :13305/v1 → CPU modeli`

Lemonade 2026.50.5 ve Qwen3-0.6B Q4_0 ile gerçek JSON/SSE sohbet çalışır.
LemonMesh model yönlendirme, kapasite sınırı, FIFO kuyruk ve yerel RAM korumasını
uygular. 6 Aralık 2026'da tek komutlu `scripts/start-local-stack.ps1` eklendi;
runtime/model dosyalarını kontrol eder, kurulu Lemonade'i ve geçidi gerekirse
gizli süreçlerde başlatır, hedef model ve düğüm hazır olmadan başarı bildirmez.
Başarısızlıkta yalnızca o çağrıda başlattığı süreçleri durdurur. Yeni model
indirmez; zaten yüklü başka modeli değiştirmez. Bu bilgisayarın yerel CPU
yapılandırması içindir. Başlatma başarılıysa servisler arka planda açık kalır.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts/start-local-stack.ps1
python scripts/check-real-inference.py --gateway-url http://127.0.0.1:8081/v1
```

Gerçek çalışan geçitte JSON ve tamamlanmış SSE yanıtları doğrulandı. API modeli
`Qwen3-0.6B-GGUF`; `demo-model` değildir. Native doğrulama API'si ve bağımsız
taslak deneyleri bu sohbet akışından ayrıdır.

## Güncel Lemonade ölçümü

4 eşleştirilmiş istek, 64 çıktı token sınırı, her yol için ısınma ve dönüşümlü
doğrudan/geçit sırası. Sekiz isteğin tamamı başarılı, dört yanıt çifti eşleşti.

| Medyan | Doğrudan Lemonade | LemonMesh üzerinden |
| --- | --- | --- |
| Toplam süre | 0,830 s | 0,826 s |
| İlk metin | 39,1 ms | 49,2 ms |
| Etkin token/s | 77,14 | 77,59 |

Prompt önbelleği temizlenmedi: ikinci istek daha fazla cached token kullandı.
Bu yüzden fark izole geçit maliyeti veya hızlanma değildir. Ham rapor:
`artifacts/lemonade-stack-benchmark-2026-12-06.json`.

## Neden speculative yol henüz kazanç sağlamıyor?

Taslak Q2_K ve hedef Q4_0 aynı 0,6B parametreli modelin farklı ağırlıklarıdır.
Daha küçük dosya, yeterince ucuz taslak üretimi demek değildir. Son ABBA
raporunun uyarlamalı altı vakasında:

- Taslak hazırlığı ve üretimi: yaklaşık 1,965 s.
- Hedef doğrulama HTTP çağrıları: yaklaşık 1,643 s.
- Oturum açma/kapatma dahil toplam: yaklaşık 3,791 s.
- Aynı altı vakada normal hedef üretimi: yaklaşık 1,386 s.

Taslak aşaması tek başına normal hedef süresini aşıyor. KV ve blok ayarındaki
iyileşme bu model çifti için genel hızlanma kanıtı değildir. Bu sayılar native
deneyden gelir; yukarıdaki sohbet benchmark'ıyla doğrudan kıyaslanmaz.
Kaynak: `artifacts/block-policy-abba-ready-2026-12-06.json`.

## Sonraki öncelik

Lemonade'i kullanmak için başka bir araştırma aşaması beklenmiyor; ürün yolu
hazır. Öncelik artık bu yol üzerinde ölçülmüş fayda sağlamaktır:

1. Ek sinir ağı çalıştırmayan n-gram yolu gerçek Lemonade sohbet akışında
   [24 yanıtlık deneyle](lemonade-ngram.tr.md) ölçüldü. Tekrarlı istemde küçük kazanç,
   normal açıklamada kayıp var; genel açılış desteklenmiyor. Daha temsilî iş yükü gerekir.
2. Bir yöntemi yalnızca kendi doğruluk ve tekrarlı maliyet kontrollerini geçtiği
   iş yüklerinde kullanmak; diğerlerinde normal Lemonade yolunu korumak.
3. Native dış taslak doğrulayıcısını Lemonade motoruna entegre etmek ayrı motor
   adaptörü işidir. Mevcut standart sohbet API'sine token listesi eklemek yeterli
   değildir; bunu tamamlanmış Lemonade speculative desteği olarak sunmuyoruz.

NPU, katman bölme, LAN KV aktarımı ve çok cihazlı hızlanma halen uygulanmış
özellikler değildir. Tek bilgisayarda kazanım hedefleniyor; sonuç garanti edilmiyor.
