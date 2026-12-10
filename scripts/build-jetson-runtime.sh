#!/usr/bin/env bash
set -euo pipefail

PROJECT_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
SOURCE_ROOT="${FACERECO_ORT_SOURCE:-$HOME/Documents/builds/facereco-onnxruntime-1.30.0}"
export CUDA_HOME=/usr/local/cuda-13.2
export CUDACXX="$CUDA_HOME/bin/nvcc"
export PATH="$PROJECT_ROOT/.venv312/bin:$CUDA_HOME/bin:$PATH"
export LD_LIBRARY_PATH="$CUDA_HOME/lib64:/usr/lib/aarch64-linux-gnu${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

cd "$SOURCE_ROOT"
for PATCH_FILE in \
  "$PROJECT_ROOT/scripts/patches/onnxruntime-1.30-attention-sentinel.patch" \
  "$PROJECT_ROOT/scripts/patches/onnxruntime-1.30-fused-activation-link.patch"; do
  if ! git apply --reverse --check "$PATCH_FILE" 2>/dev/null; then
    git apply --check "$PATCH_FILE"
    git apply "$PATCH_FILE"
  fi
done
# Buffalo models use standard ONNX operators. Exclude unused contrib/ML kernels
# and compile only Orin (SM 87) to keep memory and build time bounded.
python tools/ci_build/build.py \
  --config Release --update --build --build_wheel \
  --build_dir "$SOURCE_ROOT/build/Linux" \
  --parallel 1 --nvcc_threads 1 --skip_tests \
  --cmake_generator Ninja --compile_no_warning_as_error \
  --use_cuda --cuda_home "$CUDA_HOME" \
  --cudnn_home /usr/lib/aarch64-linux-gnu \
  --disable_contrib_ops --disable_ml_ops \
  --cmake_extra_defines CMAKE_CUDA_ARCHITECTURES=87 \
    onnxruntime_BUILD_UNIT_TESTS=OFF \
  2>&1 | tee -a "$SOURCE_ROOT/recovery-build.log"
