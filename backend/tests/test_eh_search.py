from __future__ import annotations

import httpx
import pytest
from fastapi import HTTPException

from galleryvault.app.routers.eh import attach_search_badges, eh_search, parse_category_param
from galleryvault.app.state import app_state
from galleryvault.config import Settings
from galleryvault.services.eh_client import (
    EhClient,
    EhSearchResult,
    SearchGallery,
    _usable_thumb_src,
    classify_search_body,
    get_fixed_preview_thumb_url,
    normalize_jump,
    normalize_seek,
    parse_search_page,
    parse_search_prev_cursor,
)

SEARCH_LIST_HTML = """
<html><body>
<table class="itg gltc">
<tr>
  <td class="gl1c glcat"><div class="cs ct2">Doujinshi</div></td>
  <td class="gl2c">
    <div class="glthumb">
      <div><img src="https://ehgt.org/aa/bb/thumb-alpha.jpg" alt=""></div>
      <div>
        <div>24 pages</div>
        <div class="ir" style="background-position:0px -1px" title="Average: 4.50"></div>
      </div>
    </div>
  </td>
  <td class="gl3c glname">
    <a href="https://exhentai.org/g/111111/aaaaaa/">
      <div class="glink">Alpha Gallery</div>
    </a>
  </td>
</tr>
<tr>
  <td class="gl1c glcat"><div class="cs ct1">Manga</div></td>
  <td class="gl2c">
    <div class="glthumb">
      <div><img src="https://ehgt.org/cc/dd/thumb-beta.jpg" alt=""></div>
      <div>
        <div>36 pages</div>
        <div class="ir" title="Average: 3.25"></div>
      </div>
    </div>
  </td>
  <td class="gl3c glname">
    <a href="https://exhentai.org/g/222222/bbbbbb/">
      <div class="glink">Beta Gallery</div>
    </a>
  </td>
</tr>
</table>
<script>var nexturl="https://exhentai.org/?f_search=test&amp;next=222222-1770000000";</script>
<a id="unext" href="https://exhentai.org/?next=222222-1770000000">&gt;</a>
</body></html>
"""

SEARCH_THUMBNAIL_LAZY_HTML = """
<html><body>
<div class="gl1t">
  <a href="/g/111111/aaaaaa/"><img src="blank.gif" data-src="https://ehgt.org/real.jpg"></a>
  <a href="/g/111111/aaaaaa/"><div class="glink">Lazy Cover</div></a>
  <div>12 pages</div>
</div>
</body></html>
"""

_SXJ_THUMB_LAST = (
    "317a1a254cd9c3269e71b2aa2671fe8d28c91097-260198-640-480-png_250.jpg"
)
_SXJ_THUMB_EHGT = f"https://ehgt.org/31/7a/{_SXJ_THUMB_LAST}"

SEARCH_SXJ_THUMB_HTML = f"""
<html><body>
<table class="itg gltc">
<tr>
  <td class="gl2c"><div class="glthumb"><div>
    <a href="https://exhentai.org/g/111111/aaaaaa/">
      <img src="https://s.exhentai.org/t/31/7a/{_SXJ_THUMB_LAST}" alt="">
    </a>
  </div></div></td>
  <td class="gl3c glname">
    <a href="https://exhentai.org/g/111111/aaaaaa/"><div class="glink">S Host</div></a>
  </td>
</tr>
<tr>
  <td class="gl2c"><div class="glthumb"><div>
    <a href="https://exhentai.org/g/222222/bbbbbb/">
      <img src="https://exhentai.org/t/31/7a/{_SXJ_THUMB_LAST}" alt="">
    </a>
  </div></div></td>
  <td class="gl3c glname">
    <a href="https://exhentai.org/g/222222/bbbbbb/"><div class="glink">T Path</div></a>
  </td>
</tr>
<tr>
  <td class="gl2c"><div class="glthumb"><div>
    <a href="https://exhentai.org/g/333333/cccccc/">
      <img src="https://s.exhentai.org/t/xx/yy/zzzz.jpg" alt="">
    </a>
  </div></div></td>
  <td class="gl3c glname">
    <a href="https://exhentai.org/g/333333/cccccc/"><div class="glink">No Match</div></a>
  </td>
</tr>
</table>
</body></html>
"""


