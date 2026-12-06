# Deneysel loopback doğrulama protokolü

> English: [verifier-protocol.md](verifier-protocol.md)

`lemonmesh-greedy-v1`, gerçek C++ doğrulayıcısını ayrı bir süreçte çalıştıran,
yalnızca `127.0.0.1` üzerinde dinleyen HTTP arayüzüdür. İstemci hedef tokenizer'ın
token kimlikleriyle aday blok sağlar. Ayrı Q2_K taslak deneyi
[bağımsız taslak belgesinde](independent-draft.tr.md) açıklanır.
8081 sohbet geçidinden ayrıdır; OpenAI sohbet API'si değildir.

## Çalıştırma

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\build-native-verifier.ps1
$model = (Get-ChildItem "$env:LEMONMESH_DATA_ROOT\models" -Recurse -Filter 'Qwen3-0.6B-Q4_0.gguf').FullName
python -m lemonmesh verifier --model $model
```

Varsayılan adres `http://127.0.0.1:8090`. Başlangıçta en az 1 GiB kullanılabilir
RAM gerekir. Worker kendi model bağlamını açar; mevcut Lemonade ile birlikte ek
bellek tüketir. Testte boşta duran Lemonade modeli geçici olarak bellekten çıkarılıp
sonunda aynı ayarlarla geri yüklendi. Deney servisi kalıcı olarak açık bırakılmadı.

`--runtime`, `--worker`, `--port`, `--session-ttl`, `--log` seçenekleri kullanılabilir.
Motor commit'i `59b716523` olmalıdır. Ctrl+C servisi ve kendi worker'ını durdurur.
Model indirmez. `LEMONMESH_VERIFIER_KEY` tanımlanırsa bütün uçlar Bearer anahtarı ister.
Tarayıcı Origin başlıkları reddedilir. LAN dinleme ve TLS yoktur. Bu prototipte
global bağlantı/thread sınırı henüz uygulanmadı; üretim sunucusu değildir.

## Uçlar

| Yöntem / yol | İşlem |
|---|---|
| `GET /health` | Protokol ve worker canlılığı; worker yoksa 503 |
| `POST /sessions` | Prompt'u tokenize edip tek hedef oturumu açar |
| `GET /sessions/{id}` | Güncel sürüm, konum, prefix özeti ve kalan bütçe |
| `POST /sessions/{id}/verify` | Aday bloğu doğrular ve işler |
| `DELETE /sessions/{id}` | Oturum/makbuzları kaldırır, gerçek KV'yi temizler |

JSON gövdesi en fazla 32 KiB; UTF-8 prompt en fazla 2048 bayt. Prompt tokenları,
çıktı bütçesi ve 9 rezerv token toplamı 512 bağlamına sığmalıdır. Çıktı bütçesi
1–128 token, aday blok 1–8 tokendır. Tek aktif oturum desteklenir; ikincisi 409 alır.

Oturum açma gövdesi:

```json
{"request_id":"open-1","prompt":"A computer handles a queue of requests by","max_output_tokens":16}
```

201 yanıtı: `session_id`, `version: 0`, prompt sonrası `position`, `prefix_sha256`,
`model_sha256`, `tokenizer_fingerprint`, `prompt_tokens`, `remaining_tokens`,
`terminal`, blok sınırı ve TTL. Doğrulama gövdesi:

```json
{
  "request_id": "block-1",
  "expected_version": 0,
  "position": 9,
  "prefix_sha256": "OTURUM_YANITINDAN",
  "model_sha256": "OTURUM_YANITINDAN",
  "tokenizer_fingerprint": "OTURUM_YANITINDAN",
  "draft_tokens": [1667,264,7177,315]
}
```

