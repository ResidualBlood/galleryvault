from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import re
import shutil
import sys
import uuid
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from PIL import Image, ImageDraw
from sqlalchemy import delete, select

PALETTES: list[tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]]] = [
    ((18, 22, 34), (42, 68, 96), (229, 169, 68), (242, 224, 191)),
    ((22, 32, 28), (54, 98, 82), (218, 134, 72), (235, 226, 206)),
    ((32, 20, 26), (94, 48, 66), (232, 178, 92), (246, 232, 214)),
    ((20, 24, 38), (62, 74, 128), (118, 198, 192), (232, 238, 248)),
    ((34, 26, 18), (116, 74, 46), (238, 194, 96), (245, 235, 216)),
    ((24, 22, 36), (86, 62, 124), (226, 124, 114), (242, 228, 232)),
    ((16, 28, 34), (42, 92, 108), (236, 164, 82), (228, 240, 242)),
    ((28, 28, 24), (82, 88, 68), (216, 166, 86), (240, 238, 226)),
    ((26, 18, 32), (104, 52, 86), (112, 186, 174), (244, 234, 240)),
    ((18, 26, 30), (58, 82, 98), (224, 122, 86), (236, 234, 224)),
]


@dataclass(frozen=True)
class SyntheticGallery:
    gid: int
    token: str
    title: str
    title_jpn: str
    category: str
    uploader: str
    rating: float
    pages: int
    days_ago: int
    tags: tuple[str, ...]
    palette_idx: int
    pattern_idx: int
    favcat: int | None = None
    duplicate_in_downloads: bool = False
    trashed: bool = False
    missing_pages: int = 0
    cold: bool = False
    read_page: int | None = None
    local_rating: int | None = None


