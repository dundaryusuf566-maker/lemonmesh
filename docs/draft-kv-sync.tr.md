# Taslak KV güncellemesi — 6 Aralık 2026

> English: [draft-kv-sync.md](draft-kv-sync.md)

Resident taslak modeli ilk blokta prompt'u yükler. Sonraki bloklarda `SYNC`,
mevcut taslak dizisi ile hedefin onayladığı dizinin ortak önekini korur, farklı
suffix'i `llama_memory_seq_rm` ile siler ve yalnızca eksik token'ları işler.
Tam kabulde bonus token eklenir; ret durumunda düzeltme işlenir. Yalnızca
kısaltmada sonraki logits'i yenilemek için son kalan token tekrar hesaplanır.
Aynı diziyle SYNC çağrısı decode yapmaz. EOS silinirse üretim devam edebilir.

Native hata durumunda bağlam geçersizleşir; reset gerekir. SYNC özel worker
pipe'ındadır, HTTP'ye yeni bir endpoint eklenmedi. Uzunluk 1..511 token'dır.
Sayaç `decoded_tokens`, native decode'a gönderilen token sayısını ölçer;
KV aktarım byte'ı, süre veya tüm sistemin iş yükü değildir.

## Kullanım

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts/build-native-verifier.ps1
$target = (Get-ChildItem "$env:LEMONMESH_DATA_ROOT\models" -Recurse -Filter 'Qwen3-0.6B-Q4_0.gguf').FullName
python -m lemonmesh draft-experiment --target-model $target --draft-model "$env:LEMONMESH_DATA_ROOT\models\draft\Qwen3-0.6B-Q2_K.gguf" --tokens 16 --output artifacts/my-kv-experiment.json
```

Varsayılan `--draft-sync incremental`. Eski davranışı karşılaştırmak için
`--draft-sync reset` kullanılır. `--serial-models` ile worker çıkarıldıysa KV
yoktur: istenen önek doğrudan yeniden yüklenir. Bu modda KV kazancı raporlanmaz.
Eski speculative suffix önce yüklenip sonra silinmez. Model RAM koruması (1 GiB)
değişmedi; otomatik servis kapatma veya model indirme yapılmaz.

## Gerçek ölçüm

İki model aynı anda bellekte kaldı; Q2_K taslak ve Q4_0 hedef, üç istemde
loopback HTTP üzerinden toplam 20 blok işledi. Üretilen 48 token normal hedef
üretimiyle birebir eşleşti; 72 adaydan 30'u kabul edildi, native hata olmadı.

| İstem | KV hazırlığında işlenen token | Aynı bloklarda tam reset gereksinimi | Normal hedef | Taslaklı toplam |
| --- | --- | --- | --- | --- |
| İngilizce | 14 | 111 | 0,299 s | 0,804 s |
| Python | 9 | 60 | 0,269 s | 0,633 s |
| Türkçe | 13 | 103 | 0,274 s | 0,993 s |
| Toplam | 36 | 274 | 0,841 s | 2,430 s |

İlk prompt yüklemesi dahildir. 274, gözlenen blokların önek uzunluklarının
toplamıdır; ayrıca çalıştırılmış reset koşusunun ölçümü değildir. 36 native
sayaçlardan ölçüldü. Bu hazırlık işi %86,9 azaldı; aday üretimi ve hedef decode
bu sayıya dahil değildir. Süreler tek koşunun teşhis verisidir, hız benchmark'ı
değildir. Taslaklı akış halen yalnızca hedefi çalıştırmaktan yavaştır.

Test sırasında boşta olan Lemonade modeli geçici çıkarıldı; finally bloğunda
CPU/context1024/parallel1 ayarlarıyla geri yüklendi. Deney worker'ları kapatıldı.
RAM uygunluğu anlık duruma bağlıdır; önceki gün iki resident model başlayamamıştı.

## Doğrulama ve gözlenen fark

İlk test, taslak devamının tam prefill ile birebir eşit olmasını şart koştu ve
başarısız oldu. Değişmeyen KV'ye yapılan no-op SYNC bile bu karşılaştırmada fark
gösterdi: aynı ağırlık/önek, farklı decode geçmişinde aynı uzun devamı garanti
etmiyor. Sayısal neden bu çalışmada ayrıca izole edilmedi. Bu fark gizlenmedi;
raporda her iki token dizisi tutulur. Taslak adaylarının aynı olması protokolün
doğruluk şartı değildir; nihai çıktıyı hedefin greedy doğrulaması belirler.

- 21 senaryoda KV son konumu ve işlenen token sayısı kontrol edildi; aynı decode
  geçmişindeki no-op çıktısı değişmedi. Tam reset devamıyla 15/21 eşleşti.
- EOS ekleme, üretimin durması ve EOS geri alınca devam etme doğrulandı.
- Önceki günün kayıtlı hedef yanıtlarıyla 18 blok tekrarlandı: taslak bloklarının
  13'ü önceki adaylarla aynıydı. Bu kayıt tekrarı canlı hedef testi değildir.
- Ayrı canlı hedef deneyinde üç istemin nihai çıktısı referansla birebir eşleşti.
- Eski 30 native doğrulama senaryosu geçti. Python testleri istemci geçişini ve
  model çıkarıldıktan sonra tam yüklemeye dönülmesini kapsar.

```powershell
python scripts/check-draft-sync.py --model "$env:LEMONMESH_DATA_ROOT\models\draft\Qwen3-0.6B-Q2_K.gguf" --output artifacts/my-sync-check.json
```

Yerel ham raporlar: `artifacts/draft-kv-checked-2026-12-06.json`,
`artifacts/draft-kv-measured-2026-12-06.json`,
`artifacts/native-regression-2026-12-06.json`. İlk başarısız karşılaştırmanın
tamamlanmamış raporu `artifacts/draft-kv-diagnostic-2026-12-06.json` içinde,
token farkı çalıştırma çıktısında kayıtlıdır.
JSON raporlar depoda yayımlanır. Model indirmesi yapılmadı.
