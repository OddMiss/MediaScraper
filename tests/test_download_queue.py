from pathlib import Path

from download_queue import DownloadQueue


def test_unfinished_task_is_recovered_after_restart(tmp_path: Path) -> None:
    path = tmp_path / "download_tasks.sqlite3"
    first_queue = DownloadQueue(path)
    task_id = first_queue.enqueue_or_get_active(
        chat_id=-1001,
        message_id=12,
        source_url="https://www.bilibili.com/video/BV1example",
        platform="bilibili",
        title_hint="example title",
    )
    first_queue.mark_running(task_id)

    restarted_queue = DownloadQueue(path)
    recovered = restarted_queue.recoverable_tasks()

    assert len(recovered) == 1
    assert recovered[0].id == task_id
    assert recovered[0].title_hint == "example title"
    assert recovered[0].attempts == 1


def test_duplicate_active_link_reuses_one_task(tmp_path: Path) -> None:
    queue = DownloadQueue(tmp_path / "download_tasks.sqlite3")
    arguments = {
        "chat_id": -1001,
        "message_id": 12,
        "source_url": "https://xhslink.cn/o/example",
        "platform": "xiaohongshu",
        "title_hint": None,
    }

    first = queue.enqueue_or_get_active(**arguments)
    second = queue.enqueue_or_get_active(**arguments)

    assert first == second


def test_completed_task_is_not_recovered(tmp_path: Path) -> None:
    queue = DownloadQueue(tmp_path / "download_tasks.sqlite3")
    task_id = queue.enqueue_or_get_active(
        chat_id=-1001,
        message_id=12,
        source_url="https://www.bilibili.com/video/BV1example",
        platform="bilibili",
        title_hint=None,
    )
    queue.mark_completed(task_id)

    assert queue.recoverable_tasks() == []
    assert not queue.has_active_tasks()