GALLERIES: list[SyntheticGallery] = [
    SyntheticGallery(
        gid=9000001,
        token="a1b2c3d401",
        title="[Atelier Moss (Mina Sato)] Botanical Atlas Vol. 1",
        title_jpn="[青苔工坊 (佐藤美奈)] 植物图谱 第1卷",
        category="Doujinshi",
        uploader="archivist_a",
        rating=4.85,
        pages=10,
        days_ago=1,
        tags=(
            "artist:mina sato",
            "group:atelier moss",
            "language:chinese",
            "other:full color",
            "other:artbook",
        ),
        palette_idx=1,
        pattern_idx=0,
        favcat=0,
        duplicate_in_downloads=True,
        read_page=4,
        local_rating=5,
    ),
    SyntheticGallery(
        gid=9000002,
        token="a1b2c3d402",
        title="[Atelier Moss (Mina Sato)] Botanical Atlas Vol. 2",
        title_jpn="[青苔工坊 (佐藤美奈)] 植物图谱 第2卷",
        category="Doujinshi",
        uploader="archivist_a",
        rating=4.80,
        pages=8,
        days_ago=3,
        tags=(
            "artist:mina sato",
            "group:atelier moss",
            "language:chinese",
            "other:full color",
            "other:artbook",
        ),
        palette_idx=6,
        pattern_idx=1,
        favcat=0,
        read_page=2,
        local_rating=5,
    ),
    SyntheticGallery(
        gid=9000003,
        token="a1b2c3d403",
        title="[Atelier Moss (Mina Sato)] Botanical Atlas Vol. 3",
        title_jpn="[青苔工坊 (佐藤美奈)] 植物图谱 第3卷",
        category="Doujinshi",
        uploader="archivist_a",
        rating=4.76,
        pages=8,
        days_ago=6,
        tags=(
            "artist:mina sato",
            "group:atelier moss",
            "language:chinese",
            "other:full color",
            "other:sketch lines",
        ),
        palette_idx=7,
        pattern_idx=2,
        favcat=0,
    ),
    SyntheticGallery(
        gid=9000004,
        token="a1b2c3d404",
        title="[Atelier Moss (Mina Sato)] Botanical Atlas Vol. 4",
        title_jpn="[青苔工坊 (佐藤美奈)] 植物图谱 第4卷",
        category="Doujinshi",
        uploader="archivist_a",
        rating=4.91,
        pages=10,
        days_ago=9,
        tags=(
            "artist:mina sato",
            "group:atelier moss",
            "language:chinese",
            "other:full color",
            "other:anthology",
        ),
        palette_idx=4,
        pattern_idx=3,
        favcat=1,
    ),
    SyntheticGallery(
        gid=9000005,
        token="a1b2c3d405",
        title="[Studio Sol (Haruto Kaze)] Coastal Light 1",
        title_jpn="[向阳画室 (风晴人)] 海岸之光 1",
        category="Manga",
        uploader="archivist_b",
        rating=4.72,
        pages=8,
        days_ago=2,
        tags=(
            "artist:haruto kaze",
            "group:studio sol",
            "language:japanese",
            "other:tankoubon",
            "other:full color",
        ),
        palette_idx=0,
        pattern_idx=4,
        favcat=1,
        duplicate_in_downloads=True,
        read_page=5,
        local_rating=4,
    ),
    SyntheticGallery(
        gid=9000006,
        token="a1b2c3d406",
        title="[Studio Sol (Haruto Kaze)] Coastal Light 2",
        title_jpn="[向阳画室 (风晴人)] 海岸之光 2",
        category="Manga",
        uploader="archivist_b",
        rating=4.68,
        pages=8,
        days_ago=5,
        tags=(
            "artist:haruto kaze",
            "group:studio sol",
            "language:japanese",
            "other:tankoubon",
        ),
        palette_idx=3,
        pattern_idx=5,
        favcat=1,
    ),
    SyntheticGallery(
        gid=9000007,
        token="a1b2c3d407",
        title="[Studio Sol (Haruto Kaze)] Coastal Light 3",
        title_jpn="[向阳画室 (风晴人)] 海岸之光 3",
        category="Manga",
        uploader="archivist_b",
        rating=4.78,
        pages=8,
        days_ago=8,
        tags=(
            "artist:haruto kaze",
            "group:studio sol",
            "language:japanese",
            "other:tankoubon",
            "other:full color",
        ),
        palette_idx=9,
        pattern_idx=0,
        favcat=2,
    ),
    SyntheticGallery(
        gid=9000008,
        token="a1b2c3d408",
        title="[Studio Sol (Haruto Kaze)] Winter Sketchbook 1",
        title_jpn="[向阳画室 (风晴人)] 冬日速写本 1",
        category="Doujinshi",
        uploader="archivist_a",
        rating=4.65,
        pages=6,
        days_ago=4,
        tags=(
            "artist:haruto kaze",
            "group:studio sol",
            "language:english",
            "other:sketch lines",
        ),
        palette_idx=2,
        pattern_idx=1,
        favcat=2,
        read_page=3,
    ),
    SyntheticGallery(
        gid=9000009,
        token="a1b2c3d409",
        title="[Studio Sol (Haruto Kaze)] Winter Sketchbook 2",
        title_jpn="[向阳画室 (风晴人)] 冬日速写本 2",
        category="Doujinshi",
        uploader="archivist_a",
        rating=4.62,
        pages=6,
        days_ago=7,
        tags=(
            "artist:haruto kaze",
            "group:studio sol",
            "language:english",
            "other:sketch lines",
        ),
        palette_idx=5,
        pattern_idx=2,
        favcat=2,
    ),
    SyntheticGallery(
        gid=9000010,
        token="a1b2c3d410",
        title="[Atelier Moss (Mina Sato)] Winter Sketchbook 1",
        title_jpn="[青苔工坊 (佐藤美奈)] 冬日速写本 1",
        category="Doujinshi",
        uploader="archivist_b",
        rating=4.70,
        pages=6,
        days_ago=10,
        tags=(
            "artist:mina sato",
            "group:atelier moss",
            "language:chinese",
            "other:sketch lines",
            "other:artbook",
        ),
        palette_idx=8,
        pattern_idx=3,
        favcat=3,
    ),
    SyntheticGallery(
        gid=9000011,
        token="a1b2c3d411",
        title="[Atelier Moss (Mina Sato)] Winter Sketchbook 2",
        title_jpn="[青苔工坊 (佐藤美奈)] 冬日速写本 2",
        category="Doujinshi",
        uploader="archivist_b",
        rating=4.74,
        pages=6,
        days_ago=12,
        tags=(
            "artist:mina sato",
            "group:atelier moss",
            "language:chinese",
            "other:sketch lines",
        ),
        palette_idx=1,
        pattern_idx=4,
        favcat=3,
    ),
    SyntheticGallery(
        gid=9000012,
        token="a1b2c3d412",
        title="[Paper Crane (Ren Takahashi)] Paper Lanterns Part 1",
        title_jpn="[纸鹤社 (高桥莲)] 纸灯笼 (上)",
        category="Doujinshi",
        uploader="archivist_c",
        rating=4.58,
        pages=6,
        days_ago=14,
        tags=(
            "artist:ren takahashi",
            "group:paper crane",
            "language:chinese",
            "other:full color",
        ),
        palette_idx=4,
        pattern_idx=5,
        favcat=4,
        cold=True,
    ),
    SyntheticGallery(
        gid=9000013,
        token="a1b2c3d413",
        title="[Paper Crane (Ren Takahashi)] Paper Lanterns Part 2",
        title_jpn="[纸鹤社 (高桥莲)] 纸灯笼 (下)",
        category="Doujinshi",
        uploader="archivist_c",
        rating=4.61,
        pages=6,
        days_ago=16,
        tags=(
            "artist:ren takahashi",
            "group:paper crane",
            "language:chinese",
            "other:full color",
        ),
        palette_idx=0,
        pattern_idx=2,
        favcat=4,
        cold=True,
    ),
    SyntheticGallery(
        gid=9000014,
        token="a1b2c3d414",
        title="[Nordic Ink (Sora Aoki)] Concrete Forms Vol. 1",
        title_jpn="[北欧墨水 (青木空)] 混凝土造型 第1卷",
        category="Artist CG",
        uploader="archivist_c",
        rating=4.55,
        pages=6,
        days_ago=18,
        tags=(
            "artist:sora aoki",
            "group:nordic ink",
            "language:english",
            "other:artbook",
            "other:pixel art",
        ),
        palette_idx=3,
        pattern_idx=1,
        favcat=5,
    ),
    SyntheticGallery(
        gid=9000015,
        token="a1b2c3d415",
        title="[Nordic Ink (Sora Aoki)] Concrete Forms Vol. 2",
        title_jpn="[北欧墨水 (青木空)] 混凝土造型 第2卷",
        category="Artist CG",
        uploader="archivist_c",
        rating=4.60,
        pages=6,
        days_ago=20,
        tags=(
            "artist:sora aoki",
            "group:nordic ink",
            "language:english",
            "other:artbook",
            "other:pixel art",
        ),
        palette_idx=7,
        pattern_idx=4,
        favcat=5,
    ),
    SyntheticGallery(
        gid=9000016,
        token="a1b2c3d416",
        title="[Amber Press (Kenji Mori)] Ceramic Studies",
        title_jpn="[琥珀印社 (森健二)] 陶艺构图集",
        category="Image Set",
        uploader="archivist_a",
        rating=4.48,
        pages=8,
        days_ago=22,
        tags=(
            "artist:kenji mori",
            "group:amber press",
            "language:japanese",
            "other:full color",
            "other:non-h",
        ),
        palette_idx=9,
        pattern_idx=3,
        favcat=6,
        missing_pages=2,
    ),
    SyntheticGallery(
        gid=9000017,
        token="a1b2c3d417",
        title="[Amber Press (Kenji Mori)] Autumn Bridges",
        title_jpn="[琥珀印社 (森健二)] 秋日桥梁摄影集",
        category="Non-H",
        uploader="archivist_b",
        rating=4.52,
        pages=6,
        days_ago=25,
        tags=(
            "artist:kenji mori",
            "group:amber press",
            "language:english",
            "other:full color",
            "other:anthology",
        ),
        palette_idx=6,
        pattern_idx=0,
        favcat=7,
    ),
    SyntheticGallery(
        gid=9000018,
        token="a1b2c3d418",
        title="[Paper Crane (Ren Takahashi)] Monochrome Studies",
        title_jpn="[纸鹤社 (高桥莲)] 单色构图练习",
        category="Manga",
        uploader="archivist_c",
        rating=4.42,
        pages=6,
        days_ago=28,
        tags=(
            "artist:ren takahashi",
            "group:paper crane",
            "language:japanese",
            "other:sketch lines",
            "other:webtoon",
        ),
        palette_idx=2,
        pattern_idx=5,
        favcat=8,
    ),
    SyntheticGallery(
        gid=9000019,
        token="a1b2c3d419",
        title="[Studio Sol (Haruto Kaze)] Archived Drafts",
        title_jpn="[向阳画室 (风晴人)] 归档草稿集",
        category="Image Set",
        uploader="archivist_a",
        rating=4.30,
        pages=6,
        days_ago=32,
        tags=(
            "artist:haruto kaze",
            "group:studio sol",
            "language:chinese",
            "other:sketch lines",
        ),
        palette_idx=5,
        pattern_idx=0,
        trashed=True,
    ),
    SyntheticGallery(
        gid=9000020,
        token="a1b2c3d420",
        title="[Nordic Ink (Sora Aoki)] Layout Notes",
        title_jpn="[北欧墨水 (青木空)] 版式设计笔记",
        category="Non-H",
        uploader="archivist_b",
        rating=4.35,
        pages=6,
        days_ago=35,
        tags=(
            "artist:sora aoki",
            "group:nordic ink",
            "language:english",
            "other:artbook",
        ),
        palette_idx=8,
        pattern_idx=2,
        trashed=True,
    ),
]


