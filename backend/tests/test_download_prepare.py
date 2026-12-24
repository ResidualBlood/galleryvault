"""Title resolve, replacement-chain parse, and follow-mode helpers."""

from __future__ import annotations

from galleryvault.services.downloader import (
    DownloadTask,
    follow_download_updates,
    raise_if_replaced,
)
from galleryvault.services.eh_client import (
    GalleryData,
    GalleryReplacedError,
    parse_newer_gallery,
)


def test_parse_newer_gallery_reads_the_official_notice_block() -> None:
    body = (
        '<div id="gd2"><h1>Old</h1></div>'
        '<div id="gnd"><p>There are newer versions of this gallery available:</p>'
        '<a href="https://exhentai.org/g/99/abcdef1234/">New</a>, added 2026-01-01 10:00<br />'
        "</div>"
    )
    assert parse_newer_gallery(body, 1) == (99, "abcdef1234")


def test_parse_newer_gallery_ignores_links_in_comments() -> None:
    body = (
        '<div id="cdiv"><div class="c6">A newer version is available</div>'
        '<div class="c6">try <a href="https://exhentai.org/g/77/aaaabbbb/">this one</a></div></div>'
    )
    assert parse_newer_gallery(body, 1) is None


def test_parse_newer_gallery_ignores_links_outside_the_notice_block() -> None:
    body = (
        '<a href="https://exhentai.org/g/11/parenttok/">Parent</a>'
        '<div id="gnd"><a href="/g/50/selftok/">self</a><a href="/g/99/newertok/">Newer</a></div>'
        '<div class="c6">replaced with a newer version <a href="/g/77/aaaabbbb/">x</a></div>'
    )
    assert parse_newer_gallery(body, 50) == (99, "newertok")


def test_parse_newer_gallery_picks_the_latest_of_several_versions() -> None:
    body = (
        '<div id="gnd"><a href="/g/99/oldertok/">v2</a>, added<br />'
        '<a href="/g/120/latesttok/">v4</a>, added<br />'
        '<a href="/g/105/middletok/">v3</a>, added<br /></div>'
    )
    assert parse_newer_gallery(body, 1) == (120, "latesttok")


def test_follow_download_updates_skips_gallery_original_mode() -> None:
    assert follow_download_updates(None) is True
    assert follow_download_updates("archive") is True
    assert follow_download_updates("favorite") is True
    assert follow_download_updates("gallery") is False
    assert follow_download_updates("gallery_archive") is False


def test_raise_if_replaced_for_paste_not_gallery_mode() -> None:
    gallery = GalleryData(1, "old", "t", [], replaced_by=(2, "new"))
    try:
        raise_if_replaced(DownloadTask(1, "old", "t", mode="archive"), gallery)
        raise AssertionError("expected GalleryReplacedError")
    except GalleryReplacedError as exc:
        assert exc.new_gid == 2
        assert exc.new_token == "new"
    for mode in ("gallery", "gallery_archive"):
        raise_if_replaced(DownloadTask(1, "old", "t", mode=mode), gallery)
