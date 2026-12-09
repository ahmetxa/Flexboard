# Grup B Özelliklerini Açma Planı (Gboard 18.6.3)

Bu belge, stok Gboard `18.6.3.1002251336-release-arm64-v8a` (`gboard-apk/`) kod tabanında yer alan ancak yeniden imzalanmış yapılarda (ve/veya Pixel dışı cihazlarda) devre dışı kalan **Grup B** özelliklerinin tamamını kontrollü, doğrulanabilir ve cihaz güvenliğini riske atmayan fazlar hâlinde açmak için hazırlanmış uygulama planıdır.

- **Hedef APK sürümü:** `18.6.3.1002251336-release-arm64-v8a`
- **Aktif dal / taban sürüm:** `dev` (`v2.5.4-dev.1` tabanı, `FlagLocking` + `ResourceIds` düzeltmeleri mevcut)
- **Kapsanan Grup B hedefleri:**
  1. Çevrimdışı Çeviri (`Offline Translate`)
  2. Emoji Kitchen Göz Atma ve Sunucu / Gemma Arama (`Emoji Kitchen Browse`)
  3. Pixel Theme Bundle (`PixelBundleBroadcastReceiver`)
  4. Özel Çıkartma Sekmesi / Pixel Studio (`Custom Sticker Tab`)
  5. Smart Dictation: Speech Enhancement & NGA SmartEdit / Assistant Voice Typing
  6. Writing Tools / Proofread / Yeniden Yazma / Smart Reply v2 (**Hat 6A:** Sunucu Tabanlı v2, **Hat 6B:** Cihaz İçi AICore / SAPI)

---

## Değişmez Mühendislik Kuralları

Bu projedeki önceki arıza ve dersler (`AGENTS.md`, `docs/phenotype-flags.md`, `docs/development.md`) gereği her faz aşağıdaki kurallara kesin olarak uymak zorundadır:

1. **Her yeni yama `default = false` (opt-in) başlar:** Hiçbir yeni Grup B yaması cihazda doğrulanmadan varsayılan açık (`default = true`) yapılmaz. Test sırasında **`+Crash reporter (debug)`** daima seçilir.
2. **Her değiştirilen veya güvenilen Phenotype bayrağı kilitlenir:** Play Services arka plan senkronizasyonu veya diskteki eski `flag_value.xml` dosyasının `DEFAULT` (`Loet;->a`) katmanını ezmesini önlemek için tüm bayraklar `lockPhenotypeFlags(...)` (`FlagLocking.kt` / `LockedFlags.java`, `Lodo;->q`) ile kilitlenir.
3. **Her yeni opt-in yama kendi gate hatlarına sahip olur:** Yeni bir `default = false` yama eklendiğinde `tools/gate` içine kendisine ait `driver`, `verify` ve `--differs-from` (`emits`) hatları eklenir; tüm yeni pinler `tools/apk/preflight.py` dosyasına eklenir ve `README.md` içinde eşleşen `## <Patch Name>` başlığı yazılır. `patches-list.json` ve `README.md` içindeki `PATCHES_START`..`PATCHES_END` bloğu asla elle düzenlenmez.
4. **Statik doğrulama ≠ cihaz doğrulaması:** `tools/gate`, `:driver:run`, `verify.py` ve `patched.py` yalnızca yamaların doğru derlenip geçerli DEX ürettiğini kanıtlar; ART sınıf yükleme reddi ve gerçek çalışma davranışı için her fazın sonunda gerçek cihaz + `adb logcat` doğrulaması zorunludur.
5. **Dış sistem sınırlarına karşı dürüstlük (Feasibility kuralı):** Flexboard, Gboard APK içindeki bayrakları, `Build.*` / `PackageManager.hasSystemFeature` kapılarını ve `config_*` yardımcı değerlerini kaldırabilir/sağlayabilir; ancak harici Google sistem uygulamalarının (`com.google.android.aicore`, `com.google.android.apps.pixel.creativeassistant`, `com.google.android.apps.pixel.customizationbundle`, Google sunucu imza/kota doğrulamaları) Binder UID/imza kontrollerini veya cihazda kurulu olmayan sistem APK'larını aşamaz. Böyle bir dış duvarla karşılaşıldığında yama zorlanmaz, temiz biçimde **NO-GO / Dış Bağımlılık Engeli** olarak kayda geçirilip izole edilir.

---

## Çalışma Mimarisi: Hibrit Model (Fazlar Arası Temiz Sohbet + Faz İçi Alt-Ajanlar)

Bağlam penceresinin (context window) DEX analizleri, Gradle/CI çıktıları ve ADB logcat dökümleri nedeniyle şişmesini önlemek için **Hibrit Orkestrasyon** uygulanır:

- **Fazlar Arası (Temiz Sohbet Penceresi + Devir Teslim Promptu):**
  - Her faz kendi sınırları içinde tamamlanır, commit edilir, aşağıdaki **Canlı Faz Durum Tablosu** güncellenir ve sohbet sonunda kullanıcıya kopyala-yapıştır hazır **Devir Teslim Promptu** üretilir.
  - Sonraki faz yeni, temiz bir sohbet penceresinde yalnızca bu belgeyi ve devir teslim promptunu okuyarak başlar.
- **Faz İçi (Koordinatör & Denetçi + Uzmanlaşmış Alt-Ajanlar):**
  - Ana oturum **Koordinatör & Denetçi** rolünde kalır; yoğun arama/kodlama/doğrulama işlerini kapsamı net alt-ajanlara (`invoke_subagent`) devreder:
    1. **DEX Araştırma Ajanı (`research`):** Sadece okuma yetkisiyle `gboard-apk` ve repo içinde sınıfları/çağrı zincirlerini inceler; koordinatöre ham smali yığını değil, kısa bir **bağlama (binding) ve bayrak tablosu** döndürür.
    2. **Uygulama Ajanı (`self` veya alt uygulama birimi):** Yama Kotlin dosyasını, gerekirse `extensions/` Java kodunu, `:patches-check` birim testlerini, `tools/apk/preflight.py` pinlerini, `tools/gate` opt-in hatlarını ve `README.md` bölümünü yazar.
    3. **Doğrulama & Denetim Ajanı:** `tools/gate`, CI `.mpp` indirme (`gh run download --repo ahmetxa/Flexboard`), `:driver:run`, `tools/apk/verify.py` ve `tools/apk/patched.py --stock gboard-apk` komutlarını çalıştırıp üretilen DEX'in boş olmadığını ve ART kurallarına uyduğunu doğrular.

```mermaid
flowchart LR
    K["Koordinatör ve Denetçi"] --> A1["1. DEX Araştırma Ajanı (Salt Okunur)"]
    A1 --> K
    K --> A2["2. Uygulama Ajanı (Kod + Test + Pin)"]
    A2 --> K
    K --> A3["3. Doğrulama Ajanı (tools/gate + driver + verify)"]
    A3 --> K
    K --> C["4. Cihaz Testi ve ADB Logcat (Go/No-Go)"]
    C --> D["5. Durum Tablosunu Güncelle ve Commit At"]
    D --> H["6. Devir Teslim Promptunu Üret"]
    H --> N["Yeni Temiz Sohbet Penceresi (Sonraki Faz)"]
```

---

## Faz Durum Tablosu

> Her faz tamamlandığında (veya engellendiğinde) koordinatör bu tabloyu günceller. Yeni sohbetteki koordinatör ilk iş olarak bu tabloyu okur.

