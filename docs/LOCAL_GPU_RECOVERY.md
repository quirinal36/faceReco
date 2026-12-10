# Local GPU Recovery

Status: GPU inference restored (2026-11-20). The local wheel is installed in `.venv312`.

## Environment

- Host: Jetson Orin, L4T R39.2.1, CUDA 13.2, Python 3.12.3.
- Runtime environment: `.venv312` (system packages are visible).
- Source: `~/Documents/builds/facereco-onnxruntime-1.30.0`.
- Source tag: `v1.30.0`, commit `f2c39fe2f838cf35ce7da92824f5a5e3ee6e88a7`.
- Build command: `bash scripts/build-jetson-runtime.sh`.
- Build log: `<source>/recovery-build.log`.
- Expected wheel directory: `<source>/build/Linux/Release/dist/`.
- Package inventory: `<source>/python-packages-before-gpu-install.txt`.

The PyPI ARM64 1.30.0 wheel listed CUDA but failed actual detector inference
with `cudaErrorNoKernelImageForDevice`. It was removed. This source build targets
Orin SM 87, CUDA only, standard ONNX operators (no contrib/ML operators).
All five installed Buffalo L models use standard ONNX operators.

The build script applies two small source patches:

- `scripts/patches/onnxruntime-1.30-attention-sentinel.patch`: expose the
  Attention mask sentinel even when the optional CUTLASS attention
  implementation is disabled. Upstream 1.30.0 references that constant outside
  its original feature guard.
- `scripts/patches/onnxruntime-1.30-fused-activation-link.patch`: with
  `--disable_contrib_ops`, upstream drops `contrib_ops/cpu/fused_activation.cc`
  although the standard CPU FP16 Conv kernel still calls
  `GetFusedActivationAttr`, so the final `libonnxruntime.so` link fails with an
  undefined reference. The patch keeps that one helper in the providers library.

## Build result (2026-11-20)

- Wheel: `~/Documents/builds/wheels/onnxruntime_gpu-1.30.0-cp312-cp312-linux_aarch64.whl`
  (SHA-256 `79d71e86b6f07e852e16eb502bcf6dc807c1c4c4f2782b1fb647ead7a68a44a7`,
  checksum file next to it). Install with
  `.venv312/bin/python -m pip install --no-deps <wheel>`.
- Build time on the Orin Nano (8 GB, `--parallel 1`): roughly 9 hours of
  compile time. Re-running cmake regenerates the ONNX protobuf headers, which
  forces a near-full recompile including every CUDA kernel, so avoid touching
  the cmake configuration once a build is underway.
- `backend/tools/check_gpu_runtime.py` passes; all five Buffalo L models load on
  `CUDAExecutionProvider` and `FaceAnalysis.get()` takes about 40-50 ms per
  640x480 frame after warm-up.
- `.venv312` sees the system site-packages, and Debian's
  `matplotlib-3.6.3-nspkg.pth` registers the system `mpl_toolkits` ahead of the
  venv's matplotlib 3.10.8, which breaks `insightface` import
  (`No module named matplotlib.tri.triangulation`). Fixed locally with
  `.venv312/lib/python3.12/site-packages/mpl_toolkits/__init__.py` plus
  `aaa_mpl_toolkits_local.pth` (`import mpl_toolkits`) so the venv copy wins.
  Recreating the venv requires redoing this.

Backend dependencies were restored using `backend/requirements.txt`, excluding
its prebuilt `onnxruntime-gpu` requirement. Pandas 2.2.3 was installed locally
because the visible system pandas binary was incompatible with NumPy 2.2.6.
System CUDA libraries and system Python packages were not replaced.

## Remaining Verification

1. Verify Electron startup, PIN login, and the camera dashboard using `.venv312`
   with a camera attached (no `/dev/video*` device was present on 2026-11-20, so
   `/api/camera/stream` returned 500 "카메라 ID 0를 열 수 없습니다").
2. Register a real face through the UI and confirm a webhook check-in reaches
   Edu Manager.

## Tests

- Camera stream tests: 4 passed, including initialization failure and retry.
- Electron proxy/PIN test: passed.
- Python dependency check: passed.
- Extended API and camera tests: 37 passed, 3 failed.
- All 3 failures reproduced on unchanged HEAD `33bc614` in an isolated checkout:
  upload test returns 422, Edu Manager routes lack explicit policy entries,
  and a lifespan test references removed `get_attendance_db`.

Electron now defaults to `.venv312/bin/python`; `FACERECO_PYTHON` can explicitly
select another prepared interpreter. Failed recognizer initialization now
returns HTTP 503 instead of streaming frames with repeated NoneType errors.
