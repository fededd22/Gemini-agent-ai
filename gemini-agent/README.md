# وكيل Gemini — agent AI يعمل محليًا + بناء تطبيقات APK

وكيل ذكي بـ Python يعمل **محليًا على جهازك**: نموذج محلي عبر Ollama (بدون إنترنت) أو Gemini API.
يملك أدوات حقيقية: أوامر shell، ملفات، بحث ويب، **وبناء تطبيقات Android حقيقية (APK) قابلة للتثبيت**.

الإصدار: 1.1.0

---

## 1) التشغيل المحلي (بدون إنترنت للنموذج)

1. ثبّت Ollama من <https://ollama.com> ثم:

```bash
ollama pull qwen3:8b      # أي نموذج يدعم tool calling يكفي (qwen3, llama3.1, …)
ollama serve              # يعمل تلقائيًا عادةً على 127.0.0.1:11434
```

2. ثبّت متطلبات الوكيل:

```bash
cd gemini-agent
python -m venv .venv && source .venv/bin/activate     # ويندوز: .venv\Scripts\activate
pip install -r requirements.txt
```

3. شغّل:

```bash
python server.py        # ثم افتح http://127.0.0.1:8000
# أو من الطرفية:
python agent.py "اعمل قائمة بملفات المجلد"
```

`AGENT_PROVIDER=auto` (الافتراضي) يختار تلقائيًا: **Ollama إن كان يعمل**، وإلا **Gemini إن وُجد `GEMINI_API_KEY`**،
وإلا يعطيك رسالة واضحة بما ينقص.

| المزوّد | الإعداد | ملاحظات |
|---|---|---|
| `ollama` (محلي) | `AGENT_PROVIDER=ollama` · `OLLAMA_MODEL=qwen3:8b` · `OLLAMA_HOST=http://127.0.0.1:11434` | لا إنترنت ولا مفاتيح. `web_search`/`fetch_url` تحتاج اتصالًا إن استُخدمت |
| `gemini` (سحابي) | `AGENT_PROVIDER=gemini` · `GEMINI_API_KEY=...` · `GEMINI_MODEL=gemini-3.8-flash` | أقوى في المهام الطويلة، ويحتاج مفتاحًا مجانيًا من <https://aistudio.google.com/apikey> |

النماذج المحلية الصغيرة أضعف في التخطيط الطويل: إن فشل النموذج في إكمال مهمة معقّدة، جرّب نموذجًا أكبر أو ارفع `AGENT_MAX_STEPS`.

## 2) إنشاء تطبيقات APK

الوكيل يبني APK حقيقيًا **بدون Gradle وبدون Android Studio** عبر السلسلة:
`aapt2` → `javac` → `d8` → `zipalign` → `apksigner`.

### مرة واحدة فقط: تجهيز أدوات أندرويد

```bash
bash setup_android.sh
```

ينزّل JDK 17 + Android build-tools 34 + platform android-36 إلى `./jdk` و`./android-sdk`، ثم يطبع:

```bash
export ANDROID_SDK_ROOT="$PWD/android-sdk"
export JAVA_HOME="$PWD/jdk"
export PATH="$JAVA_HOME/bin:$PATH"
```

(إن كان عندك Android Studio أصلًا: اضبط `ANDROID_SDK_ROOT` على مسار الـ SDK و`JAVA_HOME` على JDK 17.)

تحقّق: `python -c "import android_build; print(android_build.doctor())"` → يجب أن يبدأ بـ `READY`.

### الطلب من الوكيل

اكتب له مثلًا:

> أنشئ تطبيق آلة حاسبة بواجهة عربية وابنِ لي ملف APK

وسيتبع هذا المسار بنفسه:

1. `android_doctor` — يتأكد أن الأدوات جاهزة.
2. `new_android_project` — ينشئ مشروعًا صالحًا للبناء (`hello` أو `webview`).
3. `write_file` — يكتب كود التطبيق الحقيقي (HTML/JS لواجهة WebView، أو Java + XML لواجهة أصلية).
4. `build_apk` — يبني، وإن فشل يقرأ خطأ المترجم ويصلح الكود ويعيد البناء.
5. يعطيك مسار الـ APK وحجمه واسم الحزمة، ومؤكَّدًا بتوقيع `apksigner verify`.

### الناتج

- `build/<name>-signed.apk` — موقّع بمفتاح debug (`androiddebugkey`، كلمة السر `android`).
  يُثبَّت على الهاتف عاديًا؛ ليس للنشر في Play Store (تحتاج مفتاح release خاصًا بك).
- التثبيت: `adb install -r <path>.apk` أو انسخ الملف للهاتف وافتحه (فعّل «مصادر غير معروفة»).

### ما تستطيع بناءه وما لا تستطيعه

| ✅ | ❌ |
|---|---|
| تطبيق WebView: أي HTML/CSS/JS في `assets/index.html` (واجهات، ألعاب صغيرة، أدوات) | مكتبات AndroidX / Jetpack Compose / Material (تحتاج Gradle وmaven) |
| تطبيقات Java أصلية بـ `android.app.Activity` و`android.jar` فقط | مكتبات طرف ثالث `.aar` أو مشاريع Gradle جاهزة |
| `res/` عادي (layouts, drawables, strings) و`assets/` | مشاريع تحتوي `build.gradle` — هذا البناء لا يستخدمه |
| صلاحيات في `AndroidManifest.xml` (مثل `INTERNET`) | صور PNG للأيقونة عبر `mipmap` (يعمل إن أضفتها في `res/`، لكن الافتراضي بلا أيقونة مخصّصة) |

إن طلب منك الوكيل تعديل مشروع Gradle قائم، فالسلسلة هنا لا تصلح له — استخدم Gradle.