| Faz | Hedef | Durum | Commit / Sürüm | Cihaz Kararı (Go/No-Go) | Notlar |
|---|---|---|---|---|---|
| **Faz 0** | Tipli Phenotype Bayrak Motoru + Cihaz Yetkinlik Taraması | `TAMAMLANDI` | `b0dde7a` (`c66f535` + `b0dde7a`) | `MATRİS TOPLANDI` | `PhenotypeFlags.kt` (`forceBooleanFlags` a/m, `forceLongFlags`, `forceStringFlags`), `PhenotypeFlagsTests.kt` (227 JVM check), `tools/adb_probe_group_b.py` eklendi. CI `.mpp` (`46974723999`) ile `tools/gate` 17/17 PASS (0 SKIP). **ADB Matrisi (`dc27e5d0` — Xiaomi `2304FPN6DC` / `ishtar`, Android 17 / SDK 37):** `com.google.android.aicore=False`, `com.google.android.tts=False`, `com.google.android.as=False`, `com.google.android.apps.pixel.creativeassistant=False`, `com.google.android.apps.pixel.customizationbundle=False`, `PIXEL_2024_EXPERIENCE=False`, `PIXEL_2025_EXPERIENCE=False`; sistem `translation` servisi (`dumpsys translation`) yok; stok Gboard `18.6.3.1002251336-release-arm64-v8a` kurulu. |
| **Faz 1** | Çevrimdışı Çeviri (`Offline Translate`) | `TAMAMLANDI (Opt-in Kalır)` | `bf2a8f6` | `KISMİ GO (Çökme Yok; ROM'da TranslationService Yok)` | DEX doğrulandı (`Lkfp;->B` unshared `v1`, okuyucu `Lkfp;->fw`, ikincil kapı yok, `config_translate` kilitli). CI `.mpp` (`47067136867`) ile `tools/gate` 20/20 PASS (0 SKIP) + `patched.py` doğrulandı. **Cihaz Testi (`Xiaomi 2304FPN6DC`, `+Offline Translate` + `+Crash reporter (debug)`):** `install-multiple` (`split_config.xxxhdpi` yeniden adlandırılıp imzalandı) ile klon IME çalıştırıldı; soğuk başlangıç, Çeviri çubuğu açılışı, `PrivacyTerm` onayı ve girdi yazımı 0 çökme / 0 ART hatası ile geçti. `dumpsys`: `offline_translate=true`, `config_translate=true`, `ITranslateUiExtension` (`kfp`) aktif ve `[SystemTranslateProvider]` örneklendi (`translate capabilities: null`). ROM'da sistem `translation` servisi/`com.google.android.as` olmadığı için çevrimiçi `Lkdy;` yoluna temiz düşüş yaptı; yerel dil paketi çevirisi bu cihazda test edilemediği için `default = false` kalır. |
| **Faz 2** | Emoji Kitchen Göz Atma & Arama (2A Sunucu / 2B SCAM-Gemma) | `TAMAMLANDI (2A GO / 2B NO-GO; Opt-in Kalır)` | `71659d5` (`146c7d0` + `71659d5`) | `KISMİ GO (Hat 2A Browse & Tenor Karışım Çalışıyor; Metin Arama & Hat 2B MDD/AICore Engelli)` | **DEX & Sınırlar:** `enable_emoji_kitchen_browse` 18.6.3'te yok; `IEmojiKitchenBrowseExtension` (`Ljap;`) zaten kayıtlı (`Ljba;->a=""` `Lqas;`'da tüm dilleri açar, kilitlendi). `Ljba;->b` (`"en"`) ve `Liuh;->r` (`"-"`) `Lqvc;` ile okunduğu için `"*"` yapıldı; paylaşımlı `Loaq;->f`, `Liuh;->p`, `Liuh;->s` ve `Liuh;->r` `isolating` ile açılıp kilitlendi. `Lnlv;->b` (`emoji_kitchen_mdd_data_file_group`) stokta boş `Ltkw;->a` olduğundan `Lnkp;`, `Lnkt;` (`TenorContentFetcher`) yoluna düşüyor: `Lnkt;->i()` (`false`) `Lniy;->g(Lnkj;Lnmw;)` üzerinden Browse ızgara düğmesini (`Lnoe;->a`) gizliyor ve `Lnkt;->f()` hatası `EmojiKitchenBrowseKeyboard;->D` içine boş `Lwim;` gönderip emoji seçici çubuğunu boşaltıyordu; yama ikisini de güvenli biçimde aşıyor (`Lniy;->g` -> `Lnmw;->b`; `D` -> `isEmpty()` ise `Lnxm;->b` atlanır). **Hat 2B NO-GO:** `Liuw;->c` (`Lhac(2)`), `Ljbp;->c` (`Lhac(4)`) boş proto ve `Lfkg;` cihazda olmayan `com.google.android.aicore`'a bağlı (`aicore=False`). **Gate & Denetim:** CI `.mpp` (`47639121163`) ile `tools/gate` **23/23 PASS (0 SKIP)** (`preflight`, `+emoji-browse` `driver`/`verify`/`emits`) + `patched.py` doğrulandı. **Cihaz Testi (`Xiaomi 2304FPN6DC`, WhatsApp self-chat, `tr-TR`, `+Emoji Kitchen Browse` + `+Crash reporter (debug)`):** 0 çökme / 0 ART hatası; `dumpsys` içinde `IEmojiKitchenBrowseExtension` (`jap@1b4c989`) örneklendi, `Emoji Atölyesi` şeridinde Browse ızgara düğmesi göründü, `Göz atın` (`EmojiKitchenBrowseKeyboard`) açıldı, `Emoji seçin` tam emoji çubuğunu gösterdi ve `🥰` + `😭` seçimi canlı Tenor ikili karışım çıkartmasını getirdi; `cat` metin araması (`EmojiKitchenBrowseSearchKeyboard`) MDD DB olmadığı için çökmeden `"Bu arama için sonuç yok"` gösterdi (`default = false` kalır). |
| **Faz 3** | Pixel Theme Bundle (`PixelBundleBroadcastReceiver`) | `TAMAMLANDI (Opt-in Kalır)` | `9a19b70` (`b496b68` + `9a19b70`) | `KISMİ GO (Receiver & Tema Yedekleme/Geri Yükleme Çalışıyor; Harici customizationbundle APK Yok)` | **DEX & Manifest:** `PixelBundleBroadcastReceiver->onReceive` (`accessFlags = 0x11` `PUBLIC \| FINAL`, `regs=10`, `tries=0`) içindeki `SDK_INT >= 36` (`if-lt`) ve `Build.MANUFACTURER == "Google"` (`if-eqz`) dalları `PixelThemeBundlePatch.kt` (`default = false`) ile `nop`landı; `Intent.getAction() == null` koruması, `AndroidManifest.xml` içindeki `signature\|knownSigner` (`0x8000002`, `knownCerts="@0x7f030084"`) izni (`dev.jz6.com.google.android.inputmethod.latin.pixelbundle.RECEIVER`) ve dış `customizationbundle` gRPC çağrısı (`Lqli;`/`Lmgw;->Q`) dokunulmadı. **Gate & Denetim:** CI `.mpp` (`47923821498`) ile `tools/gate` **26/26 PASS (0 SKIP)** (`preflight` 446/446, `+pixel-bundle` `driver`/`verify`/`emits`, `resources`) + `patched.py` (2 `nop` ekleme / 2 dal çıkarma) doğrulandı. **Cihaz Testi (`Xiaomi 2304FPN6DC`, `dc27e5d0`, Android 17 / SDK 37, `customizationbundle=False`, `+Pixel Theme Bundle` + `+Crash reporter (debug)`):** 0 çökme / 0 ART hatası. Stok Gboard (`Xiaomi`) `THEME_ADDED` yayınını `onReceive():22 Rejected the broadcast.` ile reddederken klon pakette UID 2000 (`su 2000`) izin kapısı tarafından engellendi; `uid=0` testlerinde `THEME_ADDED` `additional_keyboard_theme` (`assets:theme_package_metadata_color_black.binarypb`) tercihini `dev.jz6.com.google.android.inputmethod.latin_private.xml` içinde `pixel_bundle_backup_theme` altına taşıyıp temizledi, `THEME_REMOVED` geri yükleyip yedeği sildi, `UNKNOWN_TEST` `onReceive():30 Unknown action` döndü ve `null` aksiyon `onReceive():22 Rejected the broadcast. action:null` ile reddedildi (`default = false` kalır). |
| **Faz 4** | Özel Çıkartma Sekmesi / Pixel Studio (`Custom Sticker Tab`) | `TAMAMLANDI (Opt-in Kalır)` | `7d3b346` (`f0c77ad` + `7d3b346`) | `KISMİ GO (Sekme & Özel çıkartmalar UI + Gemini Eylemi Çalışıyor; Harici creativeassistant APK Yok)` | **DEX & Bulgular:** `Livh;->b` (`enable_custom_sticker_tab`) `Livh;->d` ile `v1=0` yazmacını paylaştığı için `isolating` ile açılıp kilitlendi; `Livh;->c` (`custom_sticker_tab_locales`, `""` -> `Lqat;->a` tüm diller) kilitlendi; `Lgux;->a` (`enabled_expression_keyboard_types`, `Lgva;->a` / `ExpressionCorpusManager`) içine `custom_sticker` eklendi; `Liuz;->getModuleDef` içindeki `Lhxe;(12)` `Lmlb;->y(Lmjw;)Z` (yalnızca `VK_OVER_STYLUS` hariç `true`) olarak doğrulandı, ancak `Lmtd;->d` (`AdultAccount`) yeniden imzalı yapılarda `AccountsStatusCheckerModule` (`Lmto;`) GMS `GoogleAuth.API` `DEVELOPER_ERROR` hatasıyla silindiği için `Liuz;->getModuleDef` içinde `Lpdf;->b` (`IMS_UserUnlocked`, `Lqaq;->h` -> `Lwim;->o` tekilleştirir) ile değiştirildi; `Liwz;->a` içindeki `hide_custom_sticker_tab` (`Livb;`) ve `com.google.android.apps.pixel.creativeassistant` paket/`stub` kapıları atlandı (`CustomStickerTabPatch.kt`, `default = false`). **Gate & Denetim:** CI `.mpp` (`48019605071`) ile `tools/gate` **29/29 PASS (0 SKIP)** (`preflight`, `+custom-sticker` `driver`/`verify`/`emits`, `resources`) + `patched.py` (`Livh`, `Lgux`, `Liuz`, `Liwz`, `Lodo`) doğrulandı. **Cihaz Testi (`Xiaomi 2304FPN6DC`, `dc27e5d0`, WhatsApp self-chat, `tr-TR`, `creativeassistant=False`, `+Custom Sticker Tab` + `+Crash reporter (debug)`):** 0 çökme / 0 ART hatası; `dumpsys` içinde `ModuleInitListener-iwl` (`iuy`) `areAllComponentsReady=true, isModuleAvailable=true` ve `ExpressionCorpusManager` `available`/`enabled` listesinde `keyboardType=custom_sticker` göründü; alt gezinme çubuğunda yıldızlı çıkartma sekmesine dokununca `CustomStickerTabKeyboard` (`Özel çıkartmalar`) açıldı, `MythweaverService` yokluğunda (`state=Failed(cause=null)`) yerel Room deposuna temiz düşüş yaptı ve `Gemini'da resim oluşturmayı deneyin` (`CustomStickerTabBodyController.clickOpenGeminiButton():163`) Gemini uygulamasını çökmesiz açtı (`default = false` kalır). |
| **Faz 5** | Smart Dictation (5A Speech Enhancement / 5B NGA SmartEdit) | `TAMAMLANDI (5A Opt-in Kalır / 5B NO-GO)` | `562ab60` (`1872322` + `2363e10` + `562ab60`) | `KISMİ GO (Hat 5A Smart Dictation + S3 & AVT Ayarları Çalışıyor; Speech Enhancement TTS/AICore Gerektirir; Hat 5B NO-GO)` | **Hat 5A DEX & Uygulama (`SmartDictationPatch.kt`, `default = false`):** 18.6.3'te Smart Dictation süreç içi (`Liml;` -> `Lsll;` -> `Lsmz;`/`Lsva;`) çalışır, Google App IPC gerektirmez. `enable_nga` (`Liix;->a`), `enable_advanced_features_in_consolidated_sd_stack` (`Lsbr;->R`), `enable_s3_as_fallback_in_smart_dictation` (`Lsbr;->M`), `disable_advanced_features_in_smart_dictation` (`Lsbr;->O`, eksik `dictation_feature_split`/`libdictation_jni.so` `Lsmi;->a()` ve `Lsdx;` MDD kapılarını `Leqh;->H/I/J` ile atlar), `support_sd_on_all_imes` (`Lsbr;->U`) ve `enable_speech_enhancement_for_multilang_users` (`Lsbr;->q`) `isolating` ile açılıp kilitlendi; `asr_enhancement_policy` (`Lsbr;->i`, `Luxo;->a.e` + `int-to-long`) `const-wide/16 v3, 0x1` (`FALLBACK_ON_LOW_CONFIDENCE`) yapılarak kilitlendi; `Lvbx;->e()Lsxh;` içindeki `Lrhf;(ctx, 15)` (`PIXEL_2025_EXPERIENCE`) kapısı aşılırken `com.google.android.tts` (`Lsbr;->u`) ve `com.google.android.aicore` (`Lsbr;->v`) kontrolleri korundu (`Lsbr;->r/s` ve `0x7f14092e` 18.6.3'te `Lezt;->d` PC 167 tarafından koşulsuz gizlenip ölü olduğundan açılmadı). **Altyapı Düzeltmesi (`FlagLocking.kt`):** `VoiceSettingsFragment` XML'i `Lodl;->n` -> `Lodo;->n(Object, isLazyXml=true)` üzerinden stok `=false` varsayılanını yeniden kaydetmeye kalktığında fırlayan `IllegalStateException("Resetting default value is disallowed")` çökmesini önlemek için `Lodo;->n` kilitli bayraklarda XML/kod sırasından bağımsız korundu (`2363e10` + `562ab60`). **Hat 5B NO-GO (`Lomz;`, `Lsbr;->j`):** `Likz;->c/d` içinde `Lhql;` (Writing Tools / AICore `Lhqj;`) olmadan `NgaInputManager.genAiVoiceEditManager` (`Likp;`) `null` kalıp `Likr;->run()` tamamen no-op oluyor; kural dışı SmartEdit `staging-gboard-imagen-pa.sandbox.googleapis.com` (`Licw;`) sunucusuna boş `Lomz;->s` ile gidiyor ve `Lgzv;->run()` yalnızca `"en"` destekliyor. **Gate & Denetim:** CI `.mpp` (`48133889585`) ile `tools/gate` **32/32 PASS (0 SKIP)** (`preflight`, `+smart-dictation` `driver`/`verify`/`emits`, `resources`) + `patched.py` (`Lvbx;->e`, `Liix;-><clinit>`, `Lsbr;-><clinit>`, `Lodo;->n`, `LockedFlags`) doğrulandı. **Cihaz Testi (`Xiaomi 2304FPN6DC`, `dc27e5d0`, `tr-TR`, `tts=False`, `aicore=False`, `PIXEL_*_EXPERIENCE=False`, `+Smart Dictation +Crash reporter (debug)`):** `Lodo;->n` düzeltmesi sonrası 0 çökme / 0 ART hatası; klavye açılışında `NgaExtension` (`ijx@ecc8c9f`) & `NgaVoiceInputHandler` (`ikb@3fe1ae0`) etkinleşti (`NgaState{connected=true, dictationEligible=true}`), `EligibilityChecker` S3'e düştü (`SBG path failed. Reason: 28. Trying S3 path. [SD]`, `Setting chosen ASR provider to: 5 [SD]`, `Dictation is enabled. workprofile=false [SD]`, `Handshake done; eligibility: 1 locale_config_eligibility: {tr-TR=1} [SDG]`), araç çubuğunda yıldızlı Asistan mikrofonu göründü; `Standard` modda Voice Settings `avt available = true [SDG]` ile `Advanced features` (`0x7f14092b`) ve `Add punctuation` (`0x7f14092c`) anahtarlarını gösterdi, mikrofona dokununca Asistan Sesli Yazma UI'ı (`"Mikrofon sizde"`, 4 renkli halka, `"Ara"` çipi) açılıp `S3AsrClient` / `S3AsrConnectionImpl` üzerinden 16kHz sesi `speechs3proto2-pa.googleapis.com`'a akıtıp temiz kapandı (`#onRecognitionCompleted`, `#onConnectionClosed`); `Lvbx;->e()` `PIXEL_2025_EXPERIENCE` kapısını geçip `Speech enhancement is disabled because com.google.android.tts package not found [SD]` ile güvenle durdu (`default = false` kalır). |
| **Faz 6** | Writing Tools / Proofread (6A Sunucu v2 / 6B AICore SAPI) | `TAMAMLANDI (6A Opt-in Kalır / 6B NO-GO)` | `6aa851c` | `KISMİ GO (Hat 6A Yeniden Yazma Stilleri — Farklı yaz / Profesyonel — Canlı Çalışıyor; Proofread NOT_FOUND, v2 Açık Komut Yanıt Biçimi Uyumsuz; Hat 6B AICore Nedeniyle NO-GO)` | **Hat 6A DEX & Uygulama (`WritingToolsPatch.kt`, `default = false`):** `Lolr;->a` (`enable_writing_tools_v2`, `Lodl;->m` -> `Lodl;->a` `0x1`, izole gerekmez), `Lhqr;->a` (`writing_helper`), `Lhqr;->t` (`writing_tools`), `Lhqr;->u` (`writing_tools_enable_stable_entrance`), `Lhqr;->M` (`enable_writing_tools_for_minors` — `Lhky;->a()` içinde GMS `GoogleAuth.API`/`Lmtd;->b` engelini aşar) ve `Lpmi;->n` (`enable_writing_tools_v2_on_toolbar`) `isolating` ile açılıp kilitlendi; `Lhqr;->b` (`writing_helper_supported_language_tags`, stok `"en-US"`) `"*"` yapıldı (`Lqas`/`Lqvc` tüm diller); `Lolr;->j` (`writing_tools_v2_backend_type = 1L` `GBOARD_SERVER`), `Lhqr;->c` (`config_proofread`), `Lolr;->X` (`writing_tools_v2_enable_prompt_download = false`, `Lolm;->a` gömülü `ModularPromptTemplates` / `prompt_templates_android_jni` kullanır), `Lhhg;->a` (`writing_tools_enable_hybrid = false`, `Lhhf;` `HybridGenAi` yüklenmesini önler), `Lolr;->q` ve `Lolr;->ai` stok değerlerinde kilitlendi. `Lhhg;->a=false` ve `Lipl;->a=false` iken `Lojs;->d` ve `Lglp;->am` doğrudan `Lojq;` (`GenAiGrpcClient` -> `staging-gboard-imagen-pa.sandbox.googleapis.com`, `google.internal.gboard.imagen.v1.ImagenService`, yalnızca `X-Goog-Api-Key`) yoluna yönlenir. **Hat 6B NO-GO (`Lipl;`):** `v2.3.0-dev.0` açılış çökmesinin gerçek kök nedeni doğrulandı: eski `f0479c6` ileri yönlü yazmaç paylaşımını denetlemeden `Lipl;-><clinit>()` PC 2'deki `const/4 v1, #0` yazmacını yerinde `0x1` yapınca PC 164'teki `aput-object v0, v2, v1` (`Lodi[1]`) `ArrayIndexOutOfBoundsException` -> `ExceptionInInitializerError` fırlatmıştı; `Lipl;->k`/`l == ""` ise `Lios;->b("")` + `Lipc;->apply` içinde tüm sürümlere izinli (kısıtsız) davranır. Ancak `Lipl;->a`/`n` altındaki tüm motorlar (`Lipv;`, `Liqb;`, `Lipe;`, `Lipg;`, `Lojy;`) %100 harici `com.google.android.aicore` (`Lenm;` / `AiCoreMultiUserService` / `AiCoreService`, `versionCode >= 193575`) bağımlıdır ve yerel TFLite/MDD yedeği yoktur (`aicore=False` cihazda `Lzfm(-101)` `SAPI_AICORE_INCOMPATIBLE` ile sessizce durur), bu nedenle Hat 6B NO-GO olarak kapatıldı. **Gate & Denetim:** CI `.mpp` (`48155832619`) ile `tools/gate` **35/35 PASS (0 SKIP)** (`preflight`, `+writing-tools` `driver`/`verify`/`emits`, `resources`) + `patched.py` (`Lolr`, `Lhqr`, `Lpmi`, `Lodo`) doğrulandı. **Cihaz Testi (`Xiaomi 2304FPN6DC`, `dc27e5d0`, `tr-TR`, `aicore=False`, `+Writing Tools +Crash reporter (debug)`):** 0 çökme / 0 ART hatası; `dumpsys` içinde `JarvisExtension` (`hjy@c7a3caa`), `IJarvisPromptExtension` (`htm@bd78f5b`), `JarvisAccessPointProviderModule` (`hpf@246e8e3`) aktif ve `pref_key_jarvis_eligible="true"`; araç çubuğu taşma menüsünde `Yazma Araçları` göründü ve `JarvisKeyboard` açıldı. İngilizce (`"I has went to the store yesterday."`) ve Türkçe (`"Yarin toplantiya biraz gec kalacagim kusura bakmayin."`) metinlerde `Farklı yaz` ve `Profesyonel` (`ImagenService/TextStylization`, `composer_stylization_base`) sunucudan canlı çalıştı (`"I went to the store yesterday."`, `"Yarın toplantıya biraz geç kalacağım, kusura bakmayın."`, `Bunu kullan` + `Geri al` çipi doğrulandı); `Gözden geçir` (`ProofRead`, `202406101250_prod_sd_config`) sunucudan `NOT_FOUND: Requested entity was not found` döndü, `Düzenlemenizi açıklayın` (`JarvisPromptKeyboard`) `prompter warm-up succeeded` (şablon `v3`) sonrası sunucu yanıtını `ConversationalRewritePrompterImpl.getInstructionClassesFromAiResponse():468` aşamasında ayrıştıramadı (`"Öneriler yüklenemedi"`, çökme yok); `default = false` kalır. |
| **Faz 7** | Konsolidasyon, Gate Genişletme, Dokümantasyon ve Pre-Release | `TAMAMLANDI (Pre-Release Onayına Hazır)` | `2ed35f1` (`394204e` + `2ed35f1`, hedef `v2.5.4-dev.2`) | `KONSOLİDE EDİLDİ (6 Opt-in Yama Kalır / 2B, 5B, 6B NO-GO; Gate 35/35 PASS)` | **Konsolidasyon:** Faz 1–6 opt-in yamalarının (`Offline Translate`, `Emoji Kitchen Browse`, `Pixel Theme Bundle`, `Custom Sticker Tab`, `Smart Dictation`, `Writing Tools`) `default = false` durumları korundu; ölü deney yok. `OfflineTranslatePatch.kt` KDoc'u Faz 1 cihaz doğrulamasına göre güncellendi, `PixelThemeBundlePatch.kt` ve `README.md` içindeki klon receiver izni `dev.jz6.com.google.android.inputmethod.latin.pixelbundle.RECEIVER` olarak düzeltildi, `WritingToolsPatch.kt` ve `README.md` (`## Hidden features`, `## Writing Tools`) Faz 6 canlı sonuçlarını (Rewrite styles canlı çalışıyor; Proofread `NOT_FOUND`, açık komut ayrıştırma uyumsuz) yansıtacak şekilde netleştirildi; `tools/gate` yorumu güncellendi ve `.gitignore` içine yerel `*.apks` / `platform-tools/` eklendi. **Kalıcı Referans (`docs/phenotype-flags.md`):** Faz 1–6 tam sonuç tablosu, `PhenotypeFlags.kt` + `FlagLocking` (`Lodo;->q` + `Lodo;->n`) özeti ve `v2.3.0-dev.0` (`f0479c6`) çökmesinin gerçek kök nedeni (`Lipl;-><clinit>()` PC 2 -> PC 164 `aput-object` ileri yazmaç paylaşımı + `Lios;->b("")` kısıtsız sürüm davranışı) eklendi. **Gate & Pre-Release Hazırlığı:** Tüm 7 `default = false` yama (`Crash reporter (debug)` + 6 Grup B opt-in) `tools/gate` (`driver`, `verify`, `emits`) ve `README.md` başlıklarıyla eşleştirildi; CI `.mpp` (`48394304362`) ile `tools/gate` **35/35 PASS / 0 SKIP** geçti. `tools/bump 2.5.4-dev.2` kullanıcı onayıyla kesilmeye hazır. |