def _blend(c1: tuple[int, int, int], c2: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    return (
        int(c1[0] + (c2[0] - c1[0]) * t),
        int(c1[1] + (c2[1] - c1[1]) * t),
        int(c1[2] + (c2[2] - c1[2]) * t),
    )


def render_abstract_art(
    path: Path,
    *,
    width: int,
    height: int,
    palette_idx: int,
    pattern_idx: int,
    seed: int,
) -> None:
    scale = 2
    w, h = width * scale, height * scale
    bg_dark, bg_mid, accent, light = PALETTES[palette_idx % len(PALETTES)]
    img = Image.new("RGB", (w, h), bg_dark)
    draw = ImageDraw.Draw(img, "RGBA")

    for y in range(0, h, 4):
        t = y / max(1, h - 1)
        color = _blend(bg_dark, bg_mid, t * 0.9)
        draw.rectangle([0, y, w, y + 4], fill=(*color, 255))

    phase = (seed * 37) % 360
    mode = pattern_idx % 6

    if mode == 0:
        for i in range(6):
            r = int(min(w, h) * (0.14 + i * 0.1))
            cx = int(w * (0.35 + 0.15 * math.sin(math.radians(phase + i * 40))))
            cy = int(h * (0.38 + 0.08 * math.cos(math.radians(phase + i * 35))))
            col = accent if i % 2 == 0 else light
            draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(*col, 155 - i * 16), width=6)
        draw.ellipse(
            [int(w * 0.52), int(h * 0.12), int(w * 0.92), int(h * 0.12 + w * 0.4)],
            fill=(*accent, 210),
        )
        draw.rectangle([int(w * 0.1), int(h * 0.72), int(w * 0.88), int(h * 0.76)], fill=(*light, 200))
        draw.rectangle([int(w * 0.1), int(h * 0.80), int(w * 0.56), int(h * 0.825)], fill=(*accent, 170))
    elif mode == 1:
        for i in range(7):
            y0 = int(h * (0.12 + i * 0.12))
            pts: list[tuple[int, int]] = []
            for x in range(0, w + 24, 24):
                amp = int(h * (0.045 + (i % 3) * 0.015))
                yy = y0 + int(amp * math.sin(x / (w * 0.18) + i * 0.9 + phase))
                pts.append((x, yy))
            pts.extend([(w, h), (0, h)])
            c = _blend(bg_mid, accent if i % 2 == 0 else light, 0.18 + i * 0.11)
            draw.polygon(pts, fill=(*c, 195))
        r = int(w * 0.17)
        cx, cy = int(w * 0.72), int(h * 0.22)
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(*light, 225))
    elif mode == 2:
        step = w // 6
        for gx in range(step, w, step):
            draw.line([(gx, 0), (gx, h)], fill=(*light, 34), width=2)
        for gy in range(step, h, step):
            draw.line([(0, gy), (w, gy)], fill=(*light, 34), width=2)
        draw.polygon(
            [(int(w * 0.12), int(h * 0.68)), (int(w * 0.52), int(h * 0.16)), (int(w * 0.88), int(h * 0.68))],
            fill=(*accent, 210),
        )
        draw.polygon(
            [(int(w * 0.26), int(h * 0.82)), (int(w * 0.64), int(h * 0.34)), (int(w * 0.94), int(h * 0.82))],
            fill=(*bg_dark, 185),
        )
        draw.ellipse(
            [int(w * 0.16), int(h * 0.14), int(w * 0.44), int(h * 0.14 + w * 0.28)],
            fill=(*light, 220),
        )
    elif mode == 3:
        for i in range(9):
            x0 = int(w * (0.08 + i * 0.095))
            top = int(h * (0.14 + 0.22 * abs(math.sin(i * 0.7 + seed))))
            bot = int(h * (0.86 - 0.14 * abs(math.cos(i * 0.5 + seed))))
            col = accent if i in (2, 5) else (light if i == 7 else _blend(bg_mid, light, 0.3))
            draw.rounded_rectangle([x0, top, x0 + int(w * 0.055), bot], radius=16, fill=(*col, 215))
        draw.arc([int(w * 0.15), int(h * 0.22), int(w * 0.85), int(h * 0.74)], 180, 360, fill=(*light, 220), width=10)
    elif mode == 4:
        cx, cy = w // 2, int(h * 0.44)
        for i in range(12):
            ang = math.radians(i * 30 + phase)
            x2 = cx + int(w * 0.42 * math.cos(ang))
            y2 = cy + int(w * 0.42 * math.sin(ang))
            draw.line([(cx, cy), (x2, y2)], fill=(*light, 65), width=4)
        draw.pieslice([cx - int(w * 0.34), cy - int(w * 0.34), cx + int(w * 0.34), cy + int(w * 0.34)], 210, 30, fill=(*accent, 225))
        draw.pieslice([cx - int(w * 0.24), cy - int(w * 0.24), cx + int(w * 0.24), cy + int(w * 0.24)], 30, 210, fill=(*light, 220))
        draw.ellipse([cx - int(w * 0.1), cy - int(w * 0.1), cx + int(w * 0.1), cy + int(w * 0.1)], fill=(*bg_dark, 255))
        draw.rounded_rectangle([int(w * 0.16), int(h * 0.78), int(w * 0.84), int(h * 0.85)], radius=12, fill=(*bg_mid, 210), outline=(*accent, 180), width=4)
    else:
        for i in range(5):
            inset_x = int(w * (0.08 + i * 0.075))
            inset_y = int(h * (0.08 + i * 0.07))
            col = accent if i == 2 else (light if i == 4 else _blend(bg_mid, accent, i * 0.18))
            draw.rounded_rectangle(
                [inset_x, inset_y, w - inset_x, h - inset_y],
                radius=28,
                outline=(*col, 210),
                width=8,
            )
        draw.ellipse([int(w * 0.28), int(h * 0.32), int(w * 0.72), int(h * 0.32 + w * 0.44)], fill=(*accent, 195))
        draw.ellipse([int(w * 0.42), int(h * 0.44), int(w * 0.68), int(h * 0.44 + w * 0.26)], fill=(*light, 225))

    out = img.resize((width, height), Image.Resampling.LANCZOS)
    path.parent.mkdir(parents=True, exist_ok=True)
    fmt = "JPEG" if path.suffix.lower() in (".jpg", ".jpeg") else "PNG"
    out.save(path, format=fmt, optimize=True)


