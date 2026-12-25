"""Downloads the two free local models (depth and voice) once; GitHub Actions then keeps them in its cache."""
import hashlib
import logging
import time

import httpx

from ..errors import PermanentError, TransientError

log = logging.getLogger("models")
_KOKORO = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
FILES = {
    "depth": [("https://github.com/fabio-sim/Depth-Anything-ONNX/releases/download/v2.0.0/depth_anything_v2_vits.onnx",
               "d2b11a11c1d4a12b47608fa65a17ee9a4c605b55ee1730c8e3b526304f2562be")],
    "kokoro": [(_KOKORO + "kokoro-v1.0.int8.onnx", "6e742170d309016e5891a994e1ce1559c702a2ccd0075e67ef7157974f6406cb"),
               (_KOKORO + "voices-v1.0.bin", "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d")],
}


def _sha(path) -> str:
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def ensure(cfg, names=("depth", "kokoro")) -> None:
    cfg.model_dir.mkdir(parents=True, exist_ok=True)
    for url, digest in (f for n in names for f in FILES[n]):
        dst = cfg.model_dir / url.rsplit("/", 1)[1]
        if dst.exists() and _sha(dst) == digest:
            continue
        part = dst.with_suffix(".part")
        for attempt in range(4):
            try:
                with httpx.stream("GET", url, follow_redirects=True, timeout=120) as r:
                    r.raise_for_status()
                    with open(part, "wb") as f:
                        for b in r.iter_bytes(1 << 20):
                            f.write(b)
                break
            except httpx.HTTPError as e:
                if attempt == 3:
                    raise TransientError(f"could not download {dst.name}: {type(e).__name__}") from e
                time.sleep(3 * 2 ** attempt)
        if _sha(part) != digest:
            part.unlink()
            raise PermanentError(f"{dst.name} does not match its known checksum and was deleted")
        part.replace(dst)
        log.info("downloaded %s", dst.name)