## 3) الأدوات (9)

| الأداة | ما تفعله |
|---|---|
| `run_shell` | تنفّذ أمر bash في مجلد العمل وتُعيد exit code و stdout و stderr |
| `read_file` | تقرأ ملفًا نصيًا بأرقام الأسطر |
| `write_file` | تنشئ ملفًا أو تكتب فوقه بالكامل |
| `list_dir` | تعرض محتويات مجلد |
| `web_search` | بحث DuckDuckGo (عناوين + روابط + مقتطفات) |
| `fetch_url` | تجلب صفحة ويب وتُعيد نصّها |
| `android_doctor` | تفحص توفر JDK + Android SDK وتُسمّي الناقص |
| `new_android_project` | تنشئ مشروع أندرويد جاهزًا (`hello` أو `webview`) |
| `build_apk` | تبني المشروع إلى APK موقّع وتتحقق منه |

الحلقة: سؤال → النموذج يطلب أدوات → السكريبت ينفّذها → النتائج تعود للنموذج → يتكرر حتى تنتهي المهمة
(الحد الافتراضي 30 جولة، `AGENT_MAX_STEPS`).

## 4) الإعدادات (متغيرات البيئة)

| المتغير | الافتراضي | المعنى |
|---|---|---|
| `AGENT_PROVIDER` | `auto` | `auto` / `ollama` / `gemini` |
| `OLLAMA_MODEL` | `qwen3:8b` | النموذج المحلي |
| `OLLAMA_HOST` | `http://127.0.0.1:11434` | عنوان خادم Ollama |
| `GEMINI_API_KEY` | — | مفتاح Google AI Studio (لمزوّد gemini) |
| `GEMINI_MODEL` | `gemini-3.8-flash` | نموذج Gemini |
| `AGENT_WORKSPACE` | مجلد التشغيل | مجلد العمل لكل الأدوات (ومنها مشاريع APK) |
| `AGENT_SHELL_TIMEOUT` | `120` | أقصى زمن لأمر shell (ثانية) |
| `AGENT_MAX_STEPS` | `30` | أقصى جولات أدوات في المهمة |
| `AGENT_MAX_RESULT_CHARS` | `20000` | أقصى طول لنتيجة أداة |
| `AGENT_D8_HEAP` | `1g` | ذاكرة JVM لأداة d8 (خفّضها إلى `512m` على أجهزة قليلة الذاكرة) |
| `ANDROID_SDK_ROOT` / `JAVA_HOME` | — | مسارا SDK و JDK لبناء APK |
| `HOST` / `PORT` | `127.0.0.1` / `8000` | خادم الويب |

## 5) نقاط الـ API

| الطريق | الوصف |
|---|---|
| `GET /` | صفحة المحادثة |
| `GET /api/health` | `version`, `provider`, `model`, `ollama`, `api_key`, `workspace`, `error` |
| `POST /api/chat` | `{ "session_id", "message" }` → `{ "reply", "trace", "session_id", "provider", "model" }` |
| `POST /api/reset` | `{ "session_id" }` — محادثة جديدة |

`trace` قائمة بكل أداة نُفّذت: `{ "tool", "args", "result" }` — تظهر في الواجهة تحت الرد.

---

## 6) تنبيه أمني

الوكيل **ينفّذ أوامر shell ويعدّل الملفات ويبني APK بدون تأكيد منك** — هذه فكرة "بدون قيود" المطلوبة.
لذلك شغّله في مجلد مخصّص (`AGENT_WORKSPACE`) أو داخل حاوية/VM، ولا تعطه مفاتيح أو ملفات حسّاسة،
وخُذ نسخة احتياطية قبل أن تطلب منه تعديل مشروع قائم. الخادم يستمع على `127.0.0.1` فقط افتراضيًا.
المسارات المطلقة مسموحة عمدًا؛ لحصرها في مجلد العمل عدّل `_path()` في `agent.py:63`.

## 7) استكشاف الأخطاء

| الرسالة | المعنى والحل |
|---|---|
| `No backend available: Ollama is not running … and GEMINI_API_KEY is not set` | شغّل `ollama serve` أو صدّر مفتاح Gemini |
| `Ollama error 404: model … not found` | `ollama pull <اسم النموذج>` ثم أعد المحاولة |
| `GEMINI_API_KEY is not set` | صدّر المفتاح في نفس الطرفية |
| `API key not valid` (400) | المفتاح خاطئ/منتهٍ — أنشئ واحدًا جديدًا |
| `NOT READY — Android toolchain incomplete` | شغّل `bash setup_android.sh` ثم صدّر `ANDROID_SDK_ROOT` و`JAVA_HOME` |
| `Could not reserve enough space for … object heap` | `export AGENT_D8_HEAP=512m` |
| `BUILD FAILED … javac … error:` | خطأ في كود Java الذي كتبه الوكيل — يقرأه ويصلحه؛ أعد الطلب إن توقف |
| `BUILD FAILED … no .java files found` | المشروع بلا كود: اطلب من الوكيل كتابة `MainActivity.java` أو استخدم قالب `webview` |

## 8) بنية الملفات

```
gemini-agent/
├── agent.py            # الأدوات + الخلفيات (Ollama/Gemini) + الحلقة + واجهة الطرفية
├── android_build.py    # سلسلة بناء APK بدون Gradle + قوالب المشاريع + doctor
├── server.py           # خادم FastAPI والجلسات
├── static/index.html   # واجهة المحادثة (عربية، RTL)
├── setup_android.sh    # تنزيل JDK 17 + Android build-tools + platform
├── demo/hello-app.apk  # نموذج APK بناه نفس السكربت — ثبّته على هاتفك للتجربة
├── requirements.txt
├── .env.example
└── README.md
```
