# Gerçek kullanım senaryoları — 6 Aralık 2026

> English: [workload-validation.md](workload-validation.md)

LemonMesh 0.2.4, Lemonade 2026.50.5, CPU Qwen3-0.6B Q4_0; yüklü bağlam 1024.
Model veya ayarlar değiştirilmedi. `scripts/validate-workloads.py`, geçit
taşıma/güvenilirlik kontrollerini model cevabının dar doğruluk kontrollerinden
ayrı tutar. Genel model kalite puanı üretmez.

```powershell
python scripts/validate-workloads.py --output artifacts/my-workloads.json
```

Çalışan servisler, boş kuyruk ve tek hazır hedef model gerektirir. Başka yük
göndermeden çalıştırın. Yeni model indirilmez; modelin ürettiği Python kodu
çalıştırılmaz. Çıktı dosyası varsa üzerine yazılmaz. Rapor `transport_passed`
ve `quality_passed` değerlerini ayrı saklar; quality=false sonucu başarılı
taşımayla gizlenmez. Komut çıkış kodu taşıma kontrollerine aittir.

## Sonuçlar

| Senaryo | Girdi token'ı | Çıktı token'ı | Sonuç |
| --- | --- | --- | --- |
| `add(a,b)` fonksiyonu üretme | 42 | 17 | Beklenen AST ile aynı; doğrudan/geçit yanıtı eşit |
| 8 kayıtlı belge | 145 | 6 | Ortadaki kaydın kodu doğru; yollar eşit |
| 24 kayıtlı belge | 369 | 6 | Ortadaki kaydın kodu doğru; yollar eşit |
| 48 kayıtlı belge | 705 | 6 | Ortadaki kaydın kodu doğru; yollar eşit |
| 400 kayıtlı, bağlamı aşan belge | 5633 | — | İki yol da 400; ardından sohbet tekrar başarılı |
| Dört eşzamanlı bağımsız sohbet | Ayrı system/user mesajları | Ayrı kısa yanıtlar | Dördü de tamamlanmış SSE; her biri kendi işaretini döndürdü |

Kod denetimi yalnızca `def add(a,b): return a+b` ile yapısal eşdeğerliktir.
İthal modüller, fazladan kod veya yanlış işlem başarılı sayılmaz; kod hiçbir
zaman exec/eval edilmez. Bu, genel kod yazma becerisi veya güvenli kod üretimi
benchmark'ı değildir.

Belge kontrolleri sentetik metnin içinden belirli kaydı bulmadır; RAG,
doküman indeksleme, PDF okuma veya çok uzun bağlam desteği değildir. En büyük
başarılı girdi 705 token'dır. Modelin teorik bağlam kapasitesiyle bu cihazda
yüklü 1024 token ayarı karıştırılmaz.

Eşzamanlı dört istemci için üç istek FIFO kuyruğuna girdi, üçü de kabul edildi.
Timeout ve queue_full sayacı artmadı. İsteklerin admission süreleri yaklaşık
0,4 / 250 / 524 / 745 ms idi; tamamlanma sırası istemci numarasını takip etmek
zorunda değildir. Dört yanıt yalnızca kendi işaretini içerdi; başka istemcinin
işareti gözlenmedi. Sonunda inflight=0 ve kuyruk depth=0. Bu bağımsız sohbet
eşzamanlılığıdır; planlayan/araç kullanan çoklu ajan çerçevesi değildir.

Toplam 15 API çağrısı: dört doğrudan/geçit çifti, iki bağlam aşımı isteği,
bir toparlanma isteği ve dört eşzamanlı sohbet. 10 taşıma kontrolü ve 6 dar
cevap kontrolü geçti. JSON ve SSE yolları kullanıldı. Tek koşudur; sürelerden
hızlanma veya yük kapasitesi garantisi çıkarılmaz.
Değerlendirme fonksiyonlarının üç yeni testi dahil toplam 97 Python testi geçti.

## Açığa çıkan sınırlar

- ~~Geçit bağlam aşımında genel `Upstream rejected request` mesajı döndürüyordu.~~
  **0.2.5'te düzeltildi:** geçit artık `code: context_length_exceeded`, `param: messages`
  ve `lemonmesh.context_window / prompt_tokens / overflow_tokens` alanlarıyla OpenAI uyumlu
  hata döndürür; düğüm arızalı sayılmaz. `validate-workloads.py` bunu
  `overflow_error_code_preserved` kontrolüyle doğrular.
- Uzun belge desteği için bağlam bütçesini önceden görünür kılmak veya uygulama
  tarafında belgeyi bölmek gerekir; bu çalışma otomatik bölme eklemedi.
- Küçük görevlerin geçmesi 0,6B modelin genel cevap kalitesini 9/10 yapmaz.
- Dört istemcinin tek kısa koşusu uzun süreli yük/kararlılık kanıtı değildir.

Ham rapor: `artifacts/workloads-2026-12-06.json`; completed, transport_passed ve
quality_passed değerleri true. Tam yanıtlar, kullanım sayaçları ve önce/sonra
durum görüntüleri saklanır. JSON rapor depoda yayımlanır.

Sonraki öncelik: bağlam sınırı gibi beklenen hatalar için anlaşılır API kodları,
ardından tekrarlı karışık iş yükünde kaynak/iptal/toparlanma testi.
