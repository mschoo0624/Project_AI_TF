"""File-versioned JSON loading; callers receive independent mutable values."""
from copy import deepcopy
from functools import lru_cache
import json
from pathlib import Path


@lru_cache(maxsize=32)
def _load(path: str, modified: int, size: int):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def load_json(path: Path):
    path = path.resolve()
    stat = path.stat()
    return deepcopy(_load(str(path), stat.st_mtime_ns, stat.st_size))
