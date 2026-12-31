import json
from datetime import UTC, datetime, timedelta, timezone
from xml.etree import ElementTree

import httpx
import pytest

from galleryvault.config import Settings
from galleryvault.services import messages
from galleryvault.services.telegram import TelegramNotifier


def _payloads():
    calls = []

    def capture(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.telegram.org"
        assert request.url.path.endswith("/sendMessage")
        payload = json.loads(request.content)
        assert payload["parse_mode"] == "HTML"
        html = ElementTree.fromstring(f"<message>{payload['text']}</message>")
        assert {node.tag for node in html.iter()} <= {"message", "b", "code", "a"}
        visible = "".join(html.itertext())
        assert 1 <= len(visible.encode("utf-16-le")) // 2 <= 4096
        calls.append(payload)
        return httpx.Response(200, json={"ok": True})

    return calls, httpx.MockTransport(capture)


def _title(label, length, mention=""):
    prefix = f"画廊{label}／星海调查记录{mention}／"
    suffix = "晨光档案与远行者的四季风景"
    return prefix + (suffix * length)[: length - len(prefix)]


async def test_telegram_notification_sample_replay():
    calls, transport = _payloads()
    settings = Settings(telegram_bot_token="fixture", telegram_chat_ids=["2", "1"])
    first = [_title(label, size) for label, size in zip("ABCDE", [54, 47, 35, 43, 41], strict=True)]
    middle = [_title(label, size) for label, size in zip("FGH", [46, 44, 39], strict=True)]
    short = _title("I", 41, " @sample ")
    long = _title("J", 62)
    later = _title("K", 51)
    latest = _title("L", 72)

    async with httpx.AsyncClient(transport=transport) as client:
        notifier = TelegramNotifier(settings, client=client)
        await notifier.record_download_outcome("ok", _title("M", 45), "1312")
        assert await notifier.flush_summary()

        for title in first:
            await notifier.record_archive_outcome("ok", title)
        assert len(calls) == 2
        assert await notifier.flush_archive_summary()

        await notifier.record_download_outcome("updated", short, "1001:1002")
        await notifier.record_archive_outcome("ok", short)
        assert await notifier.flush_archive_summary()

        await notifier.send_message(messages.favorites_summary(2, "A", 7, 7))
        await notifier.send_message(messages.favorites_summary(4, "B", 4, 4))

        for title in middle:
            await notifier.record_archive_outcome("ok", title)
        assert await notifier.flush_archive_summary()

        await notifier.record_download_outcome("updated", long, "2001:2002")
        await notifier.record_archive_outcome("ok", long)
        assert await notifier.flush_archive_summary()

        await notifier.record_download_outcome("updated", later, "3001:3002")
        end = datetime(2026, 12, 31, 12, 55, tzinfo=UTC).astimezone(timezone(timedelta(hours=8)))
        await notifier.send_message(messages.download_cooldown("banned", end))
        await notifier.record_download_outcome("ok", latest, "724")
        assert await notifier.flush_summary()

        for title in (latest, later):
            await notifier.record_archive_outcome("ok", title)
        assert await notifier.flush_archive_summary()

    assert [call["chat_id"] for call in calls] == ["1", "2"] * 13
    assert all("reply_markup" not in call for call in calls)
    texts = [call["text"] for call in calls[::2]]
    assert texts[0].splitlines() == ["✅ <b>下载完成</b>", f"{_title('M', 45)}（1312 页）"]
    for text, group in [(texts[1], first), (texts[6], middle), (texts[12], [latest, later])]:
        assert [line for line in text.splitlines() if line.startswith("• ")] == [
            f"• {title}" for title in group
        ]
    assert texts[2].splitlines() == [
        "🔄 <b>画廊已更新</b>", short, "gid <code>1001</code> → <code>1002</code>",
    ]
    assert texts[3].endswith(short)
    assert "A（#2）\n新增 <b>7</b> · 入队 <b>7</b>" in texts[4]
    assert "B（#4）\n新增 <b>4</b> · 入队 <b>4</b>" in texts[5]
    assert texts[7].splitlines()[1] == long and texts[8].endswith(long)
    assert texts[9].splitlines()[1] == later
    assert texts[10] == (
        "🚨 <b>ExHentai IP 被封禁 · 已暂停访问</b>\n预计 12-31 20:55 UTC+08:00 自动恢复"
    )
    assert texts[11].endswith(f"{latest}（724 页）")


@pytest.mark.parametrize("kind", ["download", "archive"])
async def test_mixed_notification_sends_failures_first(kind):
    calls, transport = _payloads()
    settings = Settings(telegram_bot_token="fixture", telegram_chat_ids=["1"])
    title = "长" * 117 + "<&>尾"

    async with httpx.AsyncClient(transport=transport) as client:
        notifier = TelegramNotifier(settings, client=client)
        record, flush = (
            (notifier.record_download_outcome, notifier.flush_summary)
            if kind == "download"
            else (notifier.record_archive_outcome, notifier.flush_archive_summary)
        )
        await record("ok", "成功甲")
        await record("fail", "失败乙")
        await record("ok", title)
        await record("fail", "失败丁", "错误<&>")
        assert not calls
        assert await flush()

    assert len(calls) == 1
    text = calls[0]["text"]
    assert text.index("失败明细") < text.index("已完成")
    assert [line for line in text.splitlines() if line.startswith("• ")] == [
        "• 失败乙", "• 失败丁 · 错误&lt;&amp;&gt;", "• 成功甲", f"• {'长' * 117}&lt;&amp;…",
    ]


@pytest.mark.parametrize("size", [145, 512, 513])
async def test_single_notification_title_limit(size):
    calls, transport = _payloads()
    settings = Settings(telegram_bot_token="fixture", telegram_chat_ids=["1"])
    title = "🌙" * (size - 4) + "<&>尾"
    expected = title if size <= 512 else title[:511] + "…"

    async with httpx.AsyncClient(transport=transport) as client:
        notifier = TelegramNotifier(settings, client=client)
        for kind, detail in [("ok", None), ("fail", "超时"), ("fail", messages.GONE_DETAIL)]:
            await notifier.record_download_outcome(kind, title, detail)
            assert await notifier.flush_summary()
        await notifier.record_download_outcome("updated", title, "1001:1002")
        for kind in ("ok", "fail"):
            await notifier.record_archive_outcome(kind, title)
            assert await notifier.flush_archive_summary()

    assert len(calls) == 6
    for call in calls:
        text = call["text"]
        assert "&lt;&amp;" in text
        assert expected in "".join(ElementTree.fromstring(f"<message>{text}</message>").itertext())


async def test_telegram_notification_payload_bounds_and_errors():
    calls, transport = _payloads()
    settings = Settings(telegram_bot_token="fixture", telegram_chat_ids=["1"])
    url = "https://example.test/view?a=1&b=2"
    huge = "🌙<&" * 5000

    async with httpx.AsyncClient(transport=transport) as client:
        notifier = TelegramNotifier(settings, client=client)
        await notifier.record_download_outcome("ok", huge)
        assert await notifier.flush_summary()
        for i in range(25):
            await notifier.record_download_outcome("ok", f"{i} {huge}")
            await notifier.record_download_outcome("fail", f"失败 {i}", huge)
        await notifier.record_download_outcome("fail", "", f"<tag> {url}\n超时")
        assert await notifier.flush_summary()
        await notifier.send_message(messages.scan_failed(f"<tag> {url} token=example-secret"))
        await notifier.send_message(messages.scan_failed(None))
        await notifier.record_batch_archive("archive_end", done=3, skipped=1, cancelled=True)
        await notifier.record_batch_archive("archive_end", done=0, error="unavailable")

    single, summary, missing_title, failed_scan, empty_scan, cancelled, batch_error = (
        call["text"] for call in calls
    )
    assert "&lt;&amp;" in single and "…" in single
    assert "完成 <b>25</b> / 失败 <b>25</b>" in summary
    assert summary.count("本未列出") == 2
    assert "未命名画廊 · &lt;tag&gt;" in missing_title
    assert "https://example.test/view?a=1&amp;b=2 超时" in missing_title
    assert "&lt;tag&gt;" in failed_scan and "example-secret" not in failed_scan
    assert "https://example.test/view?a=1&amp;b=2" in failed_scan
    assert "None" not in empty_scan and "\n" not in empty_scan
    assert "批量归档已取消" in cancelled and "完成 <b>3</b> · 跳过 <b>1</b>" in cancelled
    assert "批量归档异常" in batch_error