def test_parse_search_page_extracts_rows_and_cursor() -> None:
    items, cursor = parse_search_page(SEARCH_LIST_HTML)
    assert cursor == "222222-1770000000"
    assert [it.gid for it in items] == [111111, 222222]
    assert items[0].token == "aaaaaa"
    assert items[0].title == "Alpha Gallery"
    assert items[0].thumb == "https://ehgt.org/aa/bb/thumb-alpha.jpg"
    assert items[0].category == "doujinshi"
    assert items[0].pages == 24
    assert items[0].rating == 4.5
    assert items[1].title == "Beta Gallery"
    assert items[1].category == "manga"
    assert items[1].pages == 36
    assert items[1].rating == 3.25


def test_parse_search_prev_cursor_reads_uprev_link() -> None:
    body = (
        '<div class="searchnav">'
        '<a id="uprev" href="https://exhentai.org/?f_search=test&amp;prev=111111-1760000000">'
        "&lt;</a>"
        "</div>"
    )
    assert parse_search_prev_cursor(body) == "111111-1760000000"
    assert parse_search_prev_cursor(SEARCH_LIST_HTML) is None
    first_page = '<a id="ulast" href="https://exhentai.org/?f_search=test&amp;prev=1">'
    assert parse_search_prev_cursor(first_page) is None


def test_normalize_jump_and_seek_validation() -> None:
    assert normalize_jump("1m") == "1m"
    assert normalize_jump(None) is None
    assert normalize_seek("2024-02-29") == "2024-02-29"
    for bad in ("2d", "1h", "1"):
        with pytest.raises(ValueError):
            normalize_jump(bad)
    for bad in ("2024-02-30", "2024-2-9", "20240101", "2024-13-01"):
        with pytest.raises(ValueError):
            normalize_seek(bad)


def test_parse_search_page_prefers_data_src_over_blank_gif() -> None:
    items, _ = parse_search_page(SEARCH_THUMBNAIL_LAZY_HTML)
    assert [it.gid for it in items] == [111111]
    assert items[0].thumb == "https://ehgt.org/real.jpg"


def test_get_fixed_preview_thumb_url_sxj() -> None:
    keep = "https://ehgt.org/aa/bb/thumb-alpha.jpg"
    assert get_fixed_preview_thumb_url(keep) == keep
    assert get_fixed_preview_thumb_url(_SXJ_THUMB_EHGT) == _SXJ_THUMB_EHGT
    s_url = f"https://s.exhentai.org/t/31/7a/{_SXJ_THUMB_LAST}"
    t_url = f"https://exhentai.org/t/31/7a/{_SXJ_THUMB_LAST}"
    assert get_fixed_preview_thumb_url(s_url) == _SXJ_THUMB_EHGT
    assert get_fixed_preview_thumb_url(t_url) == _SXJ_THUMB_EHGT
    assert get_fixed_preview_thumb_url(f"//{s_url.split('://', 1)[1]}") == _SXJ_THUMB_EHGT
    short = "https://s.exhentai.org/t/foo.jpg"
    nomatch = "https://s.exhentai.org/t/xx/yy/zzzz.jpg"
    assert get_fixed_preview_thumb_url(short) == short
    assert get_fixed_preview_thumb_url(nomatch) == nomatch
    assert _usable_thumb_src(keep) == keep
    assert _usable_thumb_src(s_url) == _SXJ_THUMB_EHGT
    assert _usable_thumb_src(short) is None
    assert _usable_thumb_src(nomatch) is None
    assert _usable_thumb_src("blank.gif") is None
    assert _usable_thumb_src("https://ehgt.org/real.jpg") == "https://ehgt.org/real.jpg"
    assert _usable_thumb_src("http://ehgt.org/real.jpg") == "https://ehgt.org/real.jpg"


