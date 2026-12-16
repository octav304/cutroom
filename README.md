# Cutroom Desktop with local CUDA transcription

This project wraps the existing Cutroom HTML interface in a small Windows desktop shell and adds a local Faster-Whisper service.
It does not use a cloud GPU, paid transcription API, or subscription.

## Target PC

- Windows 11 x64
- NVIDIA driver supporting CUDA 12
- NVIDIA GPU with at least 4 GB VRAM recommended for Large-v3-Turbo; this is a tight fit on some laptop configurations
- 16 GB system RAM recommended
- Internet connection for the one-time Whisper model download on first transcription

## What the installer contains

- Cutroom HTML interface, running inside Electron/Chromium
- Embedded Python 3.12 runtime, so the user does not install Python
- Faster-Whisper and CTranslate2
- NVIDIA cuBLAS 12 and cuDNN 9 runtime libraries
- A background service that starts and stops with Cutroom

The Large-v3-Turbo model weights are downloaded once on first use to `%APPDATA%\Cutroom\models` (about 1.6 GB). They are not included in the installer, keeping the installer smaller. All audio transcription then runs locally. No audio is sent to a cloud service.

The app processes the full video audio in consecutive five-minute sections with five-second overlap. It runs one model inference at a time to avoid exhausting the laptop GPU's VRAM. Audio decoding for each section is prepared in the background when the browser decoder supports the file.

## Build

The installer is built on a Windows x64 GitHub Actions runner. It uses Python 3.12, Node.js 22, and Inno Setup 6.

```powershell
python packaging/build_windows.py --work C:\cutroom-build --out C:\cutroom-out
```

The output is a multi-part installer: `Cutroom-Setup.exe` and, when needed, `Cutroom-Setup-1.bin`, etc. Keep every part in the same folder before running the EXE.

## Local development

Install Python 3.12, Node.js 22, and the dependencies in `engine/requirements.txt`, then run Electron from `desktop` with `npm install` and `npm start`. The production installer uses the embedded runtime and does not require these developer tools on the user's PC.

## Current limitations

- The installer build smoke test checks Python, Faster-Whisper and CTranslate2 imports. GitHub-hosted Windows runners do not provide an NVIDIA GPU, so the CI job cannot prove CUDA execution on an RTX 3050.
- Actual CUDA compatibility and transcription speed must be verified on the target laptop.
- First launch needs internet access to download the model weights once.
- Cutroom's existing video/audio extraction path still uses the browser decoding layer. If the file's audio codec cannot be decoded directly, the existing compatibility fallback may process it more slowly.