---

## Detaylı Faz Planı (Faz 0 → Faz 7)

### Faz 0: Ortak Altyapı — Tipli Phenotype Bayrak Motoru ve Cihaz Yetkinlik Taraması

- **Amaç:** Grup B özelliklerinin çoğu yalnızca tek bir boolean bayrakla değil, yanında gelen `long` (arka uç seçici, sürüm kodu, kapasite) ve `String` (dil/locale izin listeleri, model URL'leri, izinli sürüm listesi) bayraklarıyla birlikte çalışır. Bu faz, ortak altyapıyı kurar ve hedef telefonun harici sistem yeteneklerini (AICore, TTS, Pixel Studio vb.) tespit eder.
- **Mevcut Durum (`PhenotypeFlags.kt`):** Şu anda yalnızca `Lodl;->a(Ljava/lang/String;Z)Lodi;` ve ayrı dosya içi `flagHolderClinit` (`Lodl;->c(Ljava/lang/String;J)Lodi;`) yardımcıları mevcuttur. `Lolr;->a` (`enable_writing_tools_v2`) gibi bazı boolean bayraklar ise `Lodl;->m(Ljava/lang/String;Z)Lodi;` ile tanımlanmıştır.
- **Yapılacaklar:**
  1. `patches/src/main/kotlin/dev/jz6/flexboard/patches/shared/PhenotypeFlags.kt` içinde mevcut `forceFlagsOn(...)` sözleşmesini bozmadan tipli yardımcılar ekle:
     - Boolean desteği: hem `Lodl;->a(Ljava/lang/String;Z)Lodi;` hem `Lodl;->m(Ljava/lang/String;Z)Lodi;` fabrikalarını destekleyen, `true` veya `false` yazabilen ve ortak yazmaç (register) izolasyonunu (`isolating`) koruyan yapı.
     - `forceLongFlags(...)` (`Lodl;->c(Ljava/lang/String;J)Lodi;`): `CONST_WIDE` genişlik, önceki yazma/sonraki okuma ve dallanma (CFG) kontrolleriyle güvenli literal değişimi (`RamblerPatch.kt` ve `HapticPrimitivesPatch.kt` içindeki mevcut kanıtlanmış mantık genelleştirilir, ancak Faz 0'da çalışan mevcut yamalar gereksiz yere riske atılmaz).
     - `forceStringFlags(...)` (`Lodl;->e(Ljava/lang/String;Ljava/lang/String;)Lodi;`): `const-string` ile verilen varsayılan string'i güvenli biçimde değiştiren, ortak yazmaç paylaşılıyorsa çağrı öncesi izole `const-string` ekleyen ve sonrasını koruyan yardımcı.
     - Üç yardımcının tamamı değiştirdiği bayrakları otomatik olarak `lockPhenotypeFlags(...)` (`FlagLocking.kt`) içine kaydeder.
  2. `patches-check/` altında yeni tipli yardımcılar (özellikle ortak yazmaç izolasyonu, yanlış fabrika reddi ve `Lodl;->m` / `Lodl;->e` senaryoları) için sahte DEX/metot testleri yaz.
  3. Salt okunur bir cihaz yetkinlik kontrol aracı (`tools/adb_probe_group_b.py` veya muadili) hazırla ve bağlı telefonda çalıştır:
     - `Build.VERSION.SDK_INT`, üretici/model
     - `com.google.android.aicore` (kurulu mu, `versionCode >= 296390` mı?)
     - `com.google.android.tts` (kurulu mu, `versionCode >= 210576393` mı?)
     - `com.google.android.as` (`TranslationManager` sağlayıcısı durumu)
     - `com.google.android.apps.pixel.creativeassistant` (kurulu mu, `versionName` `"stub"` içeriyor mu?)
     - `com.google.android.apps.pixel.customizationbundle` (kurulu mu?)
     - `pm list features` içinde `PIXEL_2024_EXPERIENCE` / `PIXEL_2025_EXPERIENCE` varlığı
- **Doğrulama:** `tools/gate` (`compile`, `extension`, `patch helpers`, `unit tests`, `delegates`, `constants`, `dex pins`, `emission lint`, `preflight`, `resources`) + ADB prob çıktısının `Faz Durum Tablosu` notlarına kaydedilmesi.
- **Bitiş Kriteri:** Tüm JVM testleri ve `tools/gate` yeşil; cihazdaki harici APK/özellik matrisi net biçimde belgelenmiş ve Faz 0 commit'i atılmış.

---

### Faz 1: Çevrimdışı Çeviri (`Offline Translate`) — İlk Dikey Dilim

- **Doğrulanmış DEX Bulguları (`gboard-apk` 18.6.3):**
  - Bayrak: `Lkfp;->B:Lodi;` (`offline_translate`, `Lodl;->a`, varsayılan `false`).
  - Tek çalışma zamanı okuyucusu: `Lkfp;->fw(Loyq;Landroid/view/inputmethod/EditorInfo;ZLjava/util/Map;Loax;)Z`.
  - Mantık: `SDK_INT >= 31` ve `Lkfp;->B == true` ise `Lkeb(new SystemTranslateProvider(context), onlineProvider)` oluşturulur; `SystemTranslateProvider` Android sistemindeki `context.getSystemService("translation")` (`android.view.translation.TranslationManager`) servisini kullanır.
- **Tarihsel Ders:** `v2.3.0`'da bu bayrak tek başına açılmış ancak yalnızca ağ kapalıyken çeviri çubuğuna bakılıp sonuç alınamadığı için (`docs/phenotype-flags.md`) kaldırılmıştı; nedeni ise `FlagLocking` öncesi Play Services'in değeri geri ezebilmesi ve cihazda `TranslationManager` dil paketlerinin olup olmadığının `logcat` ile doğrulanmamış olmasıdır.
- **Yapılacaklar:**
  1. Yeni `default = false` yama oluştur: `Offline Translate` (`patches/.../features/translate/OfflineTranslatePatch.kt`).
  2. `offline_translate` bayrağını aç (`forceFlagsOn("offline_translate")` — `Lkfp;-><clinit>` yazmaç paylaşımı varsa `isolating` kontrol edilir) ve `lockPhenotypeFlags` ile kilitle.
  3. `SystemTranslateProvider` veya `Lkfp` tarafında paket/dil listesi engelleyici ikincil bir kapı olup olmadığını DEX Ajanı ile doğrula.
  4. `preflight.py` pinleri, `tools/gate` (`driver +offline-translate`, `verify`, `emits`) hatları ve `README.md` `## Offline Translate` bölümünü ekle.
- **Doğrulama & Cihaz Go/No-Go Kapısı:**
  - `tools/gate` + CI `.mpp` ile `patched.py` incelemesi (`Lkfp;-><clinit>()` içinde `0x1` doğrulaması).
  - Cihazda Uçak Modu açıkken Gboard Çeviri çubuğunu aç ve `adb logcat` üzerinde `SystemTranslateProvider` / `TranslationManager` çıktısını incele.
  - **GO:** Çökme yok; cihazda çevrimdışı çeviri paketleri (`com.google.android.as`) varsa çevrimdışı çeviri çalışır veya paket yoksa temiz biçimde çevrimiçi moda düşer. **NO-GO:** `TranslationManager` çağrısı yeniden imzalı APK'yı reddedip Gboard'u çökertirse (hatası yakalanmıyorsa) güvenli fallback eklenir veya dış duvar olarak belgelenir.

---

### Faz 2: Emoji Kitchen Göz Atma ve Arama (`Emoji Kitchen Browse`)

- **Doğrulanmış DEX Bulguları (`gboard-apk` 18.6.3):**
  - `Ljba;-><clinit>()`:
    - `supported_languages_for_emoji_kitchen_browse` (`Ljba;->a`, `Lodl;->e`, varsayılan `""`) — `Lixy;->getModuleDef` içinde `Lqas` dil kapısı olarak okunur. Eski `v2.3.0` denemesinin sessizce başarısız olmasının ana sebeplerinden biri bu string bayrağın boş gelmesidir.
    - `supported_languages_for_emoji_kitchen_search_in_browse` (`Ljba;->b`, `Lodl;->e`, varsayılan `"en"`).
    - `emoji_kitchen_browse_skip_content_suggestion_display_condition` (`Ljba;->e`, `Lodl;->a`, varsayılan `false`).
  - `Loaq;-><clinit>()`:
    - `enable_emoji_kitchen_browse_entry_point_v2` (`Loaq;->f`, `Lodl;->a`, varsayılan `false` — `Lhxf;-><clinit>()` okur).
  - `Liuh;-><clinit>()`:
    - `enable_transition_between_emoji_and_emoji_kitchen_browse` (`Liuh;->p`, `Lodl;->a`, varsayılan `false`).
    - `supported_languages_for_emoji_kitchen_server_search_engine` (`Liuh;->r`, `Lodl;->e`, varsayılan `"-"`).
    - `enable_fallback_for_emoji_kitchen_search_server_error` (`Liuh;->s`, `Lodl;->a`, varsayılan `false`).
  - `Liuw;-><clinit>()` ve `Lfkg;` / `Ljbp;` (Cihaz İçi SCAM / Embedding Gemma):
    - `enable_emoji_kitchen_scam_index` (`Liuw;->a`, `false`), `emoji_kitchen_scam_index_data_file_group` (`Liuw;->c`, `Ltkw;` proto), `enable_ai_core_embedding_gemma` (`Lfkg;`), `enable_gemma_embedding_emoji_kitchen_ranker` (`Ljbp;`).
- **İki Hatlı Strateji (Hat 2A + Hat 2B):**
  - **Ön İnceleme (DEX Ajanı):** `Lixy;->getModuleDef`, `Lhxf;<clinit>` ve `Liuh;` okuyucularında Göz Atma (Browse) sekmesini açmak için hâlâ zorunlu boş MDD `data_file_group` kapısı (`Lhac` predicate'i) olup olmadığını çıkar.
  - **Hat 2A (Sunucu Destekli Emoji Kitchen Göz Atma — AICore gerekmez):**
    - `enable_emoji_kitchen_browse` (varsa `Lixy` modül kapısı), `enable_emoji_kitchen_browse_entry_point_v2`, `enable_transition_between_emoji_and_emoji_kitchen_browse`, `emoji_kitchen_browse_skip_content_suggestion_display_condition`, `enable_fallback_for_emoji_kitchen_search_server_error` boolean bayrakları + `supported_languages_for_emoji_kitchen_browse` ve `supported_languages_for_emoji_kitchen_server_search_engine` string bayraklarının `"en,tr"` / `"*"` (DEX mantığına uygun değer) olarak ayarlanması + gerekirse boş MDD `Lhac` kapısının güvenli biçimde gevşetilmesi.
  - **Hat 2B (SCAM / AICore Embedding Gemma Arama):**
    - Yalnızca Faz 0 cihaz probu cihazda uyumlu AICore gösterdiyse ayrı bir alt deney olarak denenir; MDD paketi cihazda inmiyorsa Hat 2A'yı etkilemeden kapatılır.
- **Doğrulama & Cihaz Go/No-Go Kapısı:**
  - `tools/gate` + opt-in driver/verify + `patched.py` + `README.md`.
  - Cihazda Emoji sekmesi ve Emoji Kitchen Browse / Arama UI kontrolü, `adb logcat` üzerinde MDD/EmojiKitchen hata kontrolü.

---

### Faz 3: Pixel Theme Bundle (`PixelBundleBroadcastReceiver`)

- **Doğrulanmış DEX Bulguları (`gboard-apk` 18.6.3):**
  - `Lcom/google/android/libraries/inputmethod/pixelbundle/PixelBundleBroadcastReceiver;->onReceive(Landroid/content/Context;Landroid/content/Intent;)V`:
    - `Build.VERSION.SDK_INT >= 36` kontrolü (`if-lt v7, v0, -> 152`)
    - `Build.MANUFACTURER.equals("Google")` kontrolü
    - Aksiyonlar: `com.google.android.apps.pixel.bundle.action.THEME_ADDED` ve `com.google.android.apps.pixel.bundle.action.THEME_REMOVED` (`0x7f1409e7` <-> `0x7f140abe` tercihleri üzerinden tema değiştirip `Lpda;->a()` çağırır; başarısızsa `"Rejected the broadcast. action:%s"` loglar).
  - İlişkili paket adı `Lryv;->d` içinde: `com.google.android.apps.pixel.customizationbundle`.
- **Yapılacaklar:**
  1. **DEX & Manifest İncelemesi:** `AndroidManifest.xml` içinde `PixelBundleBroadcastReceiver` alıcısının `android:exported`, izin (`android:permission`) ve `PixelBundle` tema sağlayıcılarının (`0x7f1409e7` / `0x7f140abe`) tam davranışını incele.
  2. **Uygulama:** Yeni `default = false` opt-in yama (`Pixel Theme Bundle`). Yalnızca `PixelBundleBroadcastReceiver->onReceive` içindeki `SDK_INT >= 36` ve `Build.MANUFACTURER == "Google"` kontrollerini güvenli biçimde kaldır (diğer `Build` kontrollerine dokunma).
  3. `preflight.py` (sınıf + `THEME_ADDED` + `SDK_INT` / `"Google"` sabiti), `tools/gate` opt-in hatları ve `README.md` dokümantasyonu.
- **Doğrulama & Cihaz Go/No-Go Kapısı:**
  - `tools/gate` + `verify.py` + `patched.py`.
  - Cihazda test yayını (`adb shell am broadcast -a com.google.android.apps.pixel.bundle.action.THEME_ADDED ...`) ve varsa `customizationbundle` ile `logcat` üzerinden `"Rejected the broadcast"` mesajının kalktığını doğrulama. (Cihazda `customizationbundle` yoksa bunun harici APK gerektirdiği README ve tabloda açıkça belirtilir.)

---

### Faz 4: Özel Çıkartma Sekmesi / Pixel Studio (`Custom Sticker Tab`)

- **Doğrulanmış DEX Bulguları (`gboard-apk` 18.6.3):**
  - 3 ana kapı doğrudan gözlemlendi:
    1. `Livh;->b:Lodi;` (`enable_custom_sticker_tab`, `Lodl;->a`, varsayılan `false`) — `Liuz;->getModuleDef` okur.
    2. `Livh;->c:Lodi;` (`custom_sticker_tab_locales`, `Lodl;->e`, varsayılan `""`) — `Liuz;->getModuleDef` içinde `Lqas` locale filtresine verilir.
    3. `Liwz;->a(Landroid/content/Context;Lpya;Landroid/view/inputmethod/EditorInfo;Z)Lwad;` (`CustomStickerCorpusItemViewModel.getExpressionCorpusItem`) — `PackageManager.getPackageInfo("com.google.android.apps.pixel.creativeassistant", 0)` çağırıp `versionName == null` veya `"stub"` içeriyorsa `"Mythweaver is not available for custom stickers: %s"` loglar ve `Lvyn;->a` döndürür.
  - Ayrıca: `Liuz;->getModuleDef` içinde `Lhxe` (cid `#12` — `Loqn;->o:Z`) ve `Livg;` (`com.google.android.apps.pixel.creativeassistant.ExternalStickerListActivity`) + `ImageFileDatabase` (`custom_sticker_metadata`).
- **İki Adımlı Strateji:**
  1. **Adım 4A (DEX Ajanı ile Derin Analiz):** Sekme açıldığında kullanıcı yerel çıkartma galerisini (`ImageFileDatabase` / `custom_sticker`) tek başına kullanabiliyor mu, yoksa buton doğrudan `ExternalStickerListActivity` başlatmaya mı gidiyor? `Lhxe(12)` (`Loqn;->o`) koşulu ne zaman `true` oluyor? Bu iki soruyu DEX'ten kesinleştir.
  2. **Adım 4B (Opt-in Yama Uygulaması):**
     - `enable_custom_sticker_tab = true`, `custom_sticker_tab_locales` için Faz 0 `forceStringFlags` ile desteklenen dillerin (`"-"` / `"en,..."` — DEX `Lqas` mantığına göre) yazılması + ikisinin de kilitlenmesi (`FlagLocking`).
     - `Liwz;->a` içindeki `creativeassistant` paket/stub kontrolünün yalnızca kullanıcı yamayı seçtiğinde nasıl davranacağına karar verilmesi: eğer yerel sekme Pixel Studio APK olmadan çökmeden boş durum gösteriyorsa açılır; aksi hâlde `ExternalStickerListActivity` çağrısına `ActivityNotFoundException` koruması eklenip cihazda Pixel Studio kurulu olan/olmayan senaryo test edilir.
- **Doğrulama & Cihaz Go/No-Go Kapısı:**
  - `tools/gate` + opt-in driver/verify + `patched.py`.
  - Cihazda Çıkartmalar (Stickers) panelinde sekme görünürlüğü ve dokunma sonrası çökmesizlik (`Crash reporter` + `logcat`).

---

### Faz 5: Smart Dictation — Speech Enhancement ve NGA SmartEdit / Assistant Voice Typing

Bu grup DEX kodunda birbirinden ayrılabilen iki alt mekanizmadan oluşur; ayrı opt-in yamalar olarak ele alınacaktır:

#### Hat 5A: Smart Dictation & Speech Enhancement (`Lvbx;`, `Lrhf;`, `Lsbr;`)
- **Doğrulanmış DEX Bulguları:**
  - `Lvbx;->e()Lsxh;` tüm uygunluk sırasını belirler (`Lsxf;` enum: `ELIGIBLE=1`, `INELIGIBLE_UNSUPPORTED_DEVICE=2`, `INELIGIBLE_UNSUPPORTED_LANGUAGE=3`, `INELIGIBLE_SETTING=4`, `INELIGIBLE_MULTILANG=5`, `INELIGIBLE_FLAG=6`, `INELIGIBLE_SRSG_OUTDATED_OR_MISSING=7`, `INELIGIBLE_AICORE_OUTDATED_OR_MISSING=8`):
    1. `Lvbx;->f:Lwbb;` → `Lrhf;` cid `14` ve `15` (`PIXEL_2025_EXPERIENCE` ve `PIXEL_2024_EXPERIENCE` sistem özelliklerini kontrol eder; başarısızsa `INELIGIBLE_UNSUPPORTED_DEVICE`).
    2. `Lsbr;->p` (`disable_speech_enhancement_languages`, varsayılan `["ja"]`).
    3. `com.google.android.tts` sürümü ≥ `Lsbr;->u` (`210576393`).
    4. `com.google.android.aicore` sürümü ≥ `Lsbr;->v` (`296390`).
    5. Çoklu dil kontrolü: `Lsbr;->q` (`enable_speech_enhancement_for_multilang_users`, varsayılan `false`).
    6. `Lsbr;->i` (`asr_enhancement_policy`: `0=DEFAULT`, `1=FALLBACK_ON_LOW_CONFIDENCE`, `2=ALWAYS_ENFORCED`, `99=FALLBACK_ALWAYS`).
  - İlişkili diğer bayraklar: `Lsbr;->r` (`enable_smart_dictation_speech_enhancement_setting`), `Lsbr;->M` (`enable_s3_as_fallback_in_smart_dictation`), `Lsbr;->U` (`support_sd_on_all_imes`), `Lsbr;->R` (`enable_advanced_features_in_consolidated_sd_stack`).
- **Uygulama Stratejisi:**
  - DEX Ajanı ile `Lvbx;-><init>(Context, Lsxg)` içindeki `Lrhf;(ctx, 14)` / `Lrhf;(ctx, 15)` / `Luya;->bf` çağrılarını ve `Lsbr;->i` / `Lsbr;->r` / `Lsbr;->q` akışını haritala.
  - Yalnızca `PIXEL_2024_EXPERIENCE` / `PIXEL_2025_EXPERIENCE` cihaz kontrolünü ve `Lsbr;` bayraklarını açan opt-in yama yaz; **ancak** gerçek `com.google.android.aicore` ve `com.google.android.tts` sürüm/varlık kontrollerini cihaz güvenliği için koru (veya `Lsbr;->M` S3 fallback yolunun AICore olmadan çalışıp çalışmadığını izole test et).

#### Hat 5B: NGA Lab Modeless SmartEdit & Voice Commands (`Lomz;`, `Lsbr;->j`)
- **Doğrulanmış DEX Bulguları:**
  - `Lomz;-><clinit>()` içinde halihazırda **herkese açık Google CDN URL'leri ve SHA1 sağlamaları** gömülüdür:
    - `nga_lab_modeless_smartedit_mobilebert_url`: `https://dl.google.com/gboard/klp/experiment/smartedit/mobilebert6.2.quantized.tflite_nocompress` (SHA1: `7093cb1f8368193c7ef762bc11e2bea5eef13274`)
    - `nga_lab_modeless_smartedit_bert_vocab_url`: `https://dl.google.com/gboard/klp/experiment/smartedit/vocab.txt` (SHA1: `c3b4105373feaa5b0b2c332321c1e592d6f39658`)
  - Kapalı / boş bayraklar: `Lomz;->a` (`enable_nga_lab_modeless_smartedit`, `false`), `Lomz;->b` (`enable_writing_tools_voice_commands`, `false`), `Lsbr;->j` (`enable_smart_edit_apply_for_smart_dictation`, `false`), `Lomz;->j` (`nga_lab_modeless_smartedit_regex_version`, `""`), `Lomz;->s` (`nga_lab_modeless_smartedit_model_version`, `""`), `Lomz;->J` (`smartedit_i18n_languages`).
- **Uygulama Stratejisi:**
  - DEX Ajanı ile `Lomz;->s` / `Lomz;->j` okuyucularının model indirmeyi ve SmartEdit tetiklemeyi nasıl başlattığını doğrula (`Lomz;->t/u/v/w` zaten gömülü olduğu için çok umut verici bir adaydır, ancak NGA / Google App el sıkışması gerekip gerekmediği netleştirilmeli).
  - Ayrı bir opt-in yama olarak uygula ve `tools/gate` + cihazda `logcat` ile test et.

---

### Faz 6: Writing Tools / Proofread / Yeniden Yazma / Smart Reply v2 (En Yüksek Risk)

`enable_on_device_proofread` daha önce (`v2.3.0-dev.0`) Gboard'un açılışta çökmesine neden olduğu için bu faz en sona bırakılmıştır ve **kesinlikle iki ayrı izole opt-in hat** olarak geliştirilir. Tüm cihaz testleri **`+Crash reporter (debug)`** ile yapılır.

#### Hat 6A: Sunucu Tabanlı Writing Tools v2 (`WRITING_TOOLS_V2_BACKEND_TYPE_GBOARD_SERVER`)
- **Doğrulanmış DEX Bulguları:**
  - `Lolr;->a` (`enable_writing_tools_v2`, `Lodl;->m`): **Faz 0 DEX düzeltmesi —** `Lodl;->m(String, Z)` her zaman `defaultValue = false` sabitler ve `Z` parametresini `allowOverride` (`Lodo` vs `Lodf`) olarak geçirir; yani `Lolr;->a` gerçekte `false` varsayılanıyla gelir (`allowOverride = true`). `forceBooleanFlags` bunu `Lodl;->a` çağrısına çevirerek güvenli biçimde açar.
  - `Lolr;->j` (`writing_tools_v2_backend_type`) **halihazırda `1`**, yani `Lomd;->b` (`WRITING_TOOLS_V2_BACKEND_TYPE_GBOARD_SERVER`).
  - `Lolr;->X` (`writing_tools_v2_enable_prompt_download`) **halihazırda `true`**, gömülü Hades istemci kimliği (`"16961635381541860646"`), derleme kimliği (`"18191"`) ve MDD grubu (`"writing_tools_prompts"`) ile geliyor.
  - Kapalı olan ana giriş kapıları:
    - `Lhqr;->a` (`writing_helper`, `false`) + `Lhqr;->b` (`writing_helper_supported_language_tags`, `"en-US"`) — `LatinIme`, `Lhdz`, `Lnks` tarafından okunur.
    - `Lrcb;->d(Context)`: `Lolr;->a && Lrcb;->a && qpn(0x7f140aa7)`.
    - `Lpmi;` (`enable_writing_tools_v2_on_toolbar`), `Lolr;->C` (`writing_tools_v2_enable_p13n`).
  - Kritik gözlem (`Lhhf;->b(Lpya;)Loki;` / `HybridGenAi.java`): `Lolr;->c()` dönüşü `2` (AICore), `3` (Astrea), `4` (Astrea+AICore) dışında bir değerse — yani `1` (`GBOARD_SERVER`) ise — `Lhhf;->b` bile `"Unsupported backend type: %s, fallback to AiCore"` loglayıp `Lojy;` oluşturuyor! Dolayısıyla `GBOARD_SERVER` arka ucunun gerçekte hangi sınıf/modül tarafından kullanıldığını DEX Ajanı ile çözümlemek zorunludur.
- **Uygulama & Doğrulama:**
  - DEX Ajanı `Lhqr;->a`, `Lhdz;->getModuleDef`, `Lnks;->getModuleDef` ve `Lomd;->b` okuyucularını izler.
  - Opt-in yama: `writing_helper` ve v2 sunucu akışı bayraklarını açar (`enable_on_device_proofread`'e dokunmadan!), `enable_ai_core_llm` olmadan çalışabilirliğini test eder.
  - Cihazda araç çubuğunda Yazım Araçları girişinin görünüp görünmediği ve Google sunucusunun yeniden imzalı APK'dan gelen Writing Tools v2 isteğini kabul edip etmediği test edilir (Rambler'ın S3 sunucusunda çalıştığı gibi çalışma ihtimali vardır, ancak imza/attestation reddi olursa NO-GO olarak belgelenir).

#### Hat 6B: Cihaz İçi On-Device Proofread / SAPI / AICore (`Lipl;`)
- **Doğrulanmış DEX Bulguları:**
  - `Lipl;->a` (`enable_on_device_proofread`, `false`), `Lipl;->n` (`enable_ai_core_llm`, `false`).
  - `Lipl;->k` (`sapi_proofreader_allowed_versions`, `""`) ve `Lipl;->l` (`sapi_rewriter_allowed_versions`, `""`) boş string olarak derleniyor; `Lipl;->c/d` ise `1` (`sapi_proofreader_version` / `sapi_rewriter_version`).
  - Okuyucular: `Lidb;->getModuleDef`, `Lidj;->aV`, `Lpcy;->go`, `Lhhf;->b`, `Lhkt;->l`, `Liok;-><init>`.
  - Hata sınıfı: `com.google.android.apps.aicore.service.AiCoreService` + `SAPI_AICORE_INCOMPATIBLE`.
- **Uygulama & Doğrulama:**
  1. **Önce çökme kök nedenini kapatma:** DEX Ajanı `Lidb;`, `Lidj;`, `Lpcy;` ve `Liok;` içinde `v2.3.0-dev.0` açılış çökmesine yol açan noktayı tam satırıyla bulur (muhtemelen boş `sapi_proofreader_allowed_versions` + AICore başlatma hatası).
  2. `sapi_proofreader_allowed_versions` / `sapi_rewriter_allowed_versions` için `forceStringFlags` ile uyumlu sürüm değeri ve güvenli try/catch koruması eklenip cihazda `Crash reporter (debug)` ile açılış testi yapılır.
  3. **Sert Dış Duvar Kuralı:** Gboard açılıp `AiCoreService` IPC isteği gönderdiğinde Android AICore servisi yeniden imzalı Gboard'u paket adı/imza (`callingPackage` / `Uid`) nedeniyle reddederse (`AI_CORE_UNAVAILABLE` / `INELIGIBLE_AICORE_OUTDATED_OR_MISSING` / SecurityException), bu donanım+sistem imzası sınırıdır; Hat 6B temiz şekilde **NO-GO (AICore dış imza sınırı)** olarak kapatılır, Hat 6A etkilenmez.

---

### Faz 7: Konsolidasyon, Gate Genişletme, Dokümantasyon ve Pre-Release Yayını

- **Amaç:** Tüm fazlardan geçen çalışan yamaları son hâline getirmek, çalışmayan/dış engelli olanları kaynak kodda ölü kod bırakmadan belgelendirip kapatmak ve kullanıcı için temiz bir pre-release yayınlamak.
- **Yapılacaklar:**
  1. Her fazdaki cihaz Go/No-Go sonuçlarına göre yalnızca gerçek cihazda sorunsuz çalışan opt-in yamaları dalda tut; dış engelli deneyleri temizle.
  2. Başarılı ve başarısız tüm Grup B bulgularını (neden çalıştı / hangi dış APK veya imza sınırına takıldı) `docs/phenotype-flags.md` içine kalıcı referans olarak işle.
  3. Kalan her opt-in yama için `tools/gate` içindeki `driver`, `verify`, `--differs-from` hatlarının ve `README.md` başlıklarının eksiksiz olduğunu doğrula.
  4. CI'dan güncel `.mpp` indirip (`gh run download --repo ahmetxa/Flexboard --name patches-bundle`) yerel `FLEXBOARD_BUNDLE=... tools/gate` koşusunu **0 SKIP** ile geçir.
  5. Kullanıcı onayıyla `tools/bump` ile yeni `-dev.N` sürümünü kes ve pre-release yayınla.

---

## Standart Devir Teslim Promptu Şablonu (Faz Sonu)

Her fazı tamamlayan koordinatör, sohbeti bitirmeden önce `docs/group-b-unlock-plan.md` içindeki **Faz Durum Tablosu**'nu günceller, değişikliğini commit eder ve aşağıdaki şablonu gerçek verilerle doldurup kullanıcıya sunar:

```markdown
Yeni bir sohbet penceresinde aşağıdaki promptu kullanarak sonraki faza geçebilirsin:

> Flexboard reposunda Grup B özelliklerini açma çalışmasına devam ediyoruz.
> Önce `AGENTS.md` ve `docs/group-b-unlock-plan.md` dosyalarını oku (özellikle Faz Durum Tablosu'nu kontrol et).
>
> **Önceki faz özeti (Faz X):**
> - Durum / Karar: <TAMAMLANDI / KISMİ / NO-GO>
> - Dal / Commit SHA: `dev` @ `<commit_sha>`
> - Yapılan değişiklikler ve yeni ortak yardımcılar: <dosya/sembol listesi>
> - Cihaz & Logcat bulguları: <cihaz durumu, ADB çıktısı, go/no-go nedeni>
>
> **Şimdiki hedef (Faz Y — <Faz Adı>):**
> `docs/group-b-unlock-plan.md` içindeki Faz Y kapsamını hibrit mimariyle (faz içi salt-okunur DEX Araştırma Ajanı + Uygulama + Doğrulama Ajanı; sen koordinatör/denetçi olarak) yürüt.
> Yeni yamayı `default = false` + `lockPhenotypeFlags` + `preflight.py` + `tools/gate` opt-in hatları + `README.md` bölümüyle hazırla; statik kapıyı geçtikten sonra cihaz testine geçelim ve faz sonunda Devir Teslim Promptu üret.
```

---

## Faz 0 Başlangıç Promptu (Hemen Kullanılabilir)

Bu planı onayladıktan sonra **yeni bir temiz sohbet penceresi** açıp doğrudan aşağıdaki metni yapıştırarak **Faz 0**'ı başlatabilirsin:

```markdown
Flexboard reposunda Grup B özelliklerini açma planının **Faz 0** aşamasına başlıyoruz.

Önce `AGENTS.md` ve `docs/group-b-unlock-plan.md` dosyalarını oku.
Koordinatör ve denetçi rolünde kalarak alt-ajanları görevlendir ve Faz 0'ı uygula:

1. **DEX & Kod Araştırma Ajanı:** `PhenotypeFlags.kt`, `FlagLocking.kt`, `RamblerPatch.kt`, `HapticPrimitivesPatch.kt` ve `patches-check/` yapısını inceleyip `Lodl;->a`, `Lodl;->m`, `Lodl;->c` ve `Lodl;->e` fabrikaları için geriye dönük uyumlu sözleşmeyi çıkar.
2. **Uygulama Ajanı:** `PhenotypeFlags.kt` içinde `forceBooleanFlags` (`Lodl;->a`/`m`, `true`/`false`), `forceLongFlags` (`Lodl;->c`) ve `forceStringFlags` (`Lodl;->e`) yardımcılarını (ortak yazmaç izolasyonu ve `lockPhenotypeFlags` entegrasyonuyla) ekle; `patches-check/` birim testlerini yaz (mevcut çalışan yamalara dokunmadan).
3. **Cihaz Prob Ajanı / Kontrolü:** Bağlı telefondaki Android SDK, `com.google.android.aicore`, `com.google.android.tts`, `com.google.android.as`, `com.google.android.apps.pixel.creativeassistant`, `com.google.android.apps.pixel.customizationbundle` ve `PIXEL_2024_EXPERIENCE` / `PIXEL_2025_EXPERIENCE` durumunu salt okunur ADB sorgusuyla raporla.
4. **Doğrulama:** `tools/gate` koş (ve push sonrası CI `.mpp` ile `:driver:run` / `verify.py` doğrula), `docs/group-b-unlock-plan.md` içindeki Faz Durum Tablosu'nu güncelle, commit at ve **Faz 1 Devir Teslim Promptu**nu üret.
```
