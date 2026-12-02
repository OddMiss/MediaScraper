"""One-shot isolated worker that resolves and downloads a single media link."""

from __future__ import annotations

import faulthandler
import json
import logging
import sys
import traceback
from pathlib import Path
from typing import Any

from media_types import DownloadedMedia, SourceError, TransientSourceError
from source_catalog import create_source_registry


def _configure_logging(path: Path) -> object:
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = path.open("a", encoding="utf-8")
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[logging.StreamHandler(stream)],
        force=True,
    )
    faulthandler.enable(stream, all_threads=True)
    return stream


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    temporary = path.with_suffix(f"{path.suffix}.tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as stream:
        json.dump(payload, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    temporary.replace(path)


def _serialize(media: DownloadedMedia) -> dict[str, Any]:
    return {
        "kind": media.kind.value,
        "path": str(media.path),
        "title": media.title,
        "source_url": media.source_url,
        "provider": media.provider,
        "provider_notice": media.provider_notice,
        "notice": media.notice,
    }


def run(request_path: Path) -> int:
    request = json.loads(request_path.read_text(encoding="utf-8"))
    result_path = Path(str(request["result_path"]))
    log_path = Path(str(request["log_path"]))
    log_stream = _configure_logging(log_path)
    logger = logging.getLogger("media_worker")
    try:
        url = str(request["url"])
        destination = Path(str(request["destination"]))
        title_hint = request.get("title_hint")
        if title_hint is not None:
            title_hint = str(title_hint)
        logger.info("Worker started task_id=%s", request.get("task_id", "unknown"))
        media = create_source_registry().download(url, destination, title_hint)
        _write_json(result_path, {"status": "success", "media": [_serialize(item) for item in media]})
        logger.info("Worker completed files=%s", [item.path.name for item in media])
        return 0
    except TransientSourceError as exc:
        logger.warning("Worker transient source failure: %s", exc)
        _write_json(result_path, {"status": "transient_source_error", "reason": str(exc)})
        return 0
    except SourceError as exc:
        logger.warning("Worker source failure: %s", exc)
        _write_json(result_path, {"status": "source_error", "reason": str(exc)})
        return 0
    except Exception as exc:
        logger.exception("Worker unexpected failure")
        _write_json(
            result_path,
            {
                "status": "unexpected_error",
                "reason": f"{exc.__class__.__name__}: {exc}",
                "traceback": traceback.format_exc(),
            },
        )
        return 1
    finally:
        faulthandler.disable()
        log_stream.close()


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: media_worker.py <request-json>", file=sys.stderr)
        return 2
    try:
        return run(Path(sys.argv[1]))
    except Exception:
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