def test_parse_search_page_rewrites_preview_thumbs_to_ehgt() -> None:
    items, _ = parse_search_page(SEARCH_SXJ_THUMB_HTML)
    by_gid = {it.gid: it.thumb for it in items}
    assert by_gid[111111] == _SXJ_THUMB_EHGT
    assert by_gid[222222] == _SXJ_THUMB_EHGT
    assert by_gid[333333] is None


SEARCH_EH_COMPACT_W_HTML = """
<html><body>
<table class="itg gltc">
<tr><th></th><th>Published</th><th>Title</th></tr>
<tr>
  <td class="gl1c glcat"><div class="cn ct1">Misc</div></td>
  <td class="gl2c">
    <div class="glcut" id="ic4166139"></div>
    <div class="glthumb" id="it4166139" style="top:-22px;height:187px">
      <div><img style="height:141px;width:250px" alt="Compact Cover"
        src="https://ehgt.org/w/02/620/92376-8kcfz9rc.webp" /></div>
      <div><div class="ir" title="Average: 4.00"></div><div>15 pages</div></div>
    </div>
    <div class="gldown"><a href="/gallerytorrents.php?gid=4166139&amp;t=9c458b8c1d">
      <img src="https://ehgt.org/g/t.png" alt="T" title="Show torrents" /></a></div>
  </td>
  <td class="gl3c glname">
    <a href="https://e-hentai.org/g/4166139/9c458b8c1d/"><div class="glink">Compact Cover</div></a>
  </td>
</tr>
</table>
</body></html>
"""

SEARCH_EH_EXTENDED_HTML = """
<html><body>
<table class="itg glte">
<tr>
  <td class="gl1e"><div>
    <a href="https://e-hentai.org/g/222222/bbbbbb/">
      <img src="https://ehgt.org/w/01/704/00138-24abcd.webp" alt="">
    </a>
  </div></td>
  <td class="gl2e">
    <div class="gl3e"><div>12 pages</div><div class="ir" title="Average: 3.00"></div></div>
    <div class="gl4e glname">
      <a href="https://e-hentai.org/g/222222/bbbbbb/"><div class="glink">Extended Cover</div></a>
    </div>
  </td>
</tr>
</table>
</body></html>
"""

SEARCH_EH_THUMBNAIL_HTML = """
<html><body>
<div class="itg gld">
  <div class="gl1t">
    <div class="gl3t">
      <a href="https://e-hentai.org/g/333333/cccccc/">
        <img src="blank.gif" data-src="https://ehgt.org/w/02/112/77385-rdf9iok6.webp">
      </a>
    </div>
    <a href="https://e-hentai.org/g/333333/cccccc/"><div class="glink">Thumb Cover</div></a>
    <div class="gl5t"><div>8 pages</div></div>
  </div>
</div>
</body></html>
"""


def test_parse_search_page_compact_glthumb_w_webp() -> None:
    items, _ = parse_search_page(SEARCH_EH_COMPACT_W_HTML, "https://e-hentai.org")
    assert [it.gid for it in items] == [4166139]
    assert items[0].thumb == "https://ehgt.org/w/02/620/92376-8kcfz9rc.webp"
    assert items[0].pages == 15


def test_parse_search_page_extended_gl1e_and_thumbnail_gl3t() -> None:
    ext, _ = parse_search_page(SEARCH_EH_EXTENDED_HTML, "https://e-hentai.org")
    assert ext[0].gid == 222222
    assert ext[0].thumb == "https://ehgt.org/w/01/704/00138-24abcd.webp"
    th, _ = parse_search_page(SEARCH_EH_THUMBNAIL_HTML, "https://e-hentai.org")
    assert th[0].gid == 333333
    assert th[0].thumb == "https://ehgt.org/w/02/112/77385-rdf9iok6.webp"


