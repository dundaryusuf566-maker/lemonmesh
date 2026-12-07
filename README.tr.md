# LemonMesh

> English: [README.md](README.md) (jüri için ana belge). Sürüm geçmişi: [CHANGELOG.md](CHANGELOG.md).

**Demo videoları:** [canlı demo, kesintisiz ekran kaydı](https://youtu.be/HD3UpE1qp2c) ve
[altyazılı 50 saniyelik anlatım](https://youtu.be/JuzxEFiQiZQ). İkisi de dizüstünde gerçek Lemonade ile çekildi.

## Kurulum

```powershell
pip install git+https://github.com/dundaryusuf566-maker/lemonmesh
lemonmesh demo      # modelsiz deneme: http://127.0.0.1:8080/mesh
```

Yalnızca Python 3.11+ gerekir; paketin bağımlılığı yoktur ve durum paneli pakete dahildir.

## 0.3.0 özeti: gerçek, heterojen bir ağ

Tek bir AMD Ryzen 7 6800H dizüstünde iki Lemonade 2026.50.5 düğümüyle doğrulandı: biri CPU, diğeri
Vulkan GPU. Yöntem ve dokuz koşunun tamamı: [docs/mesh-validation.md](docs/mesh-validation.md)
(İngilizce).

- **Hız farkındalıklı yönlendirme:** Her düğümün hızı kendi trafiğinden ölçülür. İstek, onu en erken
  bitirecek düğüme gider; yavaş düğüm yalnızca gerçek bir birikmede yardım eder.
- **Bağlam farkındalıklı yönlendirme:** Pencereler Lemonade `/health` yanıtından önceden okunur.
  Uzun istemler Lemonade tokenizer'ı ile ölçülür ve sığdıkları düğüme gider. Hiçbir düğüme sığmayan
  istem, modele dokunmadan `preflight: true` ile reddedilir.
- **Yedek düğüm (`standby = true`):** Yalnızca etkin düğümler isteği karşılayamadığında devreye girer.
  Aynı bilgisayarda CPU+GPU için önerilen düzen budur.
- **`/mesh` durum paneli ve `lemonmesh init`:** Panel kuyruğu, yuvaları, ölçülen hızları ve
  yönlendirme kararlarını gösterir. `init` yapılandırmayı çalışan Lemonade'den otomatik üretir.
- **Ölçümlerin bulduğu hatalar:**
  - Lemonade üretim sırasında `busy` bildirir ve geçit bunu "hazır değil" sayıp 503 dönüyordu.
  - llama.cpp `ctx_size` değerini `--parallel` slotlarına böler.
  - Dinleme kuyruğu 5 bağlantıyla sınırlıydı.
  - Hız SSE olayından ölçülüyordu.
  - Tarayıcı üzerinden siteler arası istekler engellenmiyordu.

| 12 eşzamanlı istek, medyan | Süre | token/sn |
|---|---:|---:|
| Yalnız CPU | 13,09 sn | 60,8 |
| Yalnız GPU | 2,71 sn | 290,0 |
| Ağ, iki düğüm etkin | 4,39 sn | 180,8 |
| **Ağ, CPU yedek** | **2,90 sn** | **269,1** |

Cihazlar sabitlendiğinde (her düğüm tek GPU), işlemcinin **dahili AMD Radeon 680M**'i RTX 3070 Ti
için yedek düğüm oldu. RTX'in modeli boşaltılınca Radeon 0,84 sn'de devraldı ve isteklerin hepsini
karşıladı. Radeon yedekteyken ağ RTX hızında çalıştı (yığın başına 2,18 sn; yalnız RTX 2,28 sn). Lemonade
`--device` argümanını kendisi yönettiği için sabitleme `GGML_VK_VISIBLE_DEVICES` ile yapılıyor
(`start-gpu-node.ps1 -Device Vulkan0`).

Dürüst sonuç: aynı bilgisayarda CPU düğümünü GPU ile paralel çalıştırmak GPU'yu yavaşlatıyor. CPU
yedek olarak tutulunca ağ GPU hızında çalışıyor, buna ek olarak yaklaşık 1 saniyede yük devri ve
bağlam yönlendirmesi sağlıyor. Aşağıdaki bölümler önceki sürümlerin ayrıntılı kaydıdır.

Lemonade sunucuları için hafif, kapasite farkındalığı olan çıkarım geçidi.
AMD Lemonade Developer Challenge için geliştirilen erken prototip.

## Çalıştırma

Python 3.11+ yeterlidir. Ek paket veya model indirmesi gerekmez.
Komutları bu depo klasöründe çalıştırın:

```powershell
python -m lemonmesh doctor
python -m lemonmesh demo
```

Demo iki yerel sentetik sunucuyu rastgele boş portlarda ve geçidi
`http://127.0.0.1:8080` adresinde başlatır. Durdurmak için Ctrl+C.
Bu demo model çalıştırmaz; dağıtık çıkarım hızlanmasını ölçmez.

Başka bir PowerShell penceresinde:

```powershell
$body = @{
  model = 'demo-model'
  messages = @(@{role = 'user'; content = 'Merhaba'})
} | ConvertTo-Json -Depth 5
Invoke-RestMethod http://127.0.0.1:8080/v1/chat/completions -Method Post -ContentType 'application/json' -Body $body
Invoke-RestMethod http://127.0.0.1:8080/mesh/status | ConvertTo-Json -Depth 6
```

## Gerçek Lemonade bağlantısı

Önce Lemonade'i ayrıca çalıştırın. `config.lemonade.toml` dosyasını
`config.local.toml` olarak kopyalayın; `base_url` ve `models` alanlarını
kurulumunuza göre düzenleyin. Model kimliklerini Lemonade'in `/v1/models`
yanıtından alın. Model yüklemek/indirmek bu geçidin görevi değildir.

```powershell
python -m lemonmesh serve --config config.local.toml
```

Güncel dokümandaki varsayılan adres `http://127.0.0.1:13305/v1`;
eski kurulumlarda port ve `/api/v1` öneki farklı olabilir.
Kaynaklar: [Lemonade API](https://lemonade-server.ai/docs/api/lemonade/),
[Yapılandırma](https://lemonade-server.ai/docs/guide/configuration/).
5 Aralık 2026 tarihinde Windows / Ryzen 5 5600H üzerinde Lemonade 2026.50.5,
llama.cpp CPU ve Qwen3-0.6B-GGUF (Q4_0) ile gerçek JSON ve SSE çıkarımı doğrulandı.
Bağlam 1024 token, tek yüklü model ve düğüm başına tek aktif istek kullanıldı.
Bu bir işlevsel kontroldür; performans veya çok cihazlı hızlanma ölçümü değildir.

### Bu bilgisayardaki hazır kurulum

Kurulu Lemonade, CPU modeli ve LemonMesh'i tek komutla başlatıp hazır olma durumunu kontrol edin:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts/start-local-stack.ps1
python scripts/check-real-inference.py --gateway-url http://127.0.0.1:8081/v1
```

Başlatıcı bu bilgisayardaki yerel yapılandırma içindir; yeni model indirmez.
Sağlıklı servisleri yeniden başlatmaz. Başlattığı servisler arka planda açık kalır;
günlükler `artifacts/stack-*` altındadır. Model hazır olmadan başarılı sayılmaz.
Ürün akışı normal Lemonade çıkarımını kullanır; yavaş olan native speculative
deney yolu otomatik açılmaz. [Entegrasyon durumu ve hız kazanımı sınırı](docs/lemonade-integration.tr.md).

Lemonade taşınabilir çalışma zamanı, model, önbellek, yapılandırma ve günlükler tek bir
veri klasöründe (`runtime`, `models`, `cache`, `config`, `logs`) tutulur. Klasör sırasıyla
`-DataRoot`, `$env:LEMONMESH_DATA_ROOT`, depo içindeki `LemonMesh Ekstra` ve `D:\LemonMesh`
konumlarında aranır. Klasör başka bilgisayara taşındıysa başlatıcı Lemonade'in `models_dir`
ayarını otomatik olarak yeni `models` klasörüne yönlendirir. Bu klasör Git'e eklenmez.
Resmi 2026.50.5 Windows ZIP paketi indirilirken GitHub'ın yayımladığı SHA256 ile doğrulandı.
Model dosyası yaklaşık 382 MB; CPU arka ucu ayrıca Lemonade tarafından indirildi.

Lemonade zaten çalışıyorsa yeniden başlatmayın. Sağlık kontrolü:

```powershell
Invoke-RestMethod http://127.0.0.1:13305/v1/health
```

Bilgisayar yeniden başlatıldıktan sonra, kurulu runtime'ı bir terminalde açın:

```powershell
.\scripts\start-lemonade.ps1
```

Başka bir terminalde gerçek model geçidini çalıştırın. `8081`, demo portu `8080`
ile çakışmaması için seçilmiştir:

```powershell
python -m lemonmesh serve --config config.local.toml --port 8081
```

`config.local.toml` bu bilgisayarda oluşturulmuştur ve Git'e dahil değildir.
Başka bilgisayarda örnek yapılandırmadan oluşturup model alanını
`Qwen3-0.6B-GGUF` olarak ayarlayın; runtime ve modeli ayrıca kurun.
Gerçek isteklerde `model` alanı `demo-model` yerine `Qwen3-0.6B-GGUF` olmalıdır.

Tek komutla JSON ve SSE kontrolü:

```powershell
python scripts/check-real-inference.py
```

Bu kontrol geçici bir portta kendi geçidini açıp kapatır; çalışan demoyu değiştirmez.
Lemonade'in çalışmasını ve modelin önceden indirilmesini gerektirir.
İlk çıkarımda Lemonade modeli tekrar yükleyebilir. Testteki süreler önbellekten
etkilenir ve kıyaslama sonucu olarak kullanılmamalıdır.

## Mevcut kapsam

- `GET /health`: geçidin canlılık kontrolü; düğüm hazır olma garantisi değildir.
- `GET /ready`: en az bir yapılandırılmış model hazırsa 200, değilse 503.
- `GET /v1/models`: yapılandırılmış model kimlikleri; yüklü/sağlıklı model keşfi değildir.
- `POST /v1/chat/completions`: JSON ve SSE yanıtlarını aktarır.
- `GET /mesh/status`: düğüm sağlığı, aktif istekler, başarı/hata sayaçları ve donanım anlık görüntüsü.
- Sağlıklı, modelle eşleşen düğümler arasında doluluk oranına göre seçim;
  eşitlikte daha az istek gönderilen düğüm tercih edilir.
- Düğüm başına eşzamanlı istek sınırı ve sınırlı FIFO bekleme kuyruğu.
  Kuyruk doluysa 429, bekleme süresi dolarsa 504, sağlıklı düğüm yoksa 503,
  model tanımlı değilse 404.
- Sağlık kontrolü istek sırasında, en fazla iki saniyelik önbellekle yapılır.
  Kontroller sıralıdır; erişilemeyen her düğüm iki saniyeye kadar gecikme ekleyebilir.
- `health_mode = "lemonade"` ile servis yanıtı yanında modelin yüklü olması,
  arka ucunun canlı olması ve `backend_health=ready` şartları aranır. Soğuk model
  otomatik yüklenmez; önce başlatıcı veya Lemonade üzerinden yükleyin. Genel
  OpenAI uyumlu sunucu/demolar için eski `basic` modu korunur.
- POST tekrar denenmez. Kısmen üretilmiş yanıtı başka düğümde yeniden üretmeyiz.
  Başlamış bir akış başarısız olursa bağlantı kapanır; istemci eksik akışı ele almalıdır.
- SSE akışında tamamlanmış `[DONE]` olayı olmadan bağlantının kapanması başarı
  sayılmaz. Hata/bozuk olaylar başarısız sayılır; yeni JSON yanıtı akışa eklenmez.
- 0.2.2: [hızlı iptal ve ayrı süre bütçeleri](docs/request-lifecycle.tr.md). Varsayılan
  bağlantı/ilk çıktı/idle/toplam sınırları 10/60/30/300 saniyedir. Başlamamış
  yanıtta süre aşımı 504; başlamış akışta bağlantı kapanışı olarak bildirilir.
- 0.2.3: [HTTP bağlantı sınırı ve kuyruk sağlık yenilemesi](docs/resource-limits.tr.md).
  `--max-connections 64` varsayılanı, başlık bekleyen bağlantıları da sınırlar.
  Kuyrukta sağlık bilgisi eskidiğinde yeni dispatch yenileme tamamlanana kadar bekler.
- 0.2.5: bağlam aşımı artık genel `Upstream rejected request` değil, OpenAI uyumlu
  `context_length_exceeded` hatasıyla döner (`context_window`, `prompt_tokens`, `overflow_tokens`, öneri).
  Bu tür istemci kaynaklı retler düğüm arızası sayılmaz; `/mesh/status` içinde `rejected`,
  `context_windows` ve `rejections` sayaçları görünür. SSE içindeki hata olayı istemciye iletilir.
  Ayrıntı: [CHANGELOG.md](CHANGELOG.md).
- 0.2.4: [mutlak istemci yükleme sınırları](docs/upload-limits.tr.md). Başlık için
  `--header-timeout 10`, gövde için `--body-timeout 30`; azar azar veri göndermek
  süreyi uzatmaz. Gövde süresi dolarsa model çağrılmadan 408 döner.
- [Gerçek kullanım doğrulaması](docs/workload-validation.tr.md): kod üretimi,
  145–705 token belge girdileri, bağlam aşımı sonrası toparlanma ve dört eşzamanlı
  bağımsız sohbet sınandı. Dar işlevsel testlerdir; genel model kalite puanı değildir.

Yerel düğümlere yeni istek gönderilmeden önce kullanılabilir RAM eşiği kontrol edilir.
Uzak düğümlerin RAM'i bu bilgisayarın RAM ölçümüyle değerlendirilmez.
Otomatik ayarlama, CPUID özellik tespiti, NPU kullanımı, sohbet geçidinde speculative decoding,
KV-cache aktarımı ve katman bölüştürme henüz uygulanmadı.
Yerel n-gram speculative decoding için ayrı bir motor fizibilite deneyi tamamlandı;
bu özellik çalışan geçitte açık değildir ve ağ üzerinden taslak model desteği değildir.
Kanıt ve sonraki adaptör sınırı: [Speculative decoding fizibilitesi](docs/speculative-feasibility.tr.md).
Gerçek hedef model üzerinde greedy token bloğu doğrulama ve KV geri alma çekirdeği
ayrı bir C++ deneyinde çalışıyor: [Native adaptör ve 30 senaryolu test](native/README.tr.md).
Bu çekirdek artık ayrı bir [deneysel loopback oturum API'sine](docs/verifier-protocol.tr.md)
bağlıdır; çalışan sohbet geçidine entegre edilmedi. Ayrı Q2_K ağırlıklarıyla
[bağımsız taslak deneyi](docs/independent-draft.tr.md) üç istemde hedef çıktısını
birebir üretti. RAM sınırı nedeniyle modeller sırayla yüklendi; hızlanma yoktur.
6 Aralık'ta [taslak KV güncellemesi](docs/draft-kv-sync.tr.md) eklendi. İki modelin
bellekte kaldığı koşuda çıktı eşleşti; bağlam hazırlığı 274 yerine 36 token işledi.
Toplam çıkarım henüz yalnızca hedef modelden hızlı değildir.
[Uyarlamalı blok politikası](docs/adaptive-blocks.tr.md) isteğe bağlı eklendi;
gerçek ABBA karşılaştırmasında 12 vaka/192 token referansla eşleşti. Bu kısa
örneklemde sabit politikaya göre toplam süre %8,6 azaldı; normal hedef üretimi
hâlâ daha hızlıdır. Sabit politika varsayılan kalır.
Lemonade'in kendi motorundaki [n-gram sohbet deneyi](docs/lemonade-ngram.tr.md)
24 gerçek yanıtla tamamlandı: tekrarlı istemde %3,9 süre azalması, normal
açıklamada %12,5 artış gözlendi. Genel hızlanma yok; n-gram otomatik açılmaz.

## Güvenlik ve sınırlar

Varsayılan dinleme adresi yalnızca localhost'tur. `LEMONMESH_API_KEY` tanımlanırsa
tüm uçlar Bearer anahtarı ister. Localhost dışına açmak için bu anahtar zorunludur;
ağ üzerinden kullanımda güvenli tünel veya TLS sonlandırma gerekir.
Düğüm anahtarlarını TOML içine yazmayın: `api_key_env` ile ortam değişkeni adı verin.
Üst sunucu anahtarı istemciden alınmaz. Yönlendirmeler takip edilmez.

Prototip Python standart HTTP sunucusunu kullanır; internete açık üretim sunucusu değildir.
İstek gövdesi en fazla 1 MiB; istemci okuma zaman aşımı 30 saniye,
üst sunucu socket zaman aşımı 120 saniyedir (toplam üretim süresi sınırı değildir).
İstemci bağlantı/thread sayısı için global sınır henüz yoktur.

## 0.2.0 — bekleme kuyruğu ve RAM kontrolü

```powershell
python -m lemonmesh serve --config config.local.toml --port 8081 --queue-capacity 8 --queue-timeout 15 --min-free-memory-mib 512
```

Bu değerler varsayılandır. En fazla 8 bekleyen istek tutulur; aktif istekler bu sayıya
dahil değildir. Kuyruk sırası FIFO'dur ve bütün modeller için ortaktır. İlk isteğin
modeli veya RAM koşulu nedeniyle beklemesi, arkasındaki başka model isteklerini de
bekletebilir. Bu sürüm tek cihaz/tek model senaryosuna odaklanır.

Yerel düğümler (`127.0.0.1`, `localhost`, `::1`) için kullanılabilir RAM 512 MiB'nin
altındaysa yeni iş başlatılmaz. RAM toparlanırsa bekleyen istek devam eder; düğüm
kapasitesi de uygun olmalıdır. RAM telemetrisi okunamıyorsa yerel istek bekletilir.
Windows ve Linux RAM ölçümü desteklenir; `--min-free-memory-mib 0` korumayı kapatır.
Bu eşik modelin gelecekteki bellek ihtiyacını tahmin etmez, bellek ayırmaz ve OOM
olmayacağını garanti etmez. Çalışan çıkarımları durdurmaz; yeni iş kabulünü sınırlar.

Kuyruk kontrolü en fazla yaklaşık 100 ms aralıkla uyanır; boşalan kapasite hemen
bildirilir. İstemci TCP bağlantısını kapatırsa bekleyen istek çıkarılır ve modele
gönderilmez. Bu kontrol yalnızca bekleme aşamasındadır; başlamış çıkarım için motor
seviyesinde iptal uygulanmaz. İsteği gönderip TCP yazma yönünü kapatan (half-close)
istemciler iptal edilmiş sayılır; normal HTTP istemcilerinde bağlantıyı açık tutun.

`--queue-capacity 0` veya `--queue-timeout 0` beklemeyi kapatır. Kuyruk süresi sağlık
kontrolü tamamlandıktan sonra başlar; HTTP okuma/çıkarım zaman aşımından ayrıdır.
RAM/kuyruk sınırı, sağlık kontrolünü veya henüz gövdesi okunmakta olan bağlantıları
sınırlamaz. İnternete açık kullanım için global bağlantı sınırı ayrıca gereklidir.

Durum ve sayaçlar:

```powershell
(Invoke-RestMethod http://127.0.0.1:8081/mesh/status).queue | Format-List
```

`depth`, `capacity`, `oldest_wait_seconds`, `available_memory_bytes`, `waiting_reasons`
anlık durumu gösterir. `queued_total`, `admitted_from_queue`, `queue_full`, `timed_out`,
`cancelled`, `memory_deferred` süreç başından beri biriken sayaçlardır.
Zaman aşımı nedenleri `timed_out_memory`, `timed_out_capacity`, `timed_out_fifo` ile ayrılır.
`wait_seconds_total/max` kuyruktan çıkan tüm istekleri (iptal ve zaman aşımı dahil) kapsar.
Başarılı yanıtların `X-LemonMesh-Admission-Ms` başlığı sağlık kontrolü ve kuyrukta
bekleme dahil iş kabul süresini gösterir; model üretim süresini içermez.

5 Aralık 2026 gerçek model kontrolünde üç eşzamanlı istek gönderildi. Gözlenen
en yüksek aktif çıkarım sayısı 1, bekleyen istek sayısı 2 oldu. Üç istek de HTTP 200
ve dolu model yanıtıyla tamamlandı; sonunda kuyruk boştu. İş kabul süreleri geliş
sırasına göre yaklaşık 0,25 ms, 1517 ms ve 3005 ms idi. Bu test toplam throughput
artışı iddiası değil, kapasite sınırı ve sırayla tamamlanma kontrolüdür.
Ham rapor: `artifacts/queue-real-2026-12-05.json`.
Düşük RAM, RAM toparlanması, FIFO, dolu kuyruk, zaman aşımı ve iptal senaryoları
otomatik testlerle doğrulandı; düşük RAM testi makinenin belleğini tüketmek yerine
ölçüm kaynağını taklit eder. Gerçek TCP bağlantısı kapatma da ayrı HTTP testidir.

## Testler

```powershell
python -m unittest discover -s tests -v
```

Testler gerçek yerel HTTP bağlantıları üzerinden sentetik düğümleri kullanır.
Gerçek model performansını veya donanım hızlandırmasını doğrulamaz.

## Gerçek performans ölçümü

Lemonade 13305 ve gerçek model geçidi 8081 üzerinde çalışırken:

```powershell
python -m lemonmesh benchmark --model Qwen3-0.6B-GGUF --rounds 4 --max-tokens 96 --output artifacts/my-baseline.json
```

Çıktı dosyası varsa üzerine yazılmaz; yeni bir dosya adı seçin. Uç adresleri
`--direct-url` ve `--gateway-url` ile değiştirilebilir. Anahtar gerekiyorsa
doğrudan bağlantı `LEMONADE_API_KEY`, geçit bağlantısı `LEMONMESH_API_KEY` kullanır.
Anahtarlar rapora yazılmaz.

Önce her yol için bir ısınma isteği gönderilir ve ölçüm özetinden çıkarılır.
Sonra aynı istem çiftleri sıralı olarak çalıştırılır; çiftlerin sırası
doğrudan/geçit, geçit/doğrudan olarak değiştirilir. Aynı anda yalnızca bir istek
gönderilir. Varsayılan koşu toplam 10 istek içerir.

- İlk metin süresi: isteğin başlamasından ilk boş olmayan içerik veya düşünme
  parçasına kadar geçen süre. HTTP başlığı veya boş rol paketi sayılmaz.
  Bu değer token seviyesinde sunucu içi TTFT ölçümü değildir.
- Toplam süre: isteğin başlamasından SSE `[DONE]` işaretine kadar geçen süre.
- Etkin token/s: sunucunun bildirdiği completion token sayısı / toplam süre.
  Salt decode hızı değildir. Sunucu kullanım bilgisi göndermezse tahmin yapılmaz.
- Hatalar ayrı sayılır; başarısız istekler gecikme medyanına katılmaz.
  Eksik SSE akışı başarılı sayılmaz.
- Rapor ham ölçümleri, token kullanımını, bitiş nedenini, yanıt hash'ini,
  önce/sonra donanım görüntülerini ve medyanları içerir. Yanıt metni saklanmaz.

Önbellek temizlenmez; ikinci istek aynı istemden faydalanabilir. Isıl durum,
arka plan yükü ve sağlık kontrolü süreleri ölçümü etkiler. Sonuçlar tek bilgisayar
ve küçük örneklem içindir; eşleştirilmiş süre farkı izole geçit maliyeti değildir.

### İlk yerel ölçüm — 5 Aralık 2026

Lemonade 2026.50.5, Qwen3-0.6B Q4_0, CPU, 1024 token bağlam.
Her yol için dört ölçüm; tüm yanıtlar 96 token sınırında sonlandı (`length`).

| Medyan | Doğrudan Lemonade | LemonMesh üzerinden |
|---|---:|---:|
| İlk metin | 45,6 ms | 181,8 ms |
| Toplam süre | 1,247 s | 1,421 s |
| Etkin token/s | 76,98 | 67,67 |
| Başarılı istek | 4/4 | 4/4 |

Dört çiftte de yanıt hash'leri eşleşti. Eşleştirilmiş toplam süre farkının medyanı
yaklaşık +190 ms. Bu sonuç hızlanma iddiası değildir; geçit gecikmesini araştırmak
için ilk referanstır. Yerel ham rapor: `artifacts/baseline-2026-12-05.json`.
`artifacts/*.json` raporları depoda yayımlanır (günlükler ve exe'ler hariç); bu koşu başka makine için performans garantisi vermez.

### 0.1.1 — bağlantı hazırlama maliyeti düzeltmesi

Profil incelemesi, her üst sunucu isteğinde `urllib` istemcisinin yeniden oluşturulurken
Windows sertifika deposunu da yeniden okuduğunu gösterdi. Bu, HTTP bağlantılarında
bile örneklerde yaklaşık 30–38 ms sürüyordu. Sağlık kontrolü de aynı yoldan geçiyordu.
TLS bağlamı artık süreç başında bir kez oluşturulup yeniden kullanılıyor.
Her isteğin handler ve opener nesneleri ayrı kalır; bağlantı havuzu eklenmedi.
Sertifika ve hostname doğrulaması açık, yönlendirme takibi kapalı kalır.
Sistem güven deposu değişirse geçidi yeniden başlatın.

Eski ve yeni taşıma davranışı aynı geçitte dönüşümlü çalıştırıldı: her istekte sağlık
kontrolü zorlandı, 64 token üst sınırı kullanıldı, iki ısınma isteği ölçüme dahil edilmedi.
Altı çiftin tamamında yanıtlar eşleşti. İlk metin medyanı eski davranışta 336,8 ms,
yeni davranışta 109,1 ms oldu. Bir çiftte yeni yol daha yavaştı; sistem yükü ve önbellek
etkisi devam ediyor. Ham deney: `artifacts/transport-comparison-2026-12-05.json`.

0.1.1 geçidi yeniden başlatıldıktan sonra normal sağlık önbelleğiyle yapılan,
her yol için altı adet 96 token sınırındaki isteğin sonuçları:

| Medyan | Doğrudan Lemonade | LemonMesh 0.1.1 |
|---|---:|---:|
| İlk metin | 99,4 ms | 67,2 ms |
| Toplam süre | 1,320 s | 1,285 s |
| Etkin token/s | 72,74 | 74,70 |
| Başarılı istek | 6/6 | 6/6 |

Altı yanıt çifti de eşleşti. Geçidin bu örneklemde daha hızlı görünmesi model
hesaplamasını hızlandırdığı anlamına gelmez; önbellek ve zamanlama etkileri ayrıştırılmadı.
İlk dört çiftlik koşuyla bu altı çiftlik koşu aynı anda yapılmadığından aralarındaki fark
tek başına kesin iyileşme oranı olarak kullanılamaz.
Ham rapor: `artifacts/optimized-baseline-2026-12-05.json`.
`GET /health` artık çalışan geçidin sürümünü de gösterir.

## Dosyalar ve büyük varlıklar

Kaynak kod, testler, örnek yapılandırmalar bu tek depoda tutulur.
Büyük model, runtime ve önbellek dosyaları yukarıda açıklanan veri klasöründe tutulur.
Lemonade yapılandırması ve başlatma betiği bu yolları kullanır.
`.gitignore` yerel yapılandırmaları, model klasörlerini ve derleme çıktılarını dışlar.

## Yol haritası

1. Tamamlandı: gerçek Lemonade kurulumu ve küçük modelle JSON/SSE uçtan uca doğrulama.
2. RAM eşiği, sınırlı FIFO kuyruğu ve Lemonade model hazırlığı kontrolü tamamlandı.
   [0.2.1 çekirdek sağlamlaştırması ve kalan sınırlar](docs/core-hardening.tr.md).
   Model başına bellek bütçesi sonraki işlerdir.
3. İlk sıralı ölçüm tamamlandı: ilk metin süresi, etkin token/s, bellek görüntüsü ve hatalar.
   Sonraki adım: geçit gecikmesinin kaynağını incelemek ve daha geniş ölçüm yapmak.
4. Çok cihaz olmadan deney sınırlarını açıkça raporlayan senaryolar.
5. Motor seviyesinde speculative decoding fizibilitesi; KV-cache ve katman bölme
   ayrı araştırma aşamalarıdır. Ağ aktarımı doğrudan zero-copy olarak adlandırılmaz.

Motor fizibilite deneyi (isteğe bağlı; mevcut GGUF ve llama-server yollarını verin):

```powershell
python scripts/speculative-probe.py --server "$env:LEMONMESH_DATA_ROOT\cache\bin\llamacpp\cpu\llama-server.exe" --model "TAM_GGUF_DOSYA_YOLU" --output artifacts/my-speculative-probe.json
```

En az 1 GiB kullanılabilir RAM arar; model indirmez. Deney sırasında mevcut modele
başka istek göndermeyin. Yerel motorun gerçek kabul sayaçlarını kontrol eder; uzak
taslak modeli veya büyük hedef modeli taklit etmez.

Lisans: [MIT](LICENSE).
