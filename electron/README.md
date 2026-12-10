# Local Electron app

For local development, run `npm run electron` and enter PIN `142536` at the
access prompt. Electron creates backend credentials automatically in
`local-credentials.json` in its user-data directory (owner-only permissions).
Existing valid full-length token environment variables or token files take precedence.
Missing or short token environment values (including a six-digit PIN) are replaced
with the saved backend credentials in local development. The PIN
is accepted only by the Electron loopback proxy in development mode; the backend
still requires full-length tokens. Five incorrect PIN attempts pause PIN access
for 30 seconds. Restart the app after updating its source.

Run `npm run build:electron`, then launch `dist/FaceReco-linux-arm64/FaceReco.sh`
(on another architecture the directory suffix follows `process.arch`).

The app bundles the production frontend and the installed Electron runtime.
It serves the UI on a loopback-only ephemeral port and proxies `/api` and `/data`
to the local face-recognition backend. No Vite server or HTTPS certificate is needed.

This is a build for this workstation, not a standalone distribution for another PC.
`resources/app/runtime.json` records the project directory. Keep that directory,
`.venv312`, and the downloaded InsightFace models in place. Registered faces and
attendance continue to use `backend/data`.

The default backend interpreter is `.venv312/bin/python`. Set `FACERECO_PYTHON`
to an absolute interpreter path only when selecting another prepared GPU environment.
The Jetson recovery build script is `scripts/build-jetson-runtime.sh`; its source,
build cache, and log live in `~/Documents/builds/facereco-onnxruntime-1.30.0`.
After installing its wheel, verify real GPU execution with
`.venv312/bin/python backend/tools/check_gpu_runtime.py` before launching the app.
The local build targets CUDA on Orin SM 87 and the standard ONNX operators used
by Buffalo models; it does not include TensorRT or contrib/ML operators.

If a matching backend is already running on port 8000, the app reuses it and leaves
it running when closed. Otherwise it starts the backend with the project's Python
and stops that child process on exit. Backend logs are written to `backend.log`
in Electron's user-data directory. `--demo` explicitly selects camera-only demo mode.

Window mode flags (pass after `--`, e.g. `npm run electron -- --kiosk`):

- `--fullscreen` starts fullscreen; `F11` toggles back to a window.
- `--kiosk` starts in kiosk mode for an unattended check-in station; `F11` does
  not leave it, quit with `Alt+F4`.

The launcher uses the existing project's `--no-sandbox` runtime option for this
Linux setup; renderer Node integration is disabled and media access is restricted
to the app's local origin.

`npm run electron` also works from SSH or a remote terminal when the same user
has an active local desktop session. If display variables are missing, the launcher
uses that desktop session’s display and authentication environment. The window
appears on the device desktop. Without a desktop login, it reports an actionable
error instead of starting Electron with no display.
