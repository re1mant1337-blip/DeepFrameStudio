$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
$modelSource = Join-Path $root 'output\.cache\models\kokoro'
$releaseRoot = Join-Path $root 'release'
$buildDist = Join-Path $releaseRoot 'russian-voice-build'
$appFolder = Join-Path $releaseRoot 'DeepFrameStudio-RussianVoice-Pixabay'
$singleExe = Join-Path $buildDist 'DeepFrameStudio-RussianVoice.exe'
$archive = Join-Path $releaseRoot 'DeepFrameStudio-RussianVoice-Pixabay-Windows.zip'

if (-not (Test-Path -LiteralPath $python)) {
    throw 'Python environment not found. Create .venv and install requirements.txt first.'
}
if (-not (Test-Path -LiteralPath (Join-Path $modelSource 'kokoro-v1.0.int8.onnx'))) {
    throw 'Kokoro model not found in output/.cache/models/kokoro.'
}
$ffmpegSource = Join-Path $root 'ffmpeg'
foreach ($tool in @('ffmpeg.exe', 'ffprobe.exe')) {
    if (-not (Test-Path -LiteralPath (Join-Path $ffmpegSource $tool))) {
        throw "Portable FFmpeg binary not found: $ffmpegSource\$tool"
    }
}

Push-Location $root
try {
    & $python -m PyInstaller --noconfirm --clean --windowed --onefile `
        --name DeepFrameStudio-RussianVoice `
        --distpath $buildDist `
        --workpath (Join-Path $root 'work\pyinstaller-single') `
        --specpath (Join-Path $root 'work') `
        --icon (Join-Path $root 'assets\deepframe.ico') `
        --runtime-hook (Join-Path $root 'build\qt_dll_rthook.py') `
        --add-data "$($root)\assets;assets" `
        --add-data "$($modelSource);output\.cache\models\kokoro" `
        --collect-all kokoro_onnx `
        --collect-all espeakng_loader `
        --collect-all edge_tts `
        --collect-all gtts `
        --collect-all keyring `
        --collect-all win32ctypes `
        --hidden-import soundfile `
        --hidden-import yaml `
        --hidden-import requests `
        --hidden-import keyring.backends.Windows `
        --hidden-import win32ctypes.pywin32 `
        (Join-Path $root 'run_gui.py')
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller failed with exit code $LASTEXITCODE."
    }

    if (-not (Test-Path -LiteralPath $singleExe)) {
        throw 'PyInstaller did not create the standalone executable.'
    }
    New-Item -ItemType Directory -Force -Path $appFolder | Out-Null
    Copy-Item -LiteralPath $singleExe -Destination $appFolder -Force
    $appConfig = Join-Path $root 'config.yaml'
    if (Test-Path -LiteralPath $appConfig) {
        Copy-Item -LiteralPath $appConfig -Destination (Join-Path $appFolder 'config.yaml') -Force
    }
    $bundledFfmpeg = Join-Path $appFolder 'ffmpeg'
    New-Item -ItemType Directory -Force -Path $bundledFfmpeg | Out-Null
    foreach ($tool in @('ffmpeg.exe', 'ffprobe.exe')) {
        Copy-Item -LiteralPath (Join-Path $ffmpegSource $tool) `
            -Destination (Join-Path $bundledFfmpeg $tool) -Force
    }

    @'
DEEPFRAME STUDIO — быстрый старт

1. Распакуйте весь ZIP в отдельную папку.
2. Запустите DeepFrameStudio-RussianVoice.exe.
3. Приложение использует Pixabay API-ключ из config.yaml рядом с EXE. Раздел «Аккаунт и облако» удалён; сценарии и готовые видео хранятся локально.
4. Создайте сценарий вручную или воспользуйтесь генератором: введите тему или выберите случайную, затем проверьте и отредактируйте сцены.
5. Для каждой сцены выберите свой видеоролик либо оставьте поле пустым, чтобы найти сток через Pixabay.
6. Нажмите «Создать видео». Просмотрите результат и сохраните MP4 или ZIP-комплект проекта на компьютер.
7. После входа админа в шапке появится «База данных»; обычным пользователям эта кнопка не показывается. Администратор входит по той же учётной записи; отдельно вводить пароль в окне базы не нужно.

Для русского текста по умолчанию выбран женский нейроголос Светлана Neural (в панели можно выбрать Дмитрия). Edge TTS передаёт таймкоды каждого произнесённого слова для синхронизации субтитров. Английские голоса Kokoro используются для англоязычного текста.

Комплект уже включает Python, модель английского Kokoro, FFmpeg и ffprobe. Для входа, поиска стоковых роликов и русской нейронной озвучки требуется интернет. Если для каждой сцены задан свой видеоролик, Pixabay API-ключ не нужен. Программа не загружает видео на видеохостинги.

Этот личный комплект содержит рабочий API-ключ в config.yaml. Не публикуй архив в открытом доступе и не отправляй его другим людям.

'@ | Set-Content -LiteralPath (Join-Path $appFolder 'START_HERE.txt') -Encoding utf8

    $schemaFolder = Join-Path $appFolder 'database'
    New-Item -ItemType Directory -Force -Path $schemaFolder | Out-Null
    Copy-Item -LiteralPath (Join-Path $root 'database\supabase_schema.sql') `
        -Destination (Join-Path $schemaFolder 'supabase_schema.sql') -Force
    Copy-Item -LiteralPath (Join-Path $root 'database\admin_console.sql') `
        -Destination (Join-Path $schemaFolder 'admin_console.sql') -Force

    if (Test-Path -LiteralPath $archive) {
        Remove-Item -LiteralPath $archive -Force
    }
    Compress-Archive -Path $appFolder -DestinationPath $archive -CompressionLevel Optimal
    Write-Output "Ready: $archive"
    Write-Output "Launcher: $(Join-Path $appFolder 'DeepFrameStudio-RussianVoice.exe')"
}
finally {
    Pop-Location
}

