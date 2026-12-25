"""Uploads one file, continuing from the last byte Meta received if the connection drops."""
import logging
import time
from pathlib import Path

from ..errors import TransientError

log = logging.getLogger("uploader")


def upload(meta, video_id: str, path: Path, tries=4, sleep=time.sleep):
    size, offset = Path(path).stat().st_size, 0
    for n in range(tries):
        try:
            return meta.upload(video_id, path, offset)
        except TransientError as e:
            if n == tries - 1:
                raise
            sleep(5 * 2 ** n)
            try:
                got = meta.status(video_id)["uploaded"]
            except TransientError:
                got = 0
            if got >= size:
                return None
            offset = max(0, got)
            log.warning("upload interrupted (%s), resuming at %d of %d bytes", type(e).__name__, offset, size)