Örnekteki konum/tokenlar evrensel değildir; gerçek oturum ve taslak bilgilerini
kullanın. Bütün alanlar zorunlu, fazladan alanlar hatadır. Yanıt `accepted_draft_tokens`,
`emitted_tokens` ve güncel oturum durumunu verir. Emitted tokenlar kabul edilen prefix
ile düzeltme/sonraki tokenı içerir; EOS ve çıktı bütçesi korunur. Her yeni başarılı
blok sürümü bir artırır. Sonraki istekte yanıtın sürüm/konum/özetini kullanın.

Prefix SHA256, tüm işlenmiş token kimliklerinin signed int32 little-endian olarak
ardışık kodlanmasına aittir. Model özeti GGUF dosyasının SHA256'sıdır.
Tokenizer fingerprint'i model özeti ve `add_special=1:parse_special=1:v1`
seçeneklerine bağlıdır; farklı modellerin tokenizer uyumluluğunu ölçen evrensel
vocab hash'i değildir. Bu aşama tam hedef GGUF dosyasına bağlanır.

## Tekrar gönderim kuralları

- Yeni blok için yeni `request_id`; aynı kimlik ve aynı gövde aktif oturum boyunca
  önceden kaydedilen yanıtı aynen döndürür, native decode yapmaz.
- Aynı kimlik farklı gövdeyle 409 alır. Yeni kimlikte eski sürüm, yanlış konum,
  prefix, model veya tokenizer bilgisi native motora gitmeden 409 alır.
- Eşzamanlı aynı istek bir kez işlenir. Aynı sürümü kullanan farklı isteklerden
  biri ilerledikten sonra diğeri 409 alır.
- Daha eski işlemin tekrarı güncel durumu geri almaz. Güncel durum için GET kullanın.
  Açma isteğinin tekrarı da ilk yanıtı döndürür; modeli sıfırlamaz.
- Commit sonrası yanıt kaybolursa aynı gövde ve kimlikle tekrar gönderin.
  Yeni kimlikle körlemesine tekrar etmeyin.

Makbuzlar yalnızca bellektedir; her işlem en az bir token tükettiğinden en fazla
128 kayıt tutulur. Süreç yeniden başlatılması, silme veya TTL sonrasında tekrar
garantisi yoktur. Varsayılan TTL 300 saniye; son oluşturma, doğrulama veya başarılı
tekrardan hesaplanır. GET TTL'yi uzatmaz. Süre aşımı sonraki oturum işleminde tembel
kontrol edilir ve KV temizlenir.

Native hata veya 60 saniyelik worker zaman aşımında bilinmeyen commit otomatik
tekrarlanmaz; oturum geçersizleşir. Servisi yeniden başlatıp yeni oturum açın.
Bu protokol kalıcı transaction günlüğü değildir. Üretim greedy argmax ile sınırlıdır;
temperature sampling, penalties ve grammar yoktur. Dönen kimlikler için metne
dönüştüren istemci de henüz sağlanmıyor.

## Gerçek doğrulama

```powershell
python scripts/check-verifier-protocol.py --model $model --output artifacts/my-loopback-check.json
```

Betik geçici portta servis açar, sonunda kapatır. Adayları normal hedef çıktısından
hazırlar ve hatalı token enjekte eder: oracle fixture kullanır, bağımsız taslak
model veya hızlanma kanıtı değildir.

5 Aralık 2026 koşusunda 17 gerçek HTTP/native kontrol geçti. Üç benzersiz blok
işlendi; dört tekrar önbellekten döndü; yedi çakışma reddedildi. Son 16 token normal
referansla eşleşti. Yanıtı kaybetme, eşzamanlı tekrar, eski yanıtı yeniden alma,
çıktı bütçesi ve gerçek KV temizliği doğrulandı.

Ham rapor: `artifacts/verifier-loopback-2026-12-05.json`.
Protokol ve HTTP hata yolları ayrıca fake backend ile test edilir; bunlar gerçek
native deneyin yerine geçmez. Bağımsız Q2_K taslak deneyi ayrıca tamamlandı.
LAN, iki cihaz ve büyük hedef model henüz doğrulanmadı.