def write_gallery_dir(
    root: Path,
    g: SyntheticGallery,
    *,
    base_time: datetime,
    page_override: int | None = None,
    width: int = 600,
    height: int = 840,
) -> Path:
    folder = root / f"{g.gid}-{g.title}"
    folder.mkdir(parents=True, exist_ok=True)
    actual_pages = page_override if page_override is not None else max(1, g.pages - g.missing_pages)
    posted_ts = int((base_time - timedelta(days=g.days_ago)).timestamp())

    for idx in range(actual_pages):
        is_reader_hero = g.gid == 9000001 and idx in (0, 1)
        pw, ph = (900, 1260) if is_reader_hero else (width, height)
        render_abstract_art(
            folder / f"{idx + 1:04d}.png",
            width=pw,
            height=ph,
            palette_idx=g.palette_idx + (idx % 3 if idx > 0 else 0),
            pattern_idx=(g.pattern_idx + idx) % 6,
            seed=g.gid + idx * 13,
        )

    sidecar = {
        "version": 1,
        "gid": g.gid,
        "token": g.token,
        "title": g.title,
        "title_jpn": g.title_jpn,
        "category": g.category,
        "uploader": g.uploader,
        "posted": posted_ts,
        "filecount": g.pages,
        "rating": g.rating,
        "tags": list(g.tags),
        "image_quality": "original" if g.gid % 2 == 1 else "resample",
    }
    (folder / ".galleryvault.json").write_text(json.dumps(sidecar, ensure_ascii=False, indent=2), encoding="utf-8")
    return folder


def write_cold_cbz(archive_root: Path, src_dir: Path, g: SyntheticGallery) -> Path:
    hh = f"{(g.gid // 1000) % 100:02d}"
    ii = f"{g.gid % 100:02d}"
    cbz_path = archive_root / "cbz" / hh / ii / f"{g.gid}-{g.title}.cbz"
    cbz_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(cbz_path, "w", compression=zipfile.ZIP_STORED) as zf:
        for file_path in sorted(src_dir.iterdir()):
            if file_path.is_file():
                zf.write(file_path, arcname=file_path.name)
    return cbz_path


SEED_GALLERY_GIDS: frozenset[int] = frozenset(g.gid for g in GALLERIES)
SEED_UPDATE_NEW_GIDS: frozenset[int] = frozenset({9000102, 9000106})
SEED_DOWNLOAD_GIDS: frozenset[int] = frozenset({9000001, 9000005, 9000012, 9000014, 9000091, 9000092})
SEED_ALL_META_GIDS: frozenset[int] = SEED_GALLERY_GIDS | SEED_UPDATE_NEW_GIDS
SEED_LIST_NAMES: frozenset[str] = frozenset({"Color Studies", "Sketch Reference"})
SEED_FAVCAT_NAMES: frozenset[str] = frozenset(f"Favorites {i}" for i in range(10))
_PAGE_PNG_RE = re.compile(r"^\d{4}\.png$")


class SeedSafetyError(RuntimeError):
    pass


def redact_database_url(url: str) -> str:
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    port = f":{parsed.port}" if parsed.port else ""
    scheme = parsed.scheme or "db"
    path = parsed.path or ""
    if host:
        return f"{scheme}://{host}{port}{path}"
    return f"{scheme}:{path}" if path else scheme


def validate_target_paths(library_root: Path, downloads_root: Path, archive_root: Path) -> None:
    resolved = [
        ("library", library_root.resolve()),
        ("downloads", downloads_root.resolve()),
        ("archive", archive_root.resolve()),
    ]
    for label, path in resolved:
        if path == path.parent:
            raise SeedSafetyError(f"{label} directory cannot be filesystem root: {path}")
    for i in range(len(resolved)):
        for j in range(i + 1, len(resolved)):
            la, pa = resolved[i]
            lb, pb = resolved[j]
            if pa == pb or pa in pb.parents or pb in pa.parents:
                raise SeedSafetyError(f"{la} ({pa}) and {lb} ({pb}) must be disjoint directories")