def test_usable_thumb_src_skips_chrome_and_rewrites_w_path() -> None:
    w_url = "https://ehgt.org/w/02/620/92376-8kcfz9rc.webp"
    assert _usable_thumb_src(w_url) == w_url
    assert _usable_thumb_src("https://ehgt.org/g/t.png") is None
    assert _usable_thumb_src("https://ehgt.org/g/td.png") is None
    s_w = "https://s.exhentai.org/w/02/620/92376-8kcfz9rc.webp"
    assert get_fixed_preview_thumb_url(s_w) == w_url
    assert _usable_thumb_src(s_w) == w_url


@pytest.mark.parametrize(
    "body, expected",
    [
        ("Sad Panda\n", "no_exhentai_access"),
        ("", "challenge"),
        ("   ", "challenge"),
        ("expired login session", "not_logged_in"),
        (SEARCH_LIST_HTML, "ok"),
    ],
)
def test_classify_search_body(body: str, expected: str) -> None:
    assert classify_search_body(body) == expected


@pytest.mark.parametrize(
    "raw, expected",
    [
        (None, None),
        ("", None),
        ("0", 0),
        ("2", 2),
        ("manga", 1023 ^ 2),
    ],
)
def test_parse_category_param(raw: str | None, expected: int | None) -> None:
    assert parse_category_param(raw) == expected


def test_parse_category_param_invalid() -> None:
    with pytest.raises(HTTPException) as exc:
        parse_category_param("nope")
    assert exc.value.status_code == 422


async def _client_for(handler) -> EhClient:
    http_client = httpx.AsyncClient(
        base_url="https://exhentai.org",
        transport=httpx.MockTransport(handler),
        follow_redirects=True,
    )
    return EhClient(client=http_client)


@pytest.mark.asyncio
async def test_search_galleries_parses_fixture_and_sends_cursor_not_page() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.params.get("next"):
            return httpx.Response(200, text="<html><body>No hits found</body></html>")
        return httpx.Response(200, text=SEARCH_LIST_HTML)

    client = await _client_for(handler)
    try:
        first = await client.search_galleries(q="test")
        assert first.state == "ok"
        assert len(first.items) == 2
        assert first.next_cursor == "222222-1770000000"
        assert "page=" not in seen[0]
        assert "f_search=test" in seen[0]
        second = await client.search_galleries(q="test", next_cursor=first.next_cursor)
        assert "next=222222-1770000000" in seen[1]
        assert "page=" not in seen[1]
        assert second.state == "ok"
        assert second.items == []
    finally:
        await client.client.aclose()


@pytest.mark.asyncio
async def test_search_galleries_passes_prev_and_date_jump_params() -> None:
    seen: list[httpx.URL] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url)
        return httpx.Response(200, text=SEARCH_LIST_HTML)

    client = await _client_for(handler)
    try:
        await client.search_galleries(q="test", prev_cursor="111111-1760000000")
        assert seen[0].params.get("prev") == "111111-1760000000"
        assert seen[0].params.get("next") is None
        assert "page=" not in str(seen[0])

        await client.search_galleries(
            q="test", next_cursor="222222-1770000000", jump="1m"
        )
        assert seen[1].params.get("next") == "222222-1770000000"
        assert seen[1].params.get("jump") == "1m"

        await client.search_galleries(
            q="test", prev_cursor="111111-1760000000", seek="2024-02-29"
        )
        assert seen[2].params.get("prev") == "111111-1760000000"
        assert seen[2].params.get("seek") == "2024-02-29"
    finally:
        await client.client.aclose()


