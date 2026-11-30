"""Open Douyin for one-time manual login and save cookies automatically."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from douyin_profile_batch import DouyinProfileBatchDownloader

LOGIN_URL = "https://www.douyin.com/"
POLL_SECONDS = 2
DEFAULT_TIMEOUT_SECONDS = 10 * 60
SESSION_COOKIE_NAMES = {"sessionid", "sid_tt", "sid_guard"}


def has_login_session(cookies: dict[str, str]) -> bool:
    """Anonymous visitors have tracking cookies but no authenticated session."""
    return bool(SESSION_COOKIE_NAMES.intersection(cookies))


async def capture(output: Path, timeout_seconds: int) -> None:
    try:
        from playwright.async_api import async_playwright
    except ImportError as exc:  # pragma: no cover - depends on local optional dependency
        raise RuntimeError("缺少浏览器组件，请先安装 playwright。") from exc

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=False)
        context = await browser.new_context()
        page = await context.new_page()
        try:
            await page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=60_000)
            elapsed = 0
            while elapsed < timeout_seconds:
                cookies = {
                    item["name"]: item["value"]
                    for item in await context.cookies()
                    if item.get("domain", "").lstrip(".").endswith("douyin.com")
                }
                if has_login_session(cookies):
                    output.parent.mkdir(parents=True, exist_ok=True)
                    output.write_text(
                        json.dumps(cookies, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
                    print(f"Douyin login saved to {output}")
                    return
                await asyncio.sleep(POLL_SECONDS)
                elapsed += POLL_SECONDS
            raise TimeoutError("等待抖音登录超时，请重新启动登录助手。")
        finally:
            await context.close()
            await browser.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Save a local Douyin login for profile batches.")
    parser.add_argument(
        "--output",
        type=Path,
        default=DouyinProfileBatchDownloader().cookie_path(),
        help="Local cookie JSON path",
    )
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_SECONDS)
    args = parser.parse_args()
    asyncio.run(capture(args.output, max(args.timeout, POLL_SECONDS)))


if __name__ == "__main__":
    main()
