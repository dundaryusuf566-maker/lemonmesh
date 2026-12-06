# Yerel greedy token bloğu doğrulayıcısı

> English: [README.md](README.md)

Bu deneysel C++ adaptörü, gerçek llama.cpp hedef modelinin KV belleği üzerinde
aday token bloğunu değerlendirir. Windows x64, llama.cpp commit `59b716523` ve
Qwen3-0.6B Q4_0 ile doğrulandı. Çalışan sohbet geçidine bağlı değildir;
ayrı bir [deneysel loopback servisi](../docs/verifier-protocol.tr.md) vardır.

## Gerçekleştirilen işlem

`GreedyVerifier::reset()` prompt'u hedef motora işler. `verify(draft, budget)`:

1. Aday token aralığını, 1–8 token blok uzunluğunu ve bağlam kapasitesini doğrular.
2. İlk aday için önceden hesaplanan hedef logits'ini kullanır; tüm aday bloğu
   tek `llama_decode` çağrısında işler ve gerekli her konumun logits'ini alır.
3. Hedef argmax tokenlarıyla eşleşen en uzun prefix'i kabul eder. İlk uyumsuzlukta
   düzeltme tokenını, tüm adaylar kabul edilirse sonraki tokenı seçer.
4. `llama_memory_seq_rm` ile reddedilen veya çıktı bütçesi dışında kalan suffix'i
   gerçek KV belleğinden kaldırır. Düzeltme/sonraki token için tek ek decode yapar.
5. KV son konumunu işlenen token sayısıyla kontrol eder. Kabul edilen EOS üretimi
   sonlandırır; yanlış önerilen EOS ise kabul edilmez. Sıfır bütçe durumu değiştirmez.

Motor hatası veya desteklenmeyen rollback, oturumu kullanılamaz işaretler;
`reset()` çağrılmadan devam edilemez. Bu, hata sonrası sessiz KV bozulmasını önler;
dayanıklı işlem günlüğü veya ağ seviyesinde atomik commit değildir.

## Derleme ve test

Ön koşul: MinGW-w64 `g++` PATH üzerinde; mevcut Lemonade CPU runtime'ı veri klasöründe (`LEMONMESH_DATA_ROOT`, `LemonMesh Ekstra` veya `D:\LemonMesh`).
Model/DLL indirmez. Eksikse yalnızca aynı commit'e ait yedi küçük başlık dosyasını
`artifacts/native/include` altına indirir. Farklı engine commit'ini reddeder.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\build-native-verifier.ps1
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\test-native-verifier.ps1
```

Özel yollar için `-RuntimeDir`, `-ModelPath`, `-ReportPath` kullanılabilir.
Komutlardaki execution policy yalnızca açılan PowerShell sürecine uygulanır;
bu bilgisayarda PowerShell 5.1'in varsayılan betik kısıtı nedeniyle gereklidir.
Test başlamadan en az 1 GiB kullanılabilir RAM aranır. Test 120 saniyede
tamamlanmazsa yalnızca kendi oluşturduğu süreç durdurulur. Mevcut servisler korunur.
Eski raporların üzerine yazılmaz. DLL bağımlılık yolu yalnızca test süresince
ayarlanır ve sonunda geri yüklenir.

Kaynak kod `native/` altında, exe, motor başlıkları ve günlükler Git dışında
`artifacts/` altında kalır. Adaptör pinned sürümde hâlâ bulunan eski batch C API'sini
kullanır; motor sürümü değişince yeniden uyumluluk kontrolü gerekir.

## 5 Aralık 2026 sonucu

30 senaryo grubunun tamamı gerçek CPU modeli üzerinde geçti:

- Üç prompt için tüm adayların doğru olması ve 0., 2., 3. konumdaki hatalar.
- Kabul edilen çıktı ve sonraki sekiz tokenın bağımsız normal greedy koşuyla eşleşmesi.
- Ardışık bloklarda durum devamlılığı ve KV son konumu.
- Çıktı bütçesi, sıfır bütçe, 1 ve 8 token blok sınırları.
- Boş, negatif, sözlük dışında ve fazla uzun blokların durumu değiştirmeden reddi.
- Gerçek EOS ile durma; yanlış taslak EOS'un reddi; EOS sonrasında değişmezlik.
- Bağlam taşmasının KV durumunu değiştirmeden reddedilmesi.

Rapor: `artifacts/native-verification-ps51-verified-2026-12-05.json`.
Raporda model, llama DLL ve test exe SHA256 değerleri, motor sürümü ve geçen senaryolar bulunur.
Derleme ve test betikleri Windows PowerShell 5.1 üzerinde de doğrulandı.

## Kanıtın sınırı

Adaylar test için normal hedef çıktısından hazırlanır; yanlış adaylar kontrollü
olarak eklenir. Bu bir oracle test fixture'ıdır, bağımsız draft model değildir.
Hedef değerlendirme ve KV rollback gerçektir; hızlanma, ağ üzerinden çıkarım veya
olasılıklı örnekleme doğruluğu iddiası yoktur. Eşleşme denenen model/quantization,
promptlar ve argmax üretimi için ölçülmüştür; tüm modeller için garanti değildir.

Native oturum tek sahipli ve tek sequence'lidir; thread-safe değildir. Python
loopback katmanı erişimi seri hale getirir ve oturum kimliği, sürüm/offset,
tekrar istekleri ile hedef/prefix eşleşmesini kontrol eder. İsteğe bağlı Bearer
anahtarı HTTP katmanındadır; native pipe yalnızca sahip süreç tarafından kullanılır.
Maksimum bağlam 512, blok uzunluğu 8'dir; grammar, penalties, temperature sampling
ve özel sampler zincirleri bu doğrulayıcının kapsamında değildir.

Sınırlı loopback oturum protokolü ve ayrı Q2_K taslak modeliyle doğruluk deneyi
tamamlandı. [Bağımsız taslak deneyi](../docs/independent-draft.tr.md) bellek sınırını
ve model değiştirme maliyetini açıklar. Native oracle testleri ayrıca korunur.

Kaynak arayüz: [llama.h — 59b716523](https://github.com/ggml-org/llama.cpp/blob/59b716523/include/llama.h).