def _inspect_gallery_dir_root(root: Path, expected: dict[str, int], label: str) -> None:
    if not root.exists():
        return
    if not root.is_dir():
        raise SeedSafetyError(f"{label} path is not a directory: {root}")
    for child in sorted(root.iterdir()):
        if child.name not in expected or not child.is_dir() or child.is_symlink():
            raise SeedSafetyError(f"foreign entry in {label} directory: {child}")
        expected_gid = expected[child.name]
        sidecar_path = child / ".galleryvault.json"
        if not sidecar_path.is_file():
            raise SeedSafetyError(f"missing seed sidecar in {label} folder: {child}")
        try:
            sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise SeedSafetyError(f"unreadable sidecar in {label} folder: {child}") from exc
        if not isinstance(sidecar, dict) or sidecar.get("gid") != expected_gid:
            raise SeedSafetyError(f"non-seed sidecar gid in {label} folder: {child}")
        for entry in child.iterdir():
            if entry.is_symlink() or not entry.is_file():
                raise SeedSafetyError(f"foreign entry inside {label} folder: {entry}")
            if entry.name != ".galleryvault.json" and not _PAGE_PNG_RE.match(entry.name):
                raise SeedSafetyError(f"foreign file inside {label} folder: {entry}")


def _inspect_archive_root(archive_root: Path) -> None:
    if not archive_root.exists():
        return
    if not archive_root.is_dir():
        raise SeedSafetyError(f"archive path is not a directory: {archive_root}")
    allowed_files: set[Path] = set()
    allowed_dirs: set[Path] = {archive_root.resolve()}
    for g in GALLERIES:
        if not g.cold:
            continue
        hh = f"{(g.gid // 1000) % 100:02d}"
        ii = f"{g.gid % 100:02d}"
        cbz = (archive_root / "cbz" / hh / ii / f"{g.gid}-{g.title}.cbz").resolve()
        allowed_files.add(cbz)
        cur = cbz.parent
        while cur != archive_root.resolve() and archive_root.resolve() in cur.parents:
            allowed_dirs.add(cur)
            cur = cur.parent
    for entry in sorted(archive_root.rglob("*")):
        if entry.is_symlink():
            raise SeedSafetyError(f"foreign symlink in archive directory: {entry}")
        resolved = entry.resolve()
        if entry.is_dir():
            if resolved not in allowed_dirs:
                raise SeedSafetyError(f"foreign directory in archive directory: {entry}")
        elif resolved not in allowed_files:
            raise SeedSafetyError(f"foreign file in archive directory: {entry}")


def inspect_directories(library_root: Path, downloads_root: Path, archive_root: Path) -> None:
    validate_target_paths(library_root, downloads_root, archive_root)
    expected_library = {f"{g.gid}-{g.title}": g.gid for g in GALLERIES}
    expected_downloads = {f"{g.gid}-{g.title}": g.gid for g in GALLERIES if g.duplicate_in_downloads}
    _inspect_gallery_dir_root(library_root, expected_library, "library")
    _inspect_gallery_dir_root(downloads_root, expected_downloads, "downloads")
    _inspect_archive_root(archive_root)


async def inspect_database() -> None:
    from galleryvault.config import get_settings
    from galleryvault.db.models import (
        AppConfig,
        DownloadTask,
        DuplicateDecision,
        DuplicateIgnore,
        FavoriteItem,
        FavoritesMonitor,
        Gallery,
        GalleryMetadata,
        GalleryUpdate,
        LocalList,
        OnlineReadingProgress,
        ReadingHistory,
        ReadingProgress,
        Series,
        SeriesCloudExclusion,
        SeriesCloudItem,
        SeriesExclusion,
        SeriesItem,
        SeriesItemRemoval,
        SeriesTombstone,
    )
    from galleryvault.db.session import create_database

    settings = get_settings()
    engine, session_factory = create_database(settings)
    try:
        async with session_factory() as session:
            galleries = (await session.execute(select(Gallery.id, Gallery.gid))).all()
            foreign_galleries = [
                (gid, row_id)
                for row_id, gid in galleries
                if gid is None or int(gid) not in SEED_GALLERY_GIDS
            ]
            if foreign_galleries:
                raise SeedSafetyError(
                    f"database contains {len(foreign_galleries)} non-seed gallery row(s)"
                )
            seed_gallery_ids = {int(row_id) for row_id, _gid in galleries}

            fav_gids = (await session.scalars(select(FavoriteItem.gid))).all()
            foreign_favs = [gid for gid in fav_gids if int(gid) not in SEED_ALL_META_GIDS]
            if foreign_favs:
                raise SeedSafetyError(
                    f"database contains {len(foreign_favs)} non-seed favorite item(s)"
                )

            fav_monitors = (await session.scalars(select(FavoritesMonitor.name))).all()
            foreign_monitors = [
                name for name in fav_monitors if name and name not in SEED_FAVCAT_NAMES
            ]
            if foreign_monitors:
                raise SeedSafetyError(
                    f"database contains customized favorite monitor folder(s): {', '.join(foreign_monitors[:3])}"
                )

            list_names = (await session.scalars(select(LocalList.name))).all()
            foreign_lists = [name for name in list_names if name not in SEED_LIST_NAMES]
            if foreign_lists:
                raise SeedSafetyError(
                    f"database contains non-seed local list(s): {', '.join(foreign_lists[:3])}"
                )

            dl_gids = (await session.scalars(select(DownloadTask.gid))).all()
            foreign_dls = [gid for gid in dl_gids if gid is None or int(gid) not in SEED_DOWNLOAD_GIDS]
            if foreign_dls:
                raise SeedSafetyError(
                    f"database contains {len(foreign_dls)} non-seed download task(s)"
                )

            update_rows = (
                await session.execute(select(GalleryUpdate.old_gid, GalleryUpdate.new_gid))
            ).all()
            foreign_updates = [
                row
                for row in update_rows
                if int(row[0]) not in SEED_GALLERY_GIDS or int(row[1]) not in SEED_UPDATE_NEW_GIDS
            ]
            if foreign_updates:
                raise SeedSafetyError(
                    f"database contains {len(foreign_updates)} non-seed gallery update(s)"
                )

            meta_gids = (await session.scalars(select(GalleryMetadata.gid))).all()
            foreign_meta = [gid for gid in meta_gids if int(gid) not in SEED_ALL_META_GIDS]
            if foreign_meta:
                raise SeedSafetyError(
                    f"database contains {len(foreign_meta)} non-seed gallery metadata row(s)"
                )

            for label, model in (
                ("reading progress", ReadingProgress),
                ("reading history", ReadingHistory),
            ):
                g_ids = (await session.scalars(select(model.gallery_id))).all()
                foreign_ids = [gid for gid in g_ids if int(gid) not in seed_gallery_ids]
                if foreign_ids:
                    raise SeedSafetyError(
                        f"database contains {len(foreign_ids)} non-seed {label} row(s)"
                    )

            series_rows = (
                await session.execute(select(Series.id, Series.name, Series.name_manual))
            ).all()
            if series_rows:
                if not seed_gallery_ids:
                    raise SeedSafetyError(
                        f"database contains {len(series_rows)} series row(s) without seed galleries"
                    )
                manual_series = [name for _sid, name, is_manual in series_rows if is_manual]
                if manual_series:
                    raise SeedSafetyError(
                        f"database contains manual series: {', '.join(manual_series[:3])}"
                    )
                series_item_rows = (
                    await session.execute(select(SeriesItem.gallery_id, SeriesItem.source))
                ).all()
                if any(
                    int(gid) not in seed_gallery_ids or source != "auto"
                    for gid, source in series_item_rows
                ):
                    raise SeedSafetyError("database contains non-seed or manual series item(s)")
                cloud_item_rows = (
                    await session.execute(select(SeriesCloudItem.gid, SeriesCloudItem.source))
                ).all()
                if any(
                    int(gid) not in SEED_ALL_META_GIDS or source != "auto"
                    for gid, source in cloud_item_rows
                ):
                    raise SeedSafetyError("database contains non-seed or manual series cloud item(s)")

            for label, model in (
                ("series exclusion", SeriesExclusion),
                ("series cloud exclusion", SeriesCloudExclusion),
                ("series item removal", SeriesItemRemoval),
                ("series tombstone", SeriesTombstone),
                ("online reading progress", OnlineReadingProgress),
                ("duplicate ignore", DuplicateIgnore),
                ("duplicate decision", DuplicateDecision),
            ):
                existing = (await session.scalars(select(model).limit(1))).first()
                if existing is not None:
                    raise SeedSafetyError(f"database contains user {label} record(s)")

            cfg_row = await session.get(AppConfig, "user_settings")
            if (
                cfg_row
                and isinstance(cfg_row.value, dict)
                and (cfg_row.value.get("exhentai_cookies") or cfg_row.value.get("telegram_bot_token"))
            ):
                raise SeedSafetyError("database user_settings contains configured credentials")
    finally:
        await engine.dispose()


