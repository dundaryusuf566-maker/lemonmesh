# Lemonade sohbet API'sinde n-gram deneyi

> English: [lemonade-ngram.md](lemonade-ngram.md)

6 Aralık 2026: Qwen3-0.6B Q4_0, Lemonade 2026.50.5 ve mevcut CPU motoru.
İstekler gerçek `LemonMesh :8081/v1/chat/completions → Lemonade → llama.cpp`
yolundan gönderildi. Ayrı native doğrulayıcı veya ikinci model kullanılmadı.

## Yöntem

`scripts/probe-lemonade-ngram.py` mevcut model ayarlarını kaydeder; model boşta
ve kuyruk boşsa normal/n-gram/n-gram/normal sırasını iki kez çalıştırır. Mod
değişiminde Lemonade `/load` için `llamacpp_args` kullanılır; gerçek engine
başlatma komutunda `--spec-type` değerinin uygulandığı kontrol edilir.
Motorun Prometheus sayaçlarından gerçek öneri/kabul sayıları okunur; eksik sayaç
sıfır kabul edilmez. Normal koşuda speculative sayaçların artması hatadır.

Her yeniden yüklemeden sonra sekiz tokenlık ısınma ölçüm dışındadır. Altı CPU
thread, 1024 bağlam, tek slot, temperature=0, seed=123, `cache_prompt=false`,
thinking kapalı ve en fazla 96 çıktı token'ı kullanıldı. N-gram eşleşme boyu 3,
aday blok uzunluğu 8. Üç istemin sırası koşular arasında döndürüldü.
Model yükleme süresi ölçülen süreye dahil değildir. İşletim sistemi önbelleği ve
arka plan yükü izole edilmedi; doğrulama testleri de bu çalışma sırasında yürüdü.

```powershell
python scripts/probe-lemonade-ngram.py --output artifacts/my-lemonade-ngram.json
```

Kurulu servislerin ve tek CPU hedef modelinin hazır olmasını gerektirir. Model
indirmez. Deney sırasında başka sohbet isteği göndermeyin. `finally` bloğu
orijinal recipe seçeneklerini geri yükler; önceki KV/prompt önbelleği geri
getirilmez. Restore hatası raporda ayrı tutulur ve komut hata verir.

## Sonuçlar

Her mod/istem için dört örnek; toplam 24 yanıt, 2184 çıktı token'ı.

| İş yükü | Normal medyan | N-gram medyan | N-gram'da kabul / öneri (istek başına) | Gözlenen süre değişimi |
| --- | --- | --- | --- | --- |
| Tekrarlı dizi | 1,464 s | 1,407 s | 8 / 8 | %3,9 azalma |
| Normal açıklama | 1,092 s | 1,228 s | 3 / 48 | %12,5 artış |
| Python kodu | 1,310 s | 1,304 s | 12 / 45 | %0,45 azalma |

Bütün koşularda aynı iş yükünün yanıt mesajı (reasoning dahil), bitiş nedeni ve
çıktı token sayısı birebir eşleşti. Chat API token kimliklerini vermediğinden
token-ID eşitliği iddiası yoktur. Tekrarlı örnekte 96 çıktı token'ından yalnızca
sekizi taslak olarak kabul edildi; %100 kabul oranı tüm çıktının hızlandığı
anlamına gelmez. Normal açıklama 81, diğer iki iş yükü 96 token üretti.

Bu küçük istem kümesinde genel kazanç yoktur. Kod farkı çok küçüktür; tekrarlı
istem kazancı daha geniş ölçüm olmadan ürün garantisi sayılamaz. Başlangıçtaki
normal Lemonade ayarları geri yüklendi; model hazır olduğu ve gerçek geçitte
JSON/SSE sohbetin çalıştığı ayrıca doğrulandı. N-gram varsayılan olarak açılmadı.

Ham rapor `artifacts/lemonade-ngram-chat-2026-12-06.json`: `completed=true`,
`restored=true`. Başlatma komutları, önceki ayarlar, yanıtlar, hash'ler, sayaçlar
ve süreler rapordadır. JSON raporu depoda yayımlanır; günlükler yereldir.

## Karar

Lemonade içinde ek model olmadan gerçek speculative çalışma doğrulandı. Ancak
tek bir olumlu isteme dayanarak otomatik görev sınıflandırması yapılmayacak.
Güvenilir hız kazancı için temsilî kullanıcı iş yükü ve daha geniş tekrarlar
gerekiyor. Normal çıkarım ürünün varsayılan yolu olarak kalır.
