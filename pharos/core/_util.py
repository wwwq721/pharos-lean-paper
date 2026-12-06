"""UTC timestamps and append-only JSONL I/O."""

from __future__ import annotations

import codecs
import hashlib
import json
import math
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator
from pharos.platform import file_lock


def decode_json(value: bytes | str) -> Any:
    """Read one unambiguous JSON value with finite numbers at every depth."""
    def unique_fields(pairs):
        result = {}
        for key, item in pairs:
            if key in result:
                raise ValueError("Duplicate JSON field")
            result[key] = item
        return result

    def finite_float(number):
        result = float(number)
        if not math.isfinite(result):
            raise ValueError("Non-finite JSON number")
        return result

    return json.loads(value, object_pairs_hook=unique_fields, parse_float=finite_float,
                      parse_constant=finite_float)


def checked_id(value, length, name):
    if not isinstance(value, str) or not re.fullmatch(f'[0-9a-f]{{{length}}}', value):
        raise ValueError(f'Invalid {name}: expected {length} lowercase hexadecimal characters')
    return value


def data_path(root: Path, name: str | Path) -> Path:
    path = Path(name).expanduser()
    path = (path if path.is_absolute() else root / path).resolve()
    if not path.is_relative_to(root):
        raise ValueError('Path must remain inside the Pharos data root')
    return path


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def utf8_text(data: bytes) -> str:
    """Match Path.read_text's UTF-8 and universal newline rules when bytes were needed too."""
    return data.decode('utf-8').replace('\r\n', '\n').replace('\r', '\n')


def append_jsonl(path: Path, payload: Dict[str, Any], *, deadline: float | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(payload, ensure_ascii=False) + "\n"
    with file_lock(path.with_name(path.name + ".lock"), deadline=deadline) as acquired:
        if not acquired:
            raise TimeoutError('Journal write lock is busy')
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line)


def atomic_text(path: Path, text: str) -> None:
    """Publish one complete text version so readers do not see a partial file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def iter_jsonl(path: Path) -> Iterator[Dict[str, Any]]:
    if not path.exists():
        return
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict):
                yield payload


def read_jsonl(path: Path) -> list:
    return list(iter_jsonl(path))


def page_size(offset, limit, maximum):
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= maximum:
        raise ValueError(f'offset must be nonnegative and limit must be between 1 and {maximum}')


def text_page(text, offset, limit):
    return page_metadata(text[offset:offset + limit], len(text), offset, limit)


def page_metadata(text, length, offset, limit):
    more = offset + limit < length
    return {'text': text, 'length': length, 'offset': offset, 'limit': limit,
            'truncated': more, 'next_offset': offset + limit if more else None}


def stream_fingerprint(stream, prefix=b''):
    hasher = hashlib.sha256(prefix)
    size = len(prefix)
    for chunk in iter(lambda: stream.read(1 << 20), b''):
        hasher.update(chunk)
        size += len(chunk)
    return hasher.hexdigest(), size


def bound_file_page(path, expected, summary, detail, offset, limit):
    """Hash every byte. An omitted summary selects the first 512 actual source characters."""
    hasher = hashlib.sha256()
    decoder = codecs.getincrementaldecoder('utf-8')()
    length, parts = 0, []
    with path.open('rb') as handle:
        while True:
            chunk = handle.read(1 << 20)
            hasher.update(chunk)
            if detail == 'raw' or summary is None:
                text = decoder.decode(chunk, final=not chunk)
                start = max(0, offset - length)
                end = offset + limit if detail == 'raw' else min(512, offset + limit)
                stop = min(len(text), end - length)
                if start < stop:
                    parts.append(text[start:stop])
                length += len(text)
            if not chunk:
                break
    if hasher.hexdigest() != expected:
        raise ValueError('Evidence bytes differ from the bound SHA-256')
    if detail == 'raw':
        return page_metadata(''.join(parts), length, offset, limit)
    if summary is None:
        return {'representation': 'source_excerpt', 'source_length': length,
                **page_metadata(''.join(parts), min(length, 512), offset, limit)}
    return text_page(summary, offset, limit)