def prepare_files(library_root: Path, downloads_root: Path, archive_root: Path, *, clean: bool) -> dict[int, Path]:
    if clean:
        for root in (library_root, downloads_root, archive_root):
            if root.exists():
                for child in root.iterdir():
                    if child.is_dir():
                        shutil.rmtree(child)
                    else:
                        child.unlink()
            root.mkdir(parents=True, exist_ok=True)
    else:
        for root in (library_root, downloads_root, archive_root):
            root.mkdir(parents=True, exist_ok=True)

    base_time = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
    cold_paths: dict[int, Path] = {}

    for g in GALLERIES:
        folder = write_gallery_dir(library_root, g, base_time=base_time)
        if g.duplicate_in_downloads:
            write_gallery_dir(
                downloads_root,
                g,
                base_time=base_time,
                page_override=max(2, g.pages - 1),
                width=520,
                height=728,
            )
        if g.cold:
            cold_paths[g.gid] = write_cold_cbz(archive_root, folder, g)

    return cold_paths


async def seed_database(
    *,
    library_root: Path,
    downloads_root: Path,
    archive_root: Path,
    cold_paths: dict[int, Path],
) -> None:
    from galleryvault.config import get_settings
    from galleryvault.db.models import (
        AppConfig,
        DownloadTask,
        DuplicateGroup,
        FavoriteItem,
        FavoritesMonitor,
        Gallery,
        GalleryMetadata,
        GalleryUpdate,
        LocalList,
        LocalListItem,
        ReadingHistory,
        ReadingProgress,
        Series,
        SeriesCloudItem,
        SeriesItem,
        TaskRun,
    )
    from galleryvault.db.repository import GalleryRepository
    from galleryvault.db.session import create_database, safe_transaction
    from galleryvault.services.ingest import GalleryIngestService
    from galleryvault.services.library import LibraryService
    from galleryvault.services.series import rebuild_series_groups
    from galleryvault.services.thumbnails import ThumbnailService

    settings = get_settings()
    engine, session_factory = create_database(settings)
    base_time = datetime(2026, 12, 24, 18, 0, tzinfo=UTC)

    try:
        async with session_factory() as session, safe_transaction(session):
            for model in (
                GalleryUpdate,
                DownloadTask,
                ReadingHistory,
                ReadingProgress,
                FavoriteItem,
                FavoritesMonitor,
                GalleryMetadata,
                LocalListItem,
                LocalList,
                SeriesCloudItem,
                SeriesItem,
                Series,
                DuplicateGroup,
                Gallery,
                TaskRun,
            ):
                await session.execute(delete(model))
            cfg_row = await session.get(AppConfig, "user_settings")
            current_cfg: dict[str, Any] = dict(cfg_row.value) if cfg_row and isinstance(cfg_row.value, dict) else {}
            current_cfg.update(
                {
                    "library_roots": [str(library_root), str(downloads_root)],
                    "download_root": str(downloads_root),
                    "archive_roots": [str(archive_root)],
                    "title_display": "japanese",
                    "auto_sync_tags": False,
                    "tag_translation_update_interval_minutes": 0,
                    "download_favorites_enabled": False,
                    "global_paused": False,
                    "generate_thumbnails": True,
                }
            )
            if cfg_row is None:
                session.add(AppConfig(key="user_settings", value=current_cfg))
            else:
                cfg_row.value = current_cfg

        lib_service = LibraryService(
            [str(library_root), str(downloads_root)],
            duplicate_policy="keep_first",
        )
        for batch in lib_service.scan_batches():
            async with session_factory() as session, session.begin():
                await GalleryIngestService(session).ingest(batch)

        if lib_service.last_duplicates:
            async with session_factory() as session:
                meta = await GalleryRepository(session).metadata_map(
                    [group.gid for group in lib_service.last_duplicates]
                )
                for group in lib_service.last_duplicates:
                    tags = (meta.get(group.gid) or {}).get("tags") or []
                    for copy in group.all_copies():
                        copy.tags = [
                            {"namespace": t["namespace"], "name": t["name"]}
                            for t in tags
                        ]
            records = [group.record() for group in lib_service.last_duplicates]
            async with session_factory() as session, session.begin():
                await GalleryRepository(session).sync_duplicates(records)

        by_gid_spec = {g.gid: g for g in GALLERIES}
        async with session_factory() as session, safe_transaction(session):
            rows = (await session.execute(select(Gallery))).scalars().all()
            gid_to_gallery: dict[int, Gallery] = {int(row.gid): row for row in rows if row.gid is not None}

            for g in GALLERIES:
                row = gid_to_gallery.get(g.gid)
                if row is None:
                    continue
                row.created_at = base_time - timedelta(days=g.days_ago)
                row.posted_at = base_time - timedelta(days=g.days_ago + 2)
                row.tags_synced_at = base_time
                row.category_refreshed_at = base_time
                row.image_quality = "original" if g.gid % 2 == 1 else "resample"
                if g.local_rating is not None:
                    row.local_rating = g.local_rating
                if g.trashed:
                    row.trashed = True
                    row.trashed_at = base_time - timedelta(hours=6)
                if g.missing_pages > 0:
                    row.file_count = g.pages
                    row.page_count = g.pages
                if g.cold and g.gid in cold_paths:
                    cbz = cold_paths[g.gid]
                    row.storage_tier = "cold"
                    row.storage_type = "cbz"
                    row.storage_path = str(cbz)
                    row.path_hash = hashlib.sha256(str(cbz).encode("utf-8")).hexdigest()
                    row.storage_size = cbz.stat().st_size
                    row.cold_at = base_time - timedelta(hours=12)

            existing_lists = (await session.execute(select(LocalList))).scalars().all()
            if not existing_lists:
                curated = LocalList(name="Color Studies")
                sketch = LocalList(name="Sketch Reference")
                session.add_all([curated, sketch])
                await session.flush()
                for gid in (9000001, 9000002, 9000005, 9000012):
                    if gid in gid_to_gallery:
                        session.add(LocalListItem(list_id=curated.id, gallery_id=gid_to_gallery[gid].id))
                for gid in (9000008, 9000009, 9000010):
                    if gid in gid_to_gallery:
                        session.add(LocalListItem(list_id=sketch.id, gallery_id=gid_to_gallery[gid].id))

            for idx, g in enumerate(g for g in GALLERIES if g.read_page is not None):
                row = gid_to_gallery.get(g.gid)
                if row is None:
                    continue
                read_at = base_time - timedelta(hours=idx * 3 + 1)
                session.add(
                    ReadingProgress(
                        gallery_id=row.id,
                        current_page=g.read_page,
                        total_pages=g.pages,
                        updated_at=read_at,
                    )
                )
                session.add(
                    ReadingHistory(
                        gallery_id=row.id,
                        current_page=g.read_page,
                        total_pages=g.pages,
                        last_read_at=read_at,
                    )
                )

            modes = ["incremental", "incremental", "watch", "incremental", "watch", "force", "watch", "watch", "watch", "watch"]
            for favcat in range(10):
                session.add(
                    FavoritesMonitor(
                        id=favcat + 1,
                        favcat=favcat,
                        name=f"Favorites {favcat}",
                        enabled=favcat in (0, 1, 2, 3, 4),
                        mode=modes[favcat],
                        last_checked_at=base_time - timedelta(hours=favcat + 1),
                        last_success_at=base_time - timedelta(hours=favcat + 1),
                        poll_interval_seconds=21600 if favcat < 3 else 43200,
                    )
                )

            for g in GALLERIES:
                if g.favcat is None:
                    continue
                row = gid_to_gallery.get(g.gid)
                size_bytes = int(row.storage_size or 24_000_000) if row else 24_000_000
                seen_at = base_time - timedelta(days=g.days_ago)
                session.add(
                    GalleryMetadata(
                        gid=g.gid,
                        token=g.token,
                        title=g.title,
                        title_jpn=g.title_jpn,
                        category=g.category,
                        uploader=g.uploader,
                        file_count=g.pages,
                        file_size=size_bytes,
                        rating=g.rating,
                        posted_at=seen_at,
                        tags=list(g.tags),
                    )
                )
                session.add(
                    FavoriteItem(
                        favcat=g.favcat,
                        gid=g.gid,
                        token=g.token,
                        title=g.title,
                        url=f"https://e-hentai.org/g/{g.gid}/{g.token}/",
                        file_size=size_bytes,
                        first_seen_at=seen_at,
                        last_seen_at=base_time - timedelta(hours=2),
                    )
                )

            for old_gid, new_gid, favcat in ((9000002, 9000102, 0), (9000006, 9000106, 1)):
                old_row = gid_to_gallery.get(old_gid)
                spec = by_gid_spec[old_gid]
                if old_row is None:
                    continue
                new_token = f"b2c3d4{new_gid % 10000:04d}"
                session.add(
                    GalleryMetadata(
                        gid=new_gid,
                        token=new_token,
                        title=f"{spec.title} [Revised]",
                        title_jpn=f"{spec.title_jpn} [修订版]",
                        category=spec.category,
                        uploader=spec.uploader,
                        file_count=spec.pages + 2,
                        file_size=36_000_000,
                        rating=spec.rating,
                        posted_at=base_time - timedelta(hours=5),
                        parent_gid=old_gid,
                        tags=list(spec.tags),
                    )
                )
                session.add(
                    FavoriteItem(
                        favcat=favcat,
                        gid=new_gid,
                        token=new_token,
                        title=f"{spec.title} [Revised]",
                        url=f"https://e-hentai.org/g/{new_gid}/{new_token}/",
                        file_size=36_000_000,
                        first_seen_at=base_time - timedelta(hours=5),
                        last_seen_at=base_time - timedelta(hours=1),
                    )
                )
                session.add(
                    GalleryUpdate(
                        gallery_id=old_row.id,
                        old_gid=old_gid,
                        new_gid=new_gid,
                        new_token=new_token,
                        title=f"{spec.title} [Revised]",
                        favcat=favcat,
                        status="pending",
                        detected_at=base_time - timedelta(hours=3),
                    )
                )

            dl_specs = [
                (9000001, "success", "gallery", "original", 10, 10, None, "done", 1),
                (9000005, "success", "archive", "resample", 8, 8, None, "done", 2),
                (9000012, "success", "gallery", "original", 6, 6, None, "done", 4),
                (9000014, "success", "archive", "original", 6, 6, None, "done", 6),
                (9000091, "failed", "gallery", "resample", 4, 12, "ReadTimeout from image node", None, 3),
                (9000092, "cancelled", "gallery", "original", 2, 10, None, None, 5),
            ]
            for gid, status, mode, quality, cur, total, err, ingest, hrs in dl_specs:
                spec = by_gid_spec.get(gid)
                title = spec.title if spec else f"[Studio Sol] Field Notes #{gid % 100}"
                title_jpn = spec.title_jpn if spec else f"[向阳画室] 野外手记 #{gid % 100}"
                cat = spec.category if spec else "Doujinshi"
                started = base_time - timedelta(hours=hrs, minutes=8)
                finished = base_time - timedelta(hours=hrs)
                session.add(
                    DownloadTask(
                        gid=gid,
                        token=f"d1e2f3{gid % 10000:04d}",
                        title=title,
                        title_jpn=title_jpn,
                        status=status,
                        mode=mode,
                        category=cat,
                        quality=quality,
                        archive_status="ok" if gid == 9000012 else None,
                        current_page=cur,
                        total_pages=total,
                        error_message=err,
                        ingest_status=ingest,
                        created_at=started - timedelta(minutes=1),
                        started_at=started,
                        finished_at=finished,
                    )
                )

            task_specs = [
                ("scan", "success", 20, 20, "scanned 20, persisted 20, duplicates 2", 25, 14),
                ("thumbs", "success", 18, 18, "generated 18 covers", 20, 9),
                ("dedup-compute", "success", 18, 18, "fingerprints 18/18, relations updated", 15, 11),
                ("dedup-verify", "success", 18, 18, "checked 2 deletable pairs, 0 failures", 10, 6),
                ("archive", "success", 2, 2, "archived 2 galleries to cold storage", 8, 4),
                ("purge-archived-sources", "success", 2, 2, "purged 2 archived sources", 5, 2),
            ]
            for name, status, done, total, reason, mins_ago, dur_sec in task_specs:
                started = base_time - timedelta(minutes=mins_ago)
                completed = started + timedelta(seconds=dur_sec)
                session.add(
                    TaskRun(
                        name=name,
                        run_id=str(uuid.uuid4()),
                        status=status,
                        cancellable=False,
                        done=done,
                        total=total,
                        reason=reason,
                        started_at=started,
                        completed_at=completed,
                        heartbeat_at=completed,
                    )
                )

        await rebuild_series_groups(session_factory)

        thumb_service = ThumbnailService(settings.thumbnail_cache_dir)
        remote_dir = thumb_service.remote_cover_dir()
        for cloud_gid, pal_idx, pat_idx in ((9000102, 4, 2), (9000106, 3, 4)):
            render_abstract_art(
                remote_dir / f"{cloud_gid}.jpg",
                width=400,
                height=560,
                palette_idx=pal_idx,
                pattern_idx=pat_idx,
                seed=cloud_gid,
            )
        async with session_factory() as session:
            all_rows = (await session.execute(select(Gallery))).scalars().all()
            for row in all_rows:
                cached = thumb_service.cache_path(row.id, 0)
                cached.unlink(missing_ok=True)
                src = Path(row.storage_path)
                if src.is_dir():
                    first = sorted(src.glob("*.png"))
                    if first:
                        thumb_service.get_or_create(row.id, 0, first[0].read_bytes())
                elif src.is_file() and src.suffix.lower() == ".cbz":
                    with zipfile.ZipFile(src, "r") as zf:
                        imgs = sorted(n for n in zf.namelist() if n.lower().endswith(".png"))
                        if imgs:
                            thumb_service.get_or_create(row.id, 0, zf.read(imgs[0]))
    finally:
        await engine.dispose()