@pytest.mark.asyncio
async def test_search_galleries_rejects_invalid_jump_seek_combinations() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=SEARCH_LIST_HTML)

    client = await _client_for(handler)
    try:
        with pytest.raises(ValueError):
            await client.search_galleries(q="test", next_cursor="1-2", prev_cursor="1-3")
        with pytest.raises(ValueError):
            await client.search_galleries(q="test", jump="1m")
        with pytest.raises(ValueError):
            await client.search_galleries(
                q="test", next_cursor="1-2", jump="2d"
            )
        with pytest.raises(ValueError):
            await client.search_galleries(
                q="test", next_cursor="1-2", seek="2024-02-30"
            )
        with pytest.raises(ValueError):
            await client.search_galleries(
                q="test", next_cursor="1-2", jump="1d", seek="2024-01-01"
            )
        with pytest.raises(ValueError):
            await client.search_galleries(
                list_type="toplist", tl=15, next_cursor="1", jump="1d"
            )
    finally:
        await client.client.aclose()


@pytest.mark.parametrize(
    "status_code, body, headers, expected_state",
    [
        (509, "bandwidth exceeded", {}, "rate_limited"),
        (200, "", {}, "challenge"),
        (200, "Sad Panda\n", {}, "no_exhentai_access"),
        (
            302,
            "",
            {"Location": "https://forums.e-hentai.org/remoteapi.php?ex=1"},
            "challenge",
        ),
    ],
)
@pytest.mark.asyncio
async def test_search_galleries_error_states(
    status_code: int, body: str, headers: dict[str, str], expected_state: str
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "remoteapi.php" in str(request.url):
            return httpx.Response(200, text="")
        return httpx.Response(status_code, text=body, headers=headers)

    client = await _client_for(handler)
    try:
        result = await client.search_galleries(q="test")
        assert result.state == expected_state
        assert result.items == []
        if status_code == 302:
            assert result.state not in {"not_logged_in", "empty", "no_exhentai_access"}
        elif status_code == 200 and not body:
            assert result.state != "empty"
    finally:
        await client.client.aclose()


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _FakeSession:
    def __init__(self, library_rows, fav_rows):
        self.library_rows = library_rows
        self.fav_rows = fav_rows
        self.sql: list[str] = []

    async def execute(self, statement):
        sql = str(statement).lower()
        self.sql.append(sql)
        if "favorite_items" in sql:
            return _Rows(self.fav_rows)
        return _Rows(self.library_rows)


@pytest.mark.asyncio
async def test_attach_search_badges_joins_library_and_favorites() -> None:
    items = [
        {
            "gid": 111111,
            "token": "aaaaaa",
            "title": "Alpha Gallery",
            "url": "https://exhentai.org/g/111111/aaaaaa/",
            "thumb": None,
            "category": "doujinshi",
            "pages": 24,
            "rating": 4.5,
        },
        {
            "gid": 222222,
            "token": "bbbbbb",
            "title": "Beta Gallery",
            "url": "https://exhentai.org/g/222222/bbbbbb/",
            "thumb": None,
            "category": "manga",
            "pages": 36,
            "rating": 3.25,
        },
        {
            "gid": 333333,
            "token": "cccccc",
            "title": "Gamma",
            "url": "https://exhentai.org/g/333333/cccccc/",
            "thumb": None,
            "category": None,
            "pages": None,
            "rating": None,
        },
    ]
    session = _FakeSession(library_rows=[(111111, 42)], fav_rows=[(222222, 2)])
    out = await attach_search_badges(session, items)
    assert out[0]["in_library"] is True
    assert out[0]["gallery_id"] == 42
    assert out[0]["downloaded"] is True
    assert out[0]["favorited"] is False
    assert out[1]["in_library"] is False
    assert out[1]["downloaded"] is False
    assert out[1]["favorited"] is True
    assert out[1]["favcat"] == 2
    assert out[2]["in_library"] is False
    assert out[2]["favorited"] is False
    assert any("galleries" in s for s in session.sql)
    assert any("favorite_items" in s for s in session.sql)


@pytest.mark.asyncio
async def test_eh_search_endpoint_cache_skips_repeat_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    app_state.extra.pop("eh_search_cache", None)
    calls = {"n": 0}

    class DummyClient:
        async def search_galleries(self, **kwargs):
            calls["n"] += 1
            return EhSearchResult(
                items=[
                    SearchGallery(
                        111111,
                        "aaaaaa",
                        "Alpha Gallery",
                        "https://exhentai.org/g/111111/aaaaaa/",
                        "https://ehgt.org/t.jpg",
                        "doujinshi",
                        24,
                        4.5,
                    )
                ],
                next_cursor="222222-1770000000",
                state="ok",
            )

    class DummySession:
        async def execute(self, statement):
            sql = str(statement).lower()
            if "favorite_items" in sql:
                return _Rows([(111111, 1)])
            return _Rows([(111111, 42)])

    async def dummy_get_session():
        yield DummySession()

    orig_client = app_state.eh_client
    app_state.eh_client = DummyClient()
    monkeypatch.setattr("galleryvault.app.routers.eh.get_session", dummy_get_session)
    try:
        first = await eh_search(q="test", category=None, min_rating=None, next_cursor=None)
        second = await eh_search(q="test", category=None, min_rating=None, next_cursor=None)
        assert calls["n"] == 1
        assert first["state"] == "ok"
        assert first["next"] == "222222-1770000000"
        assert first["items"][0]["in_library"] is True
        assert first["items"][0]["favorited"] is True
        assert second["items"][0]["gid"] == 111111
        await eh_search(q="test", category=None, min_rating=None, next_cursor="222222-1770000000")
        assert calls["n"] == 2
    finally:
        app_state.eh_client = orig_client
        app_state.extra.pop("eh_search_cache", None)


@pytest.mark.asyncio
async def test_eh_search_cache_key_distinguishes_prev_and_date_jump() -> None:
    app_state.extra.pop("eh_search_cache", None)
    calls = {"n": 0}

    class DummyClient:
        async def search_galleries(self, **kwargs):
            calls["n"] += 1
            return EhSearchResult(items=[], next_cursor="2-3", state="ok")

    orig_client = app_state.eh_client
    app_state.eh_client = DummyClient()
    try:
        first = await eh_search(
            q="test",
            category=None,
            min_rating=None,
            next_cursor="1-2",
            jump="1m",
        )
        second = await eh_search(
            q="test",
            category=None,
            min_rating=None,
            next_cursor="1-2",
            jump="1m",
        )
        assert calls["n"] == 1
        assert first is not second
        await eh_search(
            q="test",
            category=None,
            min_rating=None,
            next_cursor="1-2",
            jump="3d",
        )
        assert calls["n"] == 2
        await eh_search(
            q="test",
            category=None,
            min_rating=None,
            next_cursor=None,
            prev_cursor="0-1",
            jump="1m",
        )
        assert calls["n"] == 3
    finally:
        app_state.eh_client = orig_client
        app_state.extra.pop("eh_search_cache", None)


@pytest.mark.asyncio
async def test_search_min_rating_sends_srdd_not_page() -> None:
    seen: list[httpx.URL] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url)
        return httpx.Response(200, text=SEARCH_LIST_HTML)

    client = await _client_for(handler)
    try:
        await client.search_galleries(q="foo", f_cats=2, min_rating=4.5)
        params = seen[0].params
        assert params.get("f_srdd") == "4"
        assert params.get("f_sr") == "on"
        assert params.get("f_cats") == "2"
        assert params.get("page") is None
    finally:
        await client.client.aclose()


