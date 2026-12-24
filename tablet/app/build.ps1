# 小米平板 NEXUS 监控 App 一键打包脚本（不依赖 Gradle）
$ErrorActionPreference = "Stop"
$env:Path = "C:\Program Files\Java\jdk-17\bin;" + $env:Path   # keytool 不在这台机器的 PATH 里，补上
$sdk  = "C:\Users\ao'ao'ao'ao'ao'\AppData\Local\Android\Sdk"
$bt   = Join-Path $sdk "build-tools\34.0.0"
$jar  = Join-Path $sdk "platforms\android-33\android.jar"
$app  = "D:\tengxun\2026-12-23-23-53-03\tablet\app"
$build = Join-Path $app "build"

if (Test-Path $build) { Remove-Item $build -Recurse -Force }
New-Item -ItemType Directory -Force -Path $build, "$build\gen", "$build\classes", "$build\dex" | Out-Null

Write-Host "[1/7] 生成图标"
python "$app\gen_icon.py"

Write-Host "[2/7] aapt2 编译资源"
& "$bt\aapt2.exe" compile --dir "$app\res" -o "$build\res.zip"

Write-Host "[3/7] aapt2 链接资源与清单"
& "$bt\aapt2.exe" link -o "$build\base.apk" -I $jar --manifest "$app\AndroidManifest.xml" -R "$build\res.zip" --java "$build\gen" --auto-add-overlay --min-sdk-version 29 --target-sdk-version 33

Write-Host "[4/7] javac 编译 Java"
$javaFiles = @(Get-ChildItem "$app\src" -Recurse -Filter *.java | ForEach-Object { $_.FullName })
& javac -encoding UTF-8 -source 8 -target 8 -Xlint:-options -bootclasspath $jar -d "$build\classes" $javaFiles
if ($LASTEXITCODE -ne 0) { throw "javac failed" }

Write-Host "[5/7] d8 转 dex"
$classFiles = @(Get-ChildItem "$build\classes" -Recurse -Filter *.class | ForEach-Object { $_.FullName })
& "$bt\d8.bat" --lib $jar --output "$build\dex" --min-api 29 $classFiles
if ($LASTEXITCODE -ne 0) { throw "d8 failed" }

python "$app\add_dex.py" "$build\base.apk" "$build\dex\classes.dex" "$build\unsigned.apk"

Write-Host "[6/7] zipalign 对齐"
& "$bt\zipalign.exe" -f 4 "$build\unsigned.apk" "$build\aligned.apk"

Write-Host "[7/7] 签名"
$ks = "$app\debug.keystore"
if (-not (Test-Path $ks)) {
    & keytool -genkeypair -keystore $ks -alias wb -keyalg RSA -keysize 2048 -validity 10000 -storepass android -keypass android -dname "CN=WB, O=WB, C=CN" 2>&1 | Out-Null
}
& "$bt\apksigner.bat" sign --ks $ks --ks-pass pass:android --key-pass pass:android --out "$app\app.apk" "$build\aligned.apk"
if ($LASTEXITCODE -ne 0) { throw "sign failed" }
& "$bt\apksigner.bat" verify "$app\app.apk"
$kb = [math]::Round((Get-Item "$app\app.apk").Length / 1KB, 1)
Write-Host "BUILD OK -> $app\app.apk ($kb KB)"