def _abort_with_context(
    reason: str,
    *,
    library_root: Path,
    downloads_root: Path,
    archive_root: Path,
    db_target: str,
) -> None:
    print(
        f"Refusing to seed screenshot data: {reason}\n"
        f"  library:   {library_root}\n"
        f"  downloads: {downloads_root}\n"
        f"  archive:   {archive_root}\n"
        f"  database:  {db_target}",
        file=sys.stderr,
    )
    raise SystemExit(2)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--library", type=Path, required=True)
    parser.add_argument("--downloads", type=Path, required=True)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--confirm-seed-overwrite", action="store_true")
    parser.add_argument("--files-only", action="store_true")
    parser.add_argument("--no-clean", action="store_true")
    args = parser.parse_args()

    if args.files_only:
        db_target = "(files-only)"
    else:
        from galleryvault.config import get_settings

        db_target = redact_database_url(get_settings().database_url)

    if not args.confirm_seed_overwrite:
        _abort_with_context(
            "missing --confirm-seed-overwrite confirmation flag",
            library_root=args.library,
            downloads_root=args.downloads,
            archive_root=args.archive,
            db_target=db_target,
        )

    try:
        inspect_directories(args.library, args.downloads, args.archive)
        if not args.files_only:
            asyncio.run(inspect_database())
    except SeedSafetyError as exc:
        _abort_with_context(
            str(exc),
            library_root=args.library,
            downloads_root=args.downloads,
            archive_root=args.archive,
            db_target=db_target,
        )

    cold_paths = prepare_files(args.library, args.downloads, args.archive, clean=not args.no_clean)
    if not args.files_only:
        asyncio.run(
            seed_database(
                library_root=args.library,
                downloads_root=args.downloads,
                archive_root=args.archive,
                cold_paths=cold_paths,
            )
        )


if __name__ == "__main__":
    main()