@pytest.mark.asyncio
async def test_search_list_hits_popular_watched_toplist_paths() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, text=SEARCH_LIST_HTML)

    client = await _client_for(handler)
    try:
        pop = await client.search_galleries(list_type="popular")
        await client.search_galleries(list_type="watched")
        await client.search_galleries(list_type="toplist", tl=13)
        assert "/popular" in seen[0]
        assert "page=" not in seen[0]
        assert "/watched" in seen[1]
        assert "toplist.php" in seen[2]
        assert "tl=13" in seen[2]
        assert "page=" not in seen[2]
        assert [it.gid for it in pop.items] == [111111, 222222]
    finally:
        await client.client.aclose()


@pytest.mark.asyncio
async def test_search_page_range_sends_upstream_params() -> None:
    seen: list[httpx.URL] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url)
        return httpx.Response(200, text=SEARCH_LIST_HTML)

    client = await _client_for(handler)
    try:
        await client.search_galleries(q="foo", min_pages=20, max_pages=60)
        await client.search_galleries(list_type="watched", min_pages=30)
        await client.search_galleries(max_pages=10)
        await client.search_galleries(q="foo")
    finally:
        await client.client.aclose()
    first = seen[0].params
    assert (first.get("advsearch"), first.get("f_sp")) == ("1", "on")
    assert (first.get("f_spf"), first.get("f_spt")) == ("20", "60")
    assert seen[1].params.get("f_spf") == "30"
    assert seen[1].params.get("f_spt") is None
    assert seen[2].params.get("f_spf") is None
    assert seen[2].params.get("f_spt") == "10"
    assert seen[3].params.get("f_sp") is None
    assert seen[3].params.get("advsearch") is None


