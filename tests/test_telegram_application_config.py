import bot
from telegram.ext import CommandHandler


def test_polling_keeps_spare_connections_for_recovery() -> None:
    application = bot.build_application("123:ABC")
    request = application.bot._request[0]
    pool = request._client._transport._pool

    assert pool._max_connections == bot.TELEGRAM_GET_UPDATES_CONNECTION_POOL_SIZE
    assert request._client.timeout.pool == bot.TELEGRAM_GET_UPDATES_POOL_TIMEOUT_SECONDS
    command_names = {
        next(iter(handler.commands))
        for handler in application.handlers[0]
        if isinstance(handler, CommandHandler)
    }
    assert {"mp3", "ffmpeg"}.issubset(command_names)


def test_polling_restart_keeps_the_event_loop_open() -> None:
    class FakeApplication:
        kwargs: dict[str, object]

        def run_polling(self, **kwargs: object) -> None:
            self.kwargs = kwargs

    application = FakeApplication()

    bot.run_application(application)  # type: ignore[arg-type]

    assert application.kwargs["close_loop"] is False
    assert application.kwargs["bootstrap_retries"] == -1


def test_post_initialize_registers_recovery_job_without_creating_a_task() -> None:
    class FakeJobQueue:
        callback: object | None = None
        kwargs: dict[str, object] | None = None

        def run_once(self, callback: object, **kwargs: object) -> None:
            self.callback = callback
            self.kwargs = kwargs

    class FakeApplication:
        job_queue = FakeJobQueue()

    import asyncio

    asyncio.run(bot.post_initialize(FakeApplication()))  # type: ignore[arg-type]

    assert FakeApplication.job_queue.callback is bot._run_startup_download_recovery
    assert FakeApplication.job_queue.kwargs == {
        "when": 0,
        "name": "startup-download-recovery",
    }
