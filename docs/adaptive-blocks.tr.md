# Kabul oranına göre taslak blok uzunluğu

> English: [adaptive-blocks.md](adaptive-blocks.md)

`draft-experiment --block-policy adaptive`, her oturum için ayrı bir denetleyici
oluşturur. Başlangıç uzunluğu `--block-size` (varsayılan 4), sınırlar 1..8'dir.
Varsayılan politika `fixed` olarak korundu; deneysel politika sohbet geçidine
otomatik olarak eklenmedi.

Kurallar yalnızca başarılı ve doğrulanmış hedef yanıtından sonra uygulanır:

- Kabul / öneri %50'nin altındaysa uzunluk yarıya iner (aşağı yuvarlama, en az 1).
- Art arda iki blokta kabul en az %75 ise uzunluk bir artar (en fazla 8).
- Aradaki oranlarda uzunluk korunur, büyüme serisi sıfırlanır.
- EOS veya çıktı bütçesiyle biten blok denetleyiciyi güncellemez.
- Üretim isteği her zaman kalan çıktı bütçesiyle sınırlanır.

Bonus/düzeltme token'ı kabul sayılmaz. Oran gerçek önerilen token sayısından
hesaplanır. Her blok raporu `requested_block_size`, `next_block_size` ve
`policy_decision` alanlarını içerir. Hedefin doğrulama ve KV geri alma mantığı
değişmez. Politika basit bir kabul sezgisidir; süre/maliyet optimumu değildir.

## Çalıştırma

```powershell
$target = (Get-ChildItem "$env:LEMONMESH_DATA_ROOT\models" -Recurse -Filter 'Qwen3-0.6B-Q4_0.gguf').FullName
python -m lemonmesh draft-experiment --target-model $target --draft-model "$env:LEMONMESH_DATA_ROOT\models\draft\Qwen3-0.6B-Q2_K.gguf" --block-policy adaptive --tokens 16 --output artifacts/my-adaptive.json
```

ABBA karşılaştırması (fixed, adaptive, adaptive, fixed):

```powershell
python scripts/compare-block-policies.py --target-model $target --draft-model "$env:LEMONMESH_DATA_ROOT\models\draft\Qwen3-0.6B-Q2_K.gguf" --tokens 16 --output artifacts/my-policy-comparison.json
```

Betik her koşunun hedef referansına eşit olmasını ve koşular arasındaki nihai
token dizilerinin de aynı kalmasını kontrol eder. Her koşu ayrı raporlanır;
tamamlanmayan karşılaştırma başarı olarak özetlenmez. Özet toplam blok/aday/kabul,
toplam süre ve vaka sürelerinin medyanını verir. Kısa koşular geniş bir hızlanma
iddiası için yeterli değildir. Dış servisler başlatılmaz veya durdurulmaz.

`--serial-models` tek modeli bellekte tutan doğruluk deneyi için kullanılabilir;
bu moddaki süreler model yükleme maliyetini içerir. CLI otomatik model indirmez.

## 6 Aralık 2026 doğrulama durumu

59 Python testi geçti. Yedi yeni test; sabit mod, kalan bütçe, alt/üst sınırlar,
büyüme için iki başarılı blok şartı, terminal blok, geçersiz gözlem ve farklı
kabul örüntülerinde nihai çıktının korunmasını kapsar. Bunlar fake backend
testleridir, gerçek model ölçümü değildir.

İlk denemelerde Lemonade servisi kapalıydı. Gerçek resident karşılaştırma başlangıcı
1 GiB boş RAM korumasında durdu. Sonraki tek-model denemesi de boş RAM'in
dalgalanması nedeniyle ilk worker yüklenmeden aynı korumaya takıldı. İki rapor
da `completed: false`: `artifacts/block-policy-2026-12-06-0-fixed.json` ve
`artifacts/adaptive-serial-2026-12-06.json`. Bu başarısız başlangıçlar başarı
olarak sayılmaz. RAM koruması değiştirilmedi.

Her worker başlangıcı en az 1 GiB boş RAM ister; resident koşuda ikinci model
başlatılırken de bu koşul sağlanmalıdır.

## Tamamlanan gerçek ABBA karşılaştırması

Kullanıcı kullanılmayan uygulamaları kapattıktan sonra boş RAM 2.900.062.208 byte
(yaklaşık 2,7 GiB) oldu. Q4_0 hedef ve Q2_K taslak aynı anda bellekte tutuldu;
artımlı KV güncellemesi açık, başlangıç blok uzunluğu 4, çıktı bütçesi 16 idi.
Sıra fixed/adaptive/adaptive/fixed; her koşuda İngilizce, Python ve Türkçe istemler
kullanıldı. Dış Lemonade servisi başlatılmadı; deney kendi worker'larını kapattı.

12 vakadaki toplam 192 çıktı token'ı hem kendi hedef referansıyla hem de aynı
istemin diğer koşulardaki çıktısıyla birebir eşleşti. Her politika altı vaka ve
96 çıktı token'ı üretti. Sonuçlar:

| Ölçüm | Sabit | Uyarlamalı |
| --- | --- | --- |
| Doğrulanan blok | 40 | 52 |
| Önerilen taslak token | 144 | 104 |
| Kabul edilen taslak token | 60 | 46 |
| Kabul oranı | %41,7 | %44,2 |
| Toplam taslaklı süre | 4,150 s | 3,791 s |
| Vaka süresi medyanı | 0,743 s | 0,653 s |

Aday sayısı %27,8 azaldı; doğrulama turu %30 arttı. Toplam sürede gözlenen azalma
%8,6'dır. Bu, sabit speculative politikayla karşılaştırmadır; yalnızca hedef
modelden hızlı olunduğu anlamına gelmez. Bütün vakalarda normal hedef üretimi
taslaklı akıştan hızlı kaldı.

Etki isteme bağlıydı: Python vakasının ortalaması sabitte yaklaşık 0,531 s,
uyarlamalıda 0,565 s oldu. İki tekrar/politika, üç kısa istem ve yerel HTTP;
istatistiksel güven aralığı veya genel hızlanma iddiası yoktur. Başlangıç/model
yükleme toplam süreye dahil değildir; deney raporu `speed_benchmark: false`
işaretini korur. Sabit politika varsayılan kalır.

Ham rapor: `artifacts/block-policy-abba-ready-2026-12-06.json` (completed=true).
Dört koşunun ayrı raporları aynı adın `-0-fixed`, `-1-adaptive`, `-2-adaptive`,
`-3-fixed` ekli dosyalarıdır. JSON raporlar depoda yayımlanır; sayısal özet burada
tutulur. Sonraki değerlendirme daha uzun/farklı istemler ve kabul oranının yanı
sıra taslak üretim/doğrulama maliyetini kullanan bir karar kuralıdır.