@pytest.mark.parametrize(
    "kwargs",
    [
        {"list_type": "popular", "min_pages": 20},
        {"list_type": "toplist", "max_pages": 60},
        {"min_pages": 1001},
        {"max_pages": 9},
        {"min_pages": 30, "max_pages": 49},
        {"min_pages": 90, "max_pages": 110},
    ],
)
@pytest.mark.asyncio
async def test_search_page_range_rejects_unsupported(kwargs: dict[str, object]) -> None:
    seen: list[httpx.URL] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url)
        return httpx.Response(200, text=SEARCH_LIST_HTML)

    client = await _client_for(handler)
    try:
        with pytest.raises(ValueError):
            await client.search_galleries(**kwargs)
    finally:
        await client.client.aclose()
    assert seen == []


def test_parse_favorite_note_from_html() -> None:
    from galleryvault.services.eh_client import parse_favorite_note

    html = '<div id="favnote111111">keep this copy</div>'
    assert parse_favorite_note(html, 111111) == "keep this copy"
    assert parse_favorite_note("<div class='glnote'>hello</div>", 1) == "hello"
    assert parse_favorite_note("<html></html>", 1) is None


@pytest.mark.asyncio
async def test_search_toplist_requests_e_hentai_and_passes_cookies() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, text=SEARCH_LIST_HTML)

    settings = Settings(
        exhentai_base_url="https://exhentai.org",
        exhentai_cookies={"ipb_member_id": "12345", "ipb_pass_hash": "abcdef"},
    )
    http_client = httpx.AsyncClient(
        base_url=settings.exhentai_base_url,
        transport=httpx.MockTransport(handler),
    )
    client = EhClient(settings, client=http_client)
    try:
        res = await client.search_galleries(list_type="toplist", tl=15)
        assert len(seen) == 1
        req = seen[0]
        assert str(req.url).startswith("https://e-hentai.org/toplist.php")
        assert req.url.params.get("tl") == "15"
        assert req.headers.get("cookie") is not None
        assert "ipb_member_id=12345" in req.headers.get("cookie", "")
        assert res.state == "ok"
    finally:
        await http_client.aclose()


TOPLIST_HTML_WITH_NEXT = """
<html>
<body>
<table class="itg gltc">
<tr>
  <td class="gl1c glcat"><div class="cs ct2">Doujinshi</div></td>
  <td class="gl2c">
    <div class="glthumb">
      <div><img src="https://ehgt.org/aa/bb/thumb-top.jpg" alt=""></div>
      <div>
        <div>30 pages</div>
        <div class="ir" style="background-position:0px -1px" title="Average: 4.80"></div>
      </div>
    </div>
  </td>
  <td class="gl3c glname">
    <a href="https://e-hentai.org/g/333333/cccccc/">
      <div class="glink">Toplist Item 1</div>
    </a>
  </td>
</tr>
</table>
<table class="ptb">
  <tr>
    <td class="ptds"><a href="https://e-hentai.org/toplist.php?tl=15&amp;p=1">2</a></td>
    <td><a href="https://e-hentai.org/toplist.php?tl=15&amp;p=2">3</a></td>
  </tr>
</table>
</body>
</html>
"""


