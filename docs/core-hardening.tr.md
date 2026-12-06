# Çekirdek sağlamlaştırması — 0.2.1

> English: [core-hardening.md](core-hardening.md)

## Tamamlanan düzeltmeler

**Servis canlılığı ve model hazırlığı ayrıldı.** Önceki sürüm `/health` HTTP 200
olduğunda düğümü bütün yapılandırılmış modeller için kullanılabilir sayıyordu.
`health_mode="lemonade"` artık `all_models_loaded` içinden yalnızca model adı
eşleşen, `loaded=true`, `backend_alive=true`, `backend_health="ready"` kayıtları
kabul eder. Eksik/bozuk/aşırı büyük sağlık yanıtı hazır sayılmaz. Bir düğümde A
hazırken B hazır değilse B istekleri A'nın durumuna dayanarak gönderilmez.

Model yoksa veya yükleniyorsa istek 503 alır; otomatik soğuk yükleme yapılmaz.
Bu, RAM baskısında beklenmedik model yüklemesini de önler. Başlatıcı modeli
önceden yükler. `/mesh/status` artık `ready_models`, `health_mode`, `health_error`
alanlarını içerir. `/health` canlılık, `/ready` en az bir hazır model bilgisidir.
`/ready` boş kapasite/RAM garantisi değildir. `/v1/models` yapılandırılmış model
listesi olarak kalır. Diğer uyumlu sunucular için varsayılan `basic` davranışı
korunur; örnek ve bu bilgisayarın yerel yapılandırması `lemonade` kullanır.

**Yarım SSE akışı artık başarı sayılmaz.** Önceki sürüm upstream EOF'yi başarılı
tamamlanma kabul ediyordu. Yeni izleyici parçalanmış paketleri, CRLF satırlarını,
yorumları ve çok satırlı data olaylarını takip eder. Tam bir `[DONE]` olayı
gerektirir. JSON hata olayı, bozuk olay, 1 MiB'ı aşan olay veya erken EOF hata
sayılır. İstemciye baytlar değiştirilmeden aktarılır; başlamış akışa ikinci HTTP
durumu veya yapay tamamlanma eklenmez. Content-Length verilen normal yanıtta
eksik gövde de hata sayılır. Kapasite `finally` içinde serbest bırakılır; POST
başka düğüme tekrar gönderilmez.

İstemci kopması gelen akış parçaları arasında kontrol edilir. `[DONE]` alındıktan
sonra upstream EOF beklenmez. Upstream tamamen sessizse `read1` bloklanabilir;
bu sürüm her durumda hızlı iptal garantisi **vermez**.

## Doğrulama

72 Python testi geçti. Yeni kontroller model olmaması, yanlış model, ölü arka uç,
hazırdan yüklenmemiş duruma geçiş, eksik metadata, parçalanmış SSE, eksik DONE,
hata olayı, olay boyutu sınırı ve yarım akıştan sonra kapasitenin yeniden
kullanılmasını kapsar. Test backend'leri gerçek model kanıtıyla karıştırılmaz.

Yeni kod geçici geçitte gerçek Lemonade JSON/SSE ile doğrulandı. Ardından boşta
olan proje geçidi 0.2.1 ile yeniden başlatıldı; Lemonade/model durdurulmadı.
`/health` sürümü 0.2.1, `/ready` hazır model olarak Qwen3-0.6B-GGUF döndürdü.
Çalışan 8081 geçidinden JSON/SSE kontrolleri yeniden geçti.

## 9/10 hedefi için hâlâ açık koşullar

Bu sürüm için 9/10 veya üretime hazır puanı ilan edilmiyor. Kalan işler:

- Sessiz upstream ve başlık bekleme aşamasında hızlı iptal; ayrı bağlantı/ilk
  token/idle/toplam süre bütçeleri [0.2.2'de tamamlandı](request-lifecycle.tr.md).
  İşletim sistemi DNS çözümlemesinin kesilememesi ayrı sınırlamadır.
- Dinleyici başına HTTP handler sınırı ve kuyrukta sağlık yenilemesi
  [0.2.3'te tamamlandı](resource-limits.tr.md). Yönetim uçlarına ayrılmış slot ve
  ilk sağlık kontrolüne toplam süre bütçesi halen yoktur. Hazırlık anlık
  görüntüdür, sonraki çıkarımın kesin başarısı değildir.
- Uzun bağlam, kod ve çoklu ajan iş yüklerinde hata/iptal/baskı testleri.
  İlk [gerçek kullanım kontrolleri](workload-validation.tr.md) tamamlandı; 705 token
  girdi ve dört eşzamanlı sohbetin ötesinde uzun süreli yük doğrulaması halen açık.
- İki cihaz ve farklı Lemonade sürümlerinde uyumluluk doğrulaması.
- Normal JSON cevapların şema/doğruluk denetimi ve toplam yanıt boyutu sınırları.

Bu aşama güvenilirlik düzeltmesidir; token/s veya model cevap kalitesinde kazanç
iddiası yoktur. Sonraki öncelik sınırlı bağlantı ve iptal/süre bütçeleridir.
