# Bağımsız taslak model deneyi

> English: [independent-draft.md](independent-draft.md)

Hedef: Qwen3-0.6B Q4_0. Taslak: Qwen3-0.6B Q2_K. Farklı quantization ağırlıkları
ve ayrı model bağlamları kullanılır; iki modelin parametre sayısı aynıdır. Adaylar
hedef referansından alınmaz: Q2_K modeli kendi argmax çıktısını üretir. Hedefin
normal üretimi yalnızca deney sonunda doğruluk karşılaştırmasında kullanılır.

Bu, daha küçük parametreli taslak/büyük hedef veya iki cihaz deneyi değildir.
8081 sohbet geçidiyle entegre değildir. Greedy token kimlikleri döner; sohbet
şablonu, metin detokenization ve olasılıklı örnekleme bu deneyde yoktur.

## Çalıştırma

Önce `scripts/build-native-verifier.ps1` ile worker derlenmelidir.

```powershell
$target = (Get-ChildItem "$env:LEMONMESH_DATA_ROOT\models" -Recurse -Filter 'Qwen3-0.6B-Q4_0.gguf').FullName
python -m lemonmesh draft-experiment --target-model $target --draft-model "$env:LEMONMESH_DATA_ROOT\models\draft\Qwen3-0.6B-Q2_K.gguf" --serial-models --tokens 16 --output artifacts/my-independent-draft.json
```

Çıktı dosyası mevcutsa üzerine yazılmaz. `--prompt` tekrarlanabilir; varsayılan
üç istem İngilizce, Python ve Türkçe örneklerdir. `--block-size` 1..8,
`--tokens` 1..128 aralığındadır. Model veya runtime otomatik indirilmez.

Her model yüklemesi öncesi en az 1 GiB kullanılabilir RAM gerekir. Bu bilgisayarda
Lemonade modeli boşta olduğu doğrulanarak test boyunca bellekten çıkarıldı ve
`finally` bloğunda CPU/context1024/parallel1 ayarlarıyla geri yüklendi. CLI bu
servis yönetimini kendisi yapmaz. Bellek kontrolü başarısızsa model yüklemez.

`--serial-models` tek modeli bellekte tutar; her rol değişiminde önceki worker
kapanır, yeni worker yüklenir ve onaylanmış token dizisi yeniden işlenir. İki
modelin aynı anda yüklenmesi bu koşuda RAM korumasına takıldı. Bayrak olmadan
iki resident worker kullanılır; bu yol bu bilgisayarda uçtan uca doğrulanamadı.

## Uyumluluk ve durum yönetimi

GGUF v3 metadata içindeki bütün `tokenizer.*` alanları tipleri ve değerleriyle
karşılaştırılır; anahtar sırası etkisizdir. Farklılıkta token kimlikleri paylaşılmaz.
Bu bilinçli olarak katıdır: uyumlu olabilecek farklı metadata da reddedilebilir.
Runtime commit'i `59b716523`, tokenizer seçenekleri add_special/parse_special=true
olarak sabittir. İlk istemin gerçek token dizisi ayrıca karşılaştırılır.

Bu metadata imzası, HTTP protokolünün hedef dosyasına bağlı
`tokenizer_fingerprint` değerinden ayrıdır. Her doğrulama isteği hedefin bildirdiği
model ve tokenizer kimliğini taşır. İstemci yanıtın request/session kimliğini,
sürümünü, konumunu, kabul edilmiş önekini ve kalan bütçeyi kontrol eder.

5 Aralık sürümünde her blokta taslak bağlamı hedefin onayladığı önekten yeniden kurulur. Reddedilen
taslak suffix'i sonraki bloğa taşınmaz. HTTP oturumu başarı/hata sonunda silinir;
deney worker'ları ve geçici loopback sunucusu kapatılır. Model değiştirme havuzu
yalnızca bu sıralı deney içindir; eşzamanlı istemcilere sunulmaz.

## 5 Aralık 2026 sonucu

| İstem | Çıktı eşleşmesi | Kabul / öneri | Hedef normal süre | Taslaklı toplam süre |
| --- | --- | --- | --- | --- |
| İngilizce kuyruk açıklaması | 16/16 token | 10/22 | 0,615 s | 14,447 s |
| Python fibonacci | 16/16 token | 13/15 | 0,259 s | 9,110 s |
| Türkiye'nin başkenti | 16/16 token | 9/32 | 0,278 s | 18,487 s |

Toplam 18 blok, 32/69 kabul (%46,4), 37 model yüklemesi, sıfır native hata.
Bu süreler tek koşunun teşhis verisidir; sıralama, önbellek, model yükleme ve
yeniden prefill maliyetleri ayrıştırılmamıştır. Hızlanma yoktur. RAM korumasını
geçemeyen eşzamanlı yükleme deneyi başarı olarak sayılmaz.

Ham raporlar yerel `artifacts/draft-serial-2026-12-05.json` ve başarısız başlangıç
için `artifacts/draft-independent-2026-12-05.json` dosyalarıdır. Artifacts Git'e
dahil edilmez. Python test paketinde toplam 51 test geçti; yeni testler kabul,
ret, düzeltme sonrası yeniden eşleme, EOS, bozuk yanıt, tokenizer uyuşmazlığı ve
tek modelin bellekte kalmasını kapsar. Bunlar gerçek GGUF deneyiyle ayrıdır.

## Model kaynağı

[Unsloth Qwen3-0.6B GGUF — sabit revizyon](https://huggingface.co/unsloth/Qwen3-0.6B-GGUF/tree/50968a4468ef4233ed78cd7c3de230dd1d61a56b).
Taslak `Qwen3-0.6B-Q2_K.gguf`, 296.238.784 byte, D diskinde tutulur.

SHA256:

```text
target: 33bcc57074ec7b6eada5a90651ee546ec0c2b271002c22baf9f1b2dd1e8f75cb
draft:  26d035ea15c4a2853e8d20ffc56a76f6164e17dbb6c9e532c5766700c404519d
tokenizer metadata: 81f45c2c698879f9960cf8a8156cbc79dcc21dae65558d16b0378aeb596676e7
```

6 Aralık'ta [KV suffix güncellemesi](draft-kv-sync.tr.md) tamamlandı; resident modda
varsayılan olarak kullanılır. Yukarıdaki 5 Aralık raporu eski tam-prefill koşusudur.
Gerçek hız değerlendirmesi için tekrarlı karşılaştırma gerekir.