@pytest.mark.asyncio
async def test_search_toplist_pagination_cursor() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, text=TOPLIST_HTML_WITH_NEXT)

    client = await _client_for(handler)
    try:
        res = await client.search_galleries(list_type="toplist", tl=15, next_cursor="1")
        assert len(seen) == 1
        assert seen[0].url.params.get("p") == "1"
        assert seen[0].url.params.get("tl") == "15"
        assert res.state == "ok"
        assert res.next_cursor == "2"
        assert len(res.items) == 1
        assert res.items[0].gid == 333333
        assert res.items[0].url == "https://e-hentai.org/g/333333/cccccc/"
    finally:
        await client.client.aclose()


@pytest.mark.parametrize(
    "url, expected_status, expected_fields",
    [
        ("/api/eh/search?list=toplist&next=1", 200, {"state": "ok", "next": "2", "list": "toplist"}),
        ("/api/eh/search?list=toplist&next=111111-1770000000", 422, None),
        ("/api/eh/search?list=toplist&next=abc", 422, None),
        ("/api/eh/search?list=toplist&prev=0", 200, {"prev": "0-1"}),
        ("/api/eh/search?list=toplist&prev=111111-1770000000", 422, None),
        ("/api/eh/search?list=search&next=1", 200, None),
        ("/api/eh/search?list=search&next=abc", 422, None),
        ("/api/eh/search?list=search&prev=1-2", 200, {"prev": "0-1"}),
        ("/api/eh/search?list=search&prev=abc", 422, None),
        ("/api/eh/search?list=search&next=1-2&prev=1-3", 422, None),
        ("/api/eh/search?list=search&next=1-2&jump=1m", 200, {"jump": "1m"}),
        ("/api/eh/search?list=search&next=1-2&jump=2d", 422, None),
        ("/api/eh/search?list=search&jump=1m", 422, None),
        ("/api/eh/search?list=search&next=1-2&seek=2024-02-29", 200, {"seek": "2024-02-29"}),
        ("/api/eh/search?list=search&next=1-2&seek=2024-02-30", 422, None),
        ("/api/eh/search?list=search&next=1-2&jump=1d&seek=2024-01-01", 422, None),
        ("/api/eh/search?list=toplist&next=1&jump=1d", 422, None),
        ("/api/eh/search?min_pages=20&max_pages=60", 200, None),
        ("/api/eh/search?list=popular&min_pages=20", 422, None),
        ("/api/eh/search?list=toplist&max_pages=60", 422, None),
        ("/api/eh/search?min_pages=0", 422, None),
        ("/api/eh/search?min_pages=30&max_pages=40", 422, None),
    ],
)
def test_eh_search_router_cursor_validation(
    url: str,
    expected_status: int,
    expected_fields: dict[str, str] | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from galleryvault.app.routers.eh import router as eh_router

    app_state.extra.pop("eh_search_cache", None)

    class DummyClient:
        async def search_galleries(self, **kwargs):
            return EhSearchResult(
                items=[],
                next_cursor="2",
                prev_cursor="0-1",
                state="ok",
            )

    orig_client = app_state.eh_client
    app_state.eh_client = DummyClient()
    app = FastAPI()
    app.include_router(eh_router)
    client = TestClient(app)
    try:
        resp = client.get(url)
        assert resp.status_code == expected_status
        if expected_fields:
            data = resp.json()
            for k, v in expected_fields.items():
                assert data[k] == v
    finally:
        app_state.eh_client = orig_client
        app_state.extra.pop("eh_search_cache", None)
