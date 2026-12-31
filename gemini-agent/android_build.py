#!/usr/bin/env python3
"""
android_build — build a real, installable APK from a plain Android project
without Gradle: aapt2 -> javac -> d8 -> zipalign -> apksigner.

Needs a JDK (17+) and the Android SDK build-tools + one platform.
Point the script at them with ANDROID_SDK_ROOT and JAVA_HOME.
`bash setup_android.sh` downloads both for you.
"""

from __future__ import annotations

import os
import pathlib
import shutil
import subprocess
import zipfile

BUILD_TOOLS_MIN = 30
TIMEOUT = 600
# d8 asks the JVM for a 2 GB heap by default; override with AGENT_D8_HEAP (e.g. 512m)
D8_HEAP = os.environ.get("AGENT_D8_HEAP", "1g")


class BuildError(RuntimeError):
    """A build step failed; the message holds the tool output."""


def _run(cmd: list[str], cwd: pathlib.Path | None = None, timeout: int = TIMEOUT) -> str:
    try:
        proc = subprocess.run(
            [str(c) for c in cmd],
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise BuildError(f"command not found: {cmd[0]} ({exc})") from exc
    except subprocess.TimeoutExpired as exc:
        raise BuildError(f"timed out after {timeout}s: {' '.join(map(str, cmd))[:200]}") from exc
    if proc.returncode != 0:
        raise BuildError(
            f"$ {' '.join(map(str, cmd))[:300]}\nexit {proc.returncode}\n"
            f"{proc.stdout[-3000:]}\n{proc.stderr[-3000:]}".strip()
        )
    return proc.stdout + proc.stderr


# --------------------------------------------------------------------------- #
# locating the toolchain
# --------------------------------------------------------------------------- #
def _sdk_roots() -> list[pathlib.Path]:
    roots: list[pathlib.Path] = []
    for var in ("ANDROID_SDK_ROOT", "ANDROID_HOME"):
        value = os.environ.get(var)
        if value:
            roots.append(pathlib.Path(value).expanduser())
    roots.append(pathlib.Path.home() / "Android" / "Sdk")
    roots.append(pathlib.Path.home() / "android-sdk")
    roots.append(pathlib.Path("/usr/lib/android-sdk"))
    workspace = os.environ.get("AGENT_WORKSPACE")
    if workspace:
        roots.append(pathlib.Path(workspace) / "android-sdk")
    seen, out = set(), []
    for r in roots:
        if r.exists() and str(r) not in seen:
            seen.add(str(r))
            out.append(r)
    return out


def _resolve(path: str) -> pathlib.Path:
    """Resolve a user path against AGENT_WORKSPACE (or the current directory)."""
    p = pathlib.Path(str(path)).expanduser()
    if not p.is_absolute():
        ws = os.environ.get("AGENT_WORKSPACE")
        base = pathlib.Path(ws).expanduser() if ws else pathlib.Path.cwd()
        p = base / p
    return p.resolve()


def _version_key(name: str) -> tuple:
    parts = []
    for chunk in name.replace("-", ".").split("."):
        parts.append(int(chunk) if chunk.isdigit() else 0)
    return tuple(parts)


def _pick_build_tools(root: pathlib.Path) -> pathlib.Path | None:
    bt = root / "build-tools"
    if not bt.is_dir():
        return None
    dirs = [d for d in bt.iterdir() if d.is_dir() and (d / "aapt2").exists()]
    if not dirs:
        return None
    return sorted(dirs, key=lambda d: _version_key(d.name))[-1]


def _pick_platform(root: pathlib.Path) -> pathlib.Path | None:
    platforms = root / "platforms"
    if not platforms.is_dir():
        return None
    dirs = [d for d in platforms.iterdir() if (d / "android.jar").exists()]
    if not dirs:
        return None
    return sorted(dirs, key=lambda d: _version_key(d.name.replace("android-", "")))[-1]


def find_tools() -> dict[str, str]:
    """Return {'aapt2': path, 'd8': ..., 'android_jar': ..., 'java': ..., 'keytool': ...}.

    Raises BuildError with instructions when something is missing.
    """
    tools: dict[str, str] = {}
    missing: list[str] = []

    # JDK
    java_home = os.environ.get("JAVA_HOME")
    for name in ("java", "javac", "keytool"):
        path = None
        if java_home:
            candidate = pathlib.Path(java_home) / "bin" / name
            if candidate.exists():
                path = str(candidate)
        if path is None:
            path = shutil.which(name)
        if path:
            tools[name] = path
        else:
            missing.append(f"{name} (JDK)")

    # Android SDK
    bt = platform = None
    for root in _sdk_roots():
        bt = bt or _pick_build_tools(root)
        platform = platform or _pick_platform(root)

    if bt:
        for name in ("aapt2", "d8", "zipalign", "apksigner"):
            candidate = bt / name
            if candidate.exists():
                tools[name] = str(candidate)
            elif shutil.which(name):
                tools[name] = shutil.which(name)
            else:
                missing.append(f"{name} (build-tools)")
    else:
        missing.append("Android SDK build-tools (aapt2, d8, zipalign, apksigner)")

    if platform:
        tools["android_jar"] = str(platform / "android.jar")
    else:
        missing.append("Android platform (android.jar)")

    if missing:
        raise BuildError(
            "Android toolchain incomplete — missing: "
            + ", ".join(missing)
            + "\nRun:  bash setup_android.sh   (downloads a JDK + SDK into ./android-sdk),"
            "\n then export ANDROID_SDK_ROOT and JAVA_HOME as it prints."
        )
    return tools


def doctor() -> str:
    """Human-readable report of what the APK toolchain has and what it lacks."""
    lines = []
    try:
        tools = find_tools()
    except BuildError as exc:
        return f"NOT READY\n{exc}"
    lines.append("READY — Android toolchain found")
    for key in ("java", "javac", "keytool", "aapt2", "d8", "zipalign", "apksigner", "android_jar"):
        lines.append(f"  {key}: {tools.get(key)}")
    try:
        out = _run([tools["java"], "-version"], timeout=60)
        version = next((l.strip() for l in out.splitlines() if "version" in l), out.strip().splitlines()[0])
        lines.append("  java version: " + version)
    except BuildError as exc:
        lines.append(f"  java -version failed: {exc}")
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# build
# --------------------------------------------------------------------------- #
def _keystore(build_dir: pathlib.Path, tools: dict[str, str]) -> pathlib.Path:
    ks = build_dir / "debug.keystore"
    if ks.exists():
        return ks
    _run(
        [
            tools["keytool"], "-genkeypair", "-v",
            "-keystore", str(ks), "-storepass", "android", "-keypass", "android",
            "-alias", "androiddebugkey", "-keyalg", "RSA", "-keysize", "2048",
            "-validity", "10000", "-dname", "CN=Android Debug,O=Android,C=US",
        ]
    )
    return ks


def build_apk(project_dir: str = ".", output: str | None = None, min_sdk: int = 21, target_sdk: int = 34) -> str:
    """Compile the Android project in project_dir into a signed, installable APK."""
    proj = _resolve(project_dir)
    manifest = proj / "AndroidManifest.xml"
    if not manifest.exists():
        raise BuildError(f"no AndroidManifest.xml in {proj}")
    tools = find_tools()
    # d8 and apksigner are shell wrappers that call `java` from PATH
    os.environ["PATH"] = str(pathlib.Path(tools["java"]).parent) + os.pathsep + os.environ.get("PATH", "")

    build = proj / "build"
    if build.exists():
        shutil.rmtree(build)
    gen = build / "gen"
    classes = build / "classes"
    dex = build / "dex"
    for d in (gen, classes, dex):
        d.mkdir(parents=True, exist_ok=True)

    # 1) resources -> compiled resources
    res = proj / "res"
    link_inputs: list[str] = []
    if res.is_dir():
        res_zip = build / "res.zip"
        _run([tools["aapt2"], "compile", "--dir", str(res), "-o", str(res_zip)])
        link_inputs.append(str(res_zip))

    # 2) link: manifest + resources -> base apk + R.java
    base_apk = build / "base.apk"
    link_cmd = [
        tools["aapt2"], "link",
        "-o", str(base_apk),
        "-I", tools["android_jar"],
        "--manifest", str(manifest),
        "--java", str(gen),
        "--min-sdk-version", str(min_sdk),
        "--target-sdk-version", str(target_sdk),
        "--auto-add-overlay",
    ]
    assets = proj / "assets"
    if assets.is_dir():
        link_cmd += ["-A", str(assets)]
    link_cmd += link_inputs
    _run(link_cmd)

    # 3) javac: sources + generated R.java
    sources = sorted(str(p) for p in (proj / "src").rglob("*.java")) if (proj / "src").is_dir() else []
    sources += sorted(str(p) for p in gen.rglob("*.java"))
    if not sources:
        raise BuildError("no .java files found in src/ (the project has no code to compile)")
    argfile = build / "sources.txt"
    argfile.write_text("\n".join(f'"{s}"' for s in sources), encoding="utf-8")

    classpath = [tools["android_jar"]]
    libs = proj / "libs"
    if libs.is_dir():
        classpath += [str(p) for p in libs.glob("*.jar")]

    _run(
        [
            tools["javac"], "-source", "8", "-target", "8", "-Xlint:-options", "-nowarn",
            "-bootclasspath", tools["android_jar"],
            "-classpath", os.pathsep.join(classpath),
            "-d", str(classes),
            f"@{argfile}",
        ]
    )

    # 4) d8: class files -> classes.dex
    class_files = sorted(str(p) for p in classes.rglob("*.class"))
    if not class_files:
        raise BuildError("javac produced no .class files")
    _run(
        [
            tools["d8"], f"-JXmx{D8_HEAP}", "--release", "--min-api", str(min_sdk),
            "--lib", tools["android_jar"], "--output", str(dex),
        ]
        + class_files
    )
    dex_file = dex / "classes.dex"
    if not dex_file.exists():
        raise BuildError("d8 did not produce classes.dex")

    # 5) put classes.dex into the apk
    unsigned = build / "unsigned.apk"
    shutil.copyfile(base_apk, unsigned)
    with zipfile.ZipFile(unsigned, "a", zipfile.ZIP_DEFLATED) as zf:
        zf.write(dex_file, "classes.dex")

    # 6) align + sign
    aligned = build / "aligned.apk"
    _run([tools["zipalign"], "-f", "4", str(unsigned), str(aligned)])
    keystore = _keystore(build, tools)
    out_path = _resolve(output) if output else build / f"{proj.name}-signed.apk"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    _run(
        [
            tools["apksigner"], "sign",
            "--ks", str(keystore), "--ks-pass", "pass:android", "--key-pass", "pass:android",
            "--ks-key-alias", "androiddebugkey",
            "--out", str(out_path), str(aligned),
        ]
    )

    # 7) verify and describe
    verify = _run([tools["apksigner"], "verify", "--print-certs", str(out_path)])
    badging = _run([tools["aapt2"], "dump", "badging", str(out_path)])
    info = []
    for line in badging.splitlines():
        if line.startswith(("package:", "application-label", "sdkVersion", "targetSdkVersion", "launchable-activity")):
            info.append("  " + line.strip())
    size_kb = out_path.stat().st_size / 1024
    return (
        f"BUILD OK\napk: {out_path}\nsize: {size_kb:.0f} KB\n"
        + "\n".join(info)
        + f"\nverified: {'yes' if 'Verifies' in verify or verify.strip() else 'no'}\n"
        + f"install: adb install -r {out_path}"
    )


# --------------------------------------------------------------------------- #
# project templates
# --------------------------------------------------------------------------- #
HELLO_LAYOUT = """<?xml version="1.0" encoding="utf-8"?>
<LinearLayout xmlns:android="http://schemas.android.com/apk/res/android"
    android:layout_width="match_parent"
    android:layout_height="match_parent"
    android:orientation="vertical"
    android:gravity="center"
    android:padding="24dp">

    <TextView
        android:id="@+id/text"
        android:layout_width="wrap_content"
        android:layout_height="wrap_content"
        android:textSize="22sp"
        android:text="@string/hello" />

    <Button
        android:id="@+id/button"
        android:layout_width="wrap_content"
        android:layout_height="wrap_content"
        android:layout_marginTop="16dp"
        android:text="@string/tap" />
</LinearLayout>
"""

HELLO_ACTIVITY = """package {package};

import android.app.Activity;
import android.os.Bundle;
import android.view.View;
import android.widget.Button;
import android.widget.TextView;

public class MainActivity extends Activity {{
    private int count = 0;

    @Override
    protected void onCreate(Bundle savedInstanceState) {{
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);

        final TextView text = (TextView) findViewById(R.id.text);
        Button button = (Button) findViewById(R.id.button);
        button.setOnClickListener(new View.OnClickListener() {{
            @Override
            public void onClick(View v) {{
                count++;
                text.setText("عدد الضغطات: " + count);
            }}
        }});
    }}
}}
"""

WEBVIEW_ACTIVITY = """package {package};

import android.app.Activity;
import android.os.Bundle;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

public class MainActivity extends Activity {{
    @Override
    protected void onCreate(Bundle savedInstanceState) {{
        super.onCreate(savedInstanceState);
        WebView web = new WebView(this);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setAllowFileAccess(true);
        web.setWebViewClient(new WebViewClient());
        web.loadUrl("file:///android_asset/index.html");
        setContentView(web);
    }}

    @Override
    public void onBackPressed() {{
        super.onBackPressed();
    }}
}}
"""

WEBVIEW_HTML = """<!DOCTYPE html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{app_name}</title>
<style>
  body{{margin:0;font-family:system-ui,Tahoma,sans-serif;background:#0f1115;color:#e7ebf3;
       display:flex;flex-direction:column;align-items:center;justify-content:center;height:100vh;gap:14px}}
  h1{{font-size:22px;margin:0}}
  button{{font:inherit;padding:12px 22px;border-radius:12px;border:0;background:#5b8cff;color:#fff}}
</style>
</head>
<body>
  <h1>{app_name}</h1>
  <p id="out">اضغط الزر</p>
  <button onclick="document.getElementById('out').textContent='مرحبا من التطبيق!'">اضغط</button>
</body>
</html>
"""

MANIFEST = """<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android"
    package="{package}">

    <uses-permission android:name="android.permission.INTERNET" />

    <application
        android:label="@string/app_name"
        android:allowBackup="true"
        android:supportsRtl="true">
        <activity android:name=".MainActivity" android:exported="true">
            <intent-filter>
                <action android:name="android.intent.action.MAIN" />
                <category android:name="android.intent.category.LAUNCHER" />
            </intent-filter>
        </activity>
    </application>
</manifest>
"""


def new_android_project(path: str = "app", app_name: str = "My App", package: str = "com.example.myapp",
                        template: str = "hello") -> str:
    """Create a minimal, buildable Android project (template: 'hello' or 'webview')."""
    template = (template or "hello").lower()
    if template not in {"hello", "webview"}:
        raise BuildError("template must be 'hello' or 'webview'")
    if not package or "." not in package or " " in package:
        raise BuildError("package must look like com.example.myapp")

    proj = _resolve(path)
    src_dir = proj / "src" / pathlib.Path(*package.split("."))
    (proj / "res" / "values").mkdir(parents=True, exist_ok=True)
    src_dir.mkdir(parents=True, exist_ok=True)

    (proj / "AndroidManifest.xml").write_text(MANIFEST.format(package=package), encoding="utf-8")

    strings = (
        '<?xml version="1.0" encoding="utf-8"?>\n<resources>\n'
        f'    <string name="app_name">{app_name}</string>\n'
    )
    if template == "hello":
        strings += '    <string name="hello">مرحبا بالعالم</string>\n    <string name="tap">اضغط</string>\n'
        (proj / "res" / "layout").mkdir(parents=True, exist_ok=True)
        (proj / "res" / "layout" / "activity_main.xml").write_text(HELLO_LAYOUT, encoding="utf-8")
        (src_dir / "MainActivity.java").write_text(HELLO_ACTIVITY.format(package=package), encoding="utf-8")
    else:
        (proj / "assets").mkdir(parents=True, exist_ok=True)
        (proj / "assets" / "index.html").write_text(WEBVIEW_HTML.format(app_name=app_name), encoding="utf-8")
        (src_dir / "MainActivity.java").write_text(WEBVIEW_ACTIVITY.format(package=package), encoding="utf-8")
    strings += "</resources>\n"
    (proj / "res" / "values" / "strings.xml").write_text(strings, encoding="utf-8")

    return (
        f"Created Android project ({template}) at {proj}\n"
        f"  AndroidManifest.xml  package={package}\n"
        f"  src/{'/'.join(package.split('.'))}/MainActivity.java\n"
        f"  res/values/strings.xml\n"
        + ("  res/layout/activity_main.xml\n" if template == "hello" else "  assets/index.html\n")
        + "Next: build_apk with project_dir pointing at this folder."
    )
