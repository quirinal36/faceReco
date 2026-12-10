"""Run the installed face detector on CUDA, including a real kernel execution."""

import os
from pathlib import Path

import numpy as np
import onnxruntime as ort


def main():
    root = Path(os.getenv("FACERECO_MODEL_ROOT", "~/.insightface")).expanduser()
    model = root / "models" / "buffalo_l" / "det_10g.onnx"
    print(f"ONNX Runtime: {ort.__version__}", flush=True)
    print(f"Available providers: {ort.get_available_providers()}", flush=True)
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    session = ort.InferenceSession(str(model), sess_options=options, providers=["CUDAExecutionProvider"])
    if "CUDAExecutionProvider" not in session.get_providers():
        raise RuntimeError("CUDA provider did not load; refusing CPU fallback")
    session.disable_fallback()
    frame = np.zeros((1, 3, 640, 640), dtype=np.float32)
    outputs = session.run(None, {session.get_inputs()[0].name: frame})
    if not all(np.isfinite(output).all() for output in outputs):
        raise RuntimeError("Face detector returned non-finite values")
    print(f"CUDA face-detector inference passed ({len(outputs)} outputs)")


if __name__ == "__main__":
    main()
