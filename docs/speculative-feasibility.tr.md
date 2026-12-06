# Speculative decoding fizibilitesi — 5 Aralık 2026

> English: [speculative-feasibility.md](speculative-feasibility.md)

## Karar

Yerel motor seviyesinde speculative decoding çalışıyor. Ağ üzerinden küçük bir
taslak model ile büyük bir hedef modeli birleştiren LemonMesh özelliği henüz yok.
İncelenen standart HTTP API'leri bu işi yalnızca sohbet isteklerini yönlendirerek
kurmak için yeterli görünmüyor. Motor adaptörü ve sınırlı loopback protokolü
tamamlandı; [bağımsız Q2_K taslak deneyi](independent-draft.tr.md) ayrı belgelenir.

## İncelenen sürüm ve kanıt

- Lemonade: 2026.50.5.
- Kurulu llama.cpp: 1.1.0-dev, build 12973, commit `59b716523`.
- CPU: Ryzen 5 5600H; deneyde 6 iş parçacığı, 1024 bağlam, tek slot.
- Model: mevcut Qwen3-0.6B Q4_0; yeni ağırlık indirilmedi.

Kurulu çalıştırılabilir dosyanın `--help` çıktısı `draft-simple` ve `ngram-simple`
dahil çeşitli speculative türlerini listeliyor. Model taslağı `--spec-draft-model`
ile yerel model dosyası olarak veriliyor. İncelenen sürümün draft uygulaması süreç
içindeki model bağlamına erişiyor ve tokenizer uyumluluğunu denetliyor.
[Sürüme sabitlenmiş speculative uygulaması](https://github.com/ggml-org/llama.cpp/blob/59b716523/common/speculative.cpp)

İstek şemasında `speculative.type` dahil istek bazlı speculative ayarlar `#if 0`
içinde devre dışı. Bu nedenle istek gövdesine alan eklemenin özelliği etkinleştirdiğini
varsayamayız. Deney motor başlatma bayraklarını kullanır.
[İstek şeması](https://github.com/ggml-org/llama.cpp/blob/59b716523/tools/server/server-schema.cpp)

Lemonade'in belgelenmiş llama.cpp uçları tokenize ve slot önbelleği işlemlerini
içeriyor. İncelenen motor HTTP rota tablosunda dışarıdan önerilen token bloğunu
doğrulama/commit/rollback için özel bir uç bulunmadı. Bu, tüm çatalların veya gelecekteki
sürümlerin böyle bir arayüz sunamayacağı anlamına gelmez.
[Lemonade API](https://lemonade-server.ai/docs/api/llamacpp/),
[Motor rotaları](https://github.com/ggml-org/llama.cpp/blob/59b716523/tools/server/server.cpp)

## Yapılan gerçek deney

`scripts/speculative-probe.py`, kurulu motoru geçici localhost süreçlerinde
`none → ngram-simple → ngram-simple → none` sırasıyla çalıştırır. Her süreçte
8 tokenlık ısınma isteği dışarıda bırakılır. İki iş yükü, 96 token üst sınırı,
temperature=0, seed=123 ve `cache_prompt=false` kullanılır. N-gram eşleşme uzunluğu
3, taslak uzunluğu 8'dir. Normal Lemonade ve LemonMesh yapılandırmaları değiştirilmez.

N-gram yöntemi token geçmişinden aday üretir; ikinci bir sinir ağı veya ağ üzerinden
taslak üretimi değildir. `--spec-synth-*` kullanılmadı. Prometheus sayaçlarının istek
öncesi/sonrası farkları gerçek taslak ve kabul sayısını verir. Eksik sayaç sıfır
varsayılmaz. Her süreç deney sonunda kapatılır.

| İş yükü | Normal süre medyanı | N-gram süre medyanı | Taslak/kabul (her örnek) |
|---|---:|---:|---:|
| Tekrarlı girdi | 1,678 s | 1,395 s | 9 / 2 (%22,2) |
| Normal açıklama | 1,234 s | 1,291 s | 21 / 5 (%23,8) |

Her iş yükünde dört çalıştırmanın üretilen token dizileri aynıydı. Bu yalnızca
denenen greedy örneklerde eşleşme kanıtıdır. Her mod/iş yükünde iki örnek vardır;
işletim sistemi dosya önbelleği, ısıl durum ve arka plan yükü temizlenmedi. Tekrarlı
istem, çıktının mutlaka tekrarlı olacağını garanti etmez; düşük kabul oranı da bunu
gösteriyor. Bu sonuçlardan genel hızlanma veya LAN performansı iddiası çıkarmıyoruz.

Ham rapor: `artifacts/speculative-probe-2026-12-05.json`.
Sürüm, model SHA256, başlatma komutları, token hash'leri, sayaçlar, süreler ve model
çıktıları raporda tutulur. Çalıştırma günlükleri aynı dizinde `.run-N.log` dosyalarıdır.

## Adaptör sınırı ve ilerleme

Yerel greedy blok doğrulama/KV geri alma çekirdeği artık uygulanmış ve 30 gerçek
motor senaryosunda doğrulanmıştır. [Native adaptör](../native/README.tr.md) kapsamı ve
yeniden çalıştırma adımlarını açıklar. Sınırlı [loopback oturum protokolü](verifier-protocol.tr.md)
de gerçek worker üzerinde doğrulandı; çok cihazlı ağ dağıtımı henüz yapılmadı.

İlk kapsam greedy decoding olacak; olasılıklı örnekleme ayrı aşamadır.

1. Hedef motor oturumu açılır: model/tokenizer parmak izi, bağlam sınırı ve üretim
   ayarları sabitlenir. Taslak ve hedef aynı token kimliklerini kullanmalıdır.
2. Taslak tarafı en fazla k aday token gönderir. İstek oturum sürümü, işlenen token
   konumu, prefix özeti ve tekrarları ayırt eden işlem kimliği taşır.
3. Hedef motor adayların konumlarını toplu değerlendirir; greedy hedefle eşleşen
   en uzun prefix'i belirler. İlk uyumsuzlukta düzeltme tokenını, tümü eşleşirse
   uygun sonraki tokenı üretir; EOS ve çıktı sınırı ayrıca korunur.
4. Reddedilen suffix'in KV durumu geri alınır. Kabul edilen prefix ve sonraki token
   oturum sürümüyle atomik olarak işlenir. Taslak tarafının bağlamı aynı noktaya çekilir.
5. Timeout/yeniden gönderme, önceki adımı ikinci kez işlemez. Bağlam kayması sessizce
   kabul edilmez; yeniden senkronizasyon gerekir.

Doğrulama, normal token-token üretimle eşdeğerlik testinden geçmeden ağ protokolüne
taşınmayacak. Yalnızca hedef modele normal sohbet isteği gönderip çıktıları sonradan
karşılaştırmak, bu adaptörün yerini tutmaz ve hızlandırılmış doğrulama sayılmaz.

Olasılıklı decoding için ayrıca taslak/hedef dağılımları, doğru kabul testi ve
ret durumundaki düzeltme örneklemesi gerekir. Greedy eşleştirmeyi bu modun doğruluğu
olarak sunmayacağız.

Basit sıralı maliyet modeli: `taslak üretimi + ağ turu/serileştirme + toplu doğrulama
ve geri alma`, aynı miktardaki normal hedef üretiminden kısa olmalı. Kabul oranı,
blok uzunluğu ve ağ gecikmesi birlikte ölçülmeden hız kazancı varsayılmayacak.

Mevcut çalışan sürümde n-gram otomatik açılmadı. Aynı süreçte küçük aday bloklarını
doğrulama ve KV geri alma ile loopback oturum protokolü tamamlandı. Tokenizer
uyumlu Q2_K taslak kaynağı üç gerçek istemde doğrulandı. [Taslak KV güncellemesi](draft-kv-sync.tr.md)
6 Aralık'ta tamamlandı; tek model resident modu hız deneyi değildir.
