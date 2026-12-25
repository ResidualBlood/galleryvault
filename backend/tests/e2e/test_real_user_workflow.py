import asyncio
import contextlib
import os
import uuid

import httpx
import pytest

E2E_BASE_URL = os.getenv("E2E_BASE_URL", "http://127.0.0.1:8001").rstrip("/")
E2E_OPT_IN = bool(os.getenv("E2E_PASSWORD") or os.getenv("E2E_BASE_URL"))
E2E_PASSWORD = os.getenv("E2E_PASSWORD") or os.getenv("LOGIN_PASSWORD") or ""

pytestmark = pytest.mark.skipif(
    not E2E_OPT_IN,
    reason="real-backend E2E is opt-in: set E2E_PASSWORD or E2E_BASE_URL to run",
)


def check_e2e_prerequisites(base_url: str) -> None:
    if (os.getenv("CI") == "true" or os.getenv("GITHUB_ACTIONS") == "true") and os.getenv("RUN_E2E") != "1":
        pytest.skip("Skipping E2E in CI environment without running test stack")

    try:
        with httpx.Client(base_url=base_url, timeout=1.0) as client:
            client.get("/healthz")
    except Exception:  # noqa: BLE001
        pytest.skip("E2E test requires running backend test stack")


@pytest.fixture(autouse=True)
def _ensure_e2e_environment() -> None:
    check_e2e_prerequisites(E2E_BASE_URL)


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_real_user_workflow_e2e():
    check_e2e_prerequisites(E2E_BASE_URL)
    target_gallery_id: int | None = None
    created_list_id: int | None = None
    created_list_ids: list[int] = []
    created_gallery_ids: list[int] = []
    created_fav_gids: list[int] = []
    active_gid: int | None = None
    active_token: str | None = None

    async with httpx.AsyncClient(base_url=E2E_BASE_URL, timeout=30.0, follow_redirects=False) as client:
        try:
            login_resp = await client.post("/login", data={"password": E2E_PASSWORD})
            assert login_resp.status_code in {200, 302, 303}, f"Login failed: {login_resp.status_code}"
            session_cookie = client.cookies.get("galleryvault_session") or client.cookies.get("session")
            csrf_token = client.cookies.get("galleryvault_csrf") or login_resp.cookies.get("galleryvault_csrf")
            if csrf_token:
                client.headers["x-csrf-token"] = csrf_token
            if login_resp.status_code in {302, 303}:
                assert session_cookie or len(client.cookies) > 0, "No session cookie set on redirect"

            session_resp = await client.get("/api/auth/session")
            assert session_resp.status_code == 200, f"Get session failed: {session_resp.text}"

            settings_resp = await client.get("/api/settings")
            assert settings_resp.status_code == 200, f"Get settings failed: {settings_resp.text}"
            settings_data = settings_resp.json()
            assert isinstance(settings_data, dict)

            patch_settings_resp = await client.post(
                "/api/settings",
                json={"exhentai_base_url": "https://e-hentai.org"},
            )
            assert patch_settings_resp.status_code in {200, 204}, f"Update settings failed: {patch_settings_resp.text}"

            target_gallery_info = None
            eh_search_resp = await client.get(
                "/api/eh/search",
                params={"q": "misc", "category": "misc", "min_rating": 0},
            )
            if eh_search_resp.status_code == 200:
                search_data = eh_search_resp.json()
                items = search_data.get("items", [])
                for it in items:
                    pages = it.get("pages")
                    if pages is not None and 1 <= int(pages) <= 5 and it.get("gid") and it.get("token"):
                        target_gallery_info = it
                        break

            local_list_resp = await client.get("/api/galleries", params={"page_size": 10})
            assert local_list_resp.status_code == 200, f"List galleries failed: {local_list_resp.text}"

            if target_gallery_info is not None:
                active_gid = int(target_gallery_info["gid"])
                active_token = str(target_gallery_info["token"])
                title = target_gallery_info.get("title") or "e2e_test_gallery"

                dl_resp = await client.post(
                    "/api/downloads",
                    json={"gid": active_gid, "token": active_token, "title": title, "mode": "gallery"},
                )
                assert dl_resp.status_code in {200, 202, 409}, f"Download dispatch failed: {dl_resp.text}"

                for _ in range(15):
                    await asyncio.sleep(2)
                    status_resp = await client.get("/api/downloads")
                    if status_resp.status_code == 200:
                        dl_list = status_resp.json().get("items", [])
                        matched = next((d for d in dl_list if d.get("gid") == active_gid), None)
                        if matched and matched.get("status") in {"completed", "failed", "cancelled"}:
                            break

            refreshed_list = await client.get("/api/galleries", params={"page_size": 10})
            assert refreshed_list.status_code == 200
            current_local_items = refreshed_list.json().get("items", [])

            if current_local_items:
                picked = current_local_items[0]
                target_gallery_id = picked["id"]
                active_gid = picked.get("gid")
                active_token = picked.get("token")
                created_gallery_ids.append(target_gallery_id)

            if target_gallery_id is not None:
                patch_local_resp = await client.patch(
                    f"/api/galleries/{target_gallery_id}/local",
                    json={
                        "local_rating": 5,
                        "local_note": "e2e_verification_note",
                        "local_tags": ["e2e_test_tag"],
                    },
                )
                assert patch_local_resp.status_code == 200, f"Patch local metadata failed: {patch_local_resp.text}"
                local_meta = patch_local_resp.json()
                assert local_meta.get("local_rating") == 5
                assert local_meta.get("local_note") == "e2e_verification_note"

                progress_put_resp = await client.put(
                    f"/api/galleries/{target_gallery_id}/progress",
                    json={"current_page": 1, "total_pages": 5},
                )
                assert progress_put_resp.status_code == 200, f"Save progress failed: {progress_put_resp.text}"

                progress_get_resp = await client.get(f"/api/galleries/{target_gallery_id}/progress")
                assert progress_get_resp.status_code == 200
                assert progress_get_resp.json().get("current_page") == 1

                progress_del_resp = await client.delete(f"/api/galleries/{target_gallery_id}/progress")
                assert progress_del_resp.status_code == 204, f"Delete progress failed: {progress_del_resp.text}"

            fav_cats_resp = await client.get("/api/favorites/categories")
            assert fav_cats_resp.status_code == 200, f"Get favorite categories failed: {fav_cats_resp.text}"
            fav_cats = fav_cats_resp.json()
            assert isinstance(fav_cats, list)

            if active_gid and active_token:
                created_fav_gids.append(active_gid)
                add_fav_resp = await client.post(
                    "/api/favorites/add",
                    json={
                        "favcat": 0,
                        "items": [{"gid": active_gid, "token": active_token, "note": "e2e_fav_note"}],
                    },
                )
                assert add_fav_resp.status_code in {200, 422, 502}

                note_resp = await client.post(
                    "/api/favorites/note",
                    json={"gid": active_gid, "token": active_token, "favcat": 0, "note": "updated_e2e_note"},
                )
                assert note_resp.status_code in {200, 422, 502}

                move_resp = await client.post(
                    "/api/favorites/move",
                    json={"gids": [active_gid], "target_favcat": 1},
                )
                assert move_resp.status_code in {200, 422, 502}

                remove_fav_resp = await client.post(
                    "/api/favorites/remove",
                    json={"gids": [active_gid], "delete_local": False},
                )
                assert remove_fav_resp.status_code in {200, 422, 502}

            dup_scan_resp = await client.post("/api/favorites/duplicates/scan")
            assert dup_scan_resp.status_code in {202, 409}, f"Dup scan trigger failed: {dup_scan_resp.text}"
            dup_status_resp = await client.get("/api/favorites/duplicates/status")
            assert dup_status_resp.status_code == 200, f"Dup scan status failed: {dup_status_resp.text}"

            list_name = f"e2e_list_{uuid.uuid4().hex[:6]}"
            new_list_resp = await client.post("/api/lists", json={"name": list_name})
            assert new_list_resp.status_code == 201, f"Create list failed: {new_list_resp.text}"
            list_info = new_list_resp.json()
            list_id = list_info["id"]
            created_list_id = list_id
            created_list_ids.append(list_id)

            all_lists_resp = await client.get("/api/lists")
            assert all_lists_resp.status_code == 200
            assert any(l["id"] == list_id for l in all_lists_resp.json().get("items", []))

            if target_gallery_id is not None:
                add_item_resp = await client.post(
                    f"/api/lists/{list_id}/items",
                    json={"gallery_ids": [target_gallery_id]},
                )
                assert add_item_resp.status_code == 200, f"Add item to list failed: {add_item_resp.text}"

                lists_of_gallery = await client.get(
                    f"/api/galleries/{target_gallery_id}/lists"
                )
                assert lists_of_gallery.status_code == 200
                assert any(
                    item["id"] == list_id
                    for item in lists_of_gallery.json().get("items", [])
                )

                rm_item_resp = await client.post(
                    f"/api/lists/{list_id}/items/remove",
                    json={"gallery_ids": [target_gallery_id]},
                )
                assert rm_item_resp.status_code == 200, f"Remove item from list failed: {rm_item_resp.text}"

                lists_after_remove = await client.get(
                    f"/api/galleries/{target_gallery_id}/lists"
                )
                assert lists_after_remove.status_code == 200
                assert all(
                    item["id"] != list_id
                    for item in lists_after_remove.json().get("items", [])
                )

            renamed_name = f"{list_name}_renamed"
            rename_resp = await client.patch(f"/api/lists/{list_id}", json={"name": renamed_name})
            assert rename_resp.status_code == 200, f"Rename list failed: {rename_resp.text}"
            assert rename_resp.json().get("name") == renamed_name

            del_list_resp = await client.delete(f"/api/lists/{list_id}")
            assert del_list_resp.status_code == 200, f"Delete list failed: {del_list_resp.text}"
            created_list_ids.remove(list_id)

            cross_dup_resp = await client.get("/api/library/duplicates/cross-gid")
            assert cross_dup_resp.status_code == 200, f"Cross-gid duplicates failed: {cross_dup_resp.text}"

            scan_dup_resp = await client.get("/api/scan/duplicates")
            assert scan_dup_resp.status_code == 200, f"Scan duplicates failed: {scan_dup_resp.text}"

            integrity_resp = await client.get("/api/galleries/integrity")
            assert integrity_resp.status_code == 200, f"List integrity issues failed: {integrity_resp.text}"

            integrity_trigger = await client.post("/api/galleries/integrity/scan")
            assert integrity_trigger.status_code == 202, f"Trigger integrity scan failed: {integrity_trigger.text}"

            archive_status_resp = await client.get("/api/archive")
            assert archive_status_resp.status_code == 200, f"Get archive status failed: {archive_status_resp.text}"

            if target_gallery_id is not None:
                cbz_resp = await client.get(f"/api/galleries/{target_gallery_id}/export.cbz")
                assert cbz_resp.status_code in {200, 404, 500}

            if target_gallery_id is not None:
                del_soft_resp = await client.delete(
                    f"/api/galleries/{target_gallery_id}",
                    params={"delete_files": False},
                )
                assert del_soft_resp.status_code == 204, f"Soft delete failed: {del_soft_resp.text}"

                trash_resp = await client.get("/api/galleries/trash")
                assert trash_resp.status_code == 200, f"Get trash failed: {trash_resp.text}"
                trashed_ids = [item["id"] for item in trash_resp.json().get("items", [])]
                assert target_gallery_id in trashed_ids, f"Gallery {target_gallery_id} not found in trash"

                restore_resp = await client.post(
                    "/api/galleries/restore",
                    json={"ids": [target_gallery_id]},
                )
                assert restore_resp.status_code == 200, f"Restore gallery failed: {restore_resp.text}"
                assert restore_resp.json().get("restored", 0) >= 1

            logs_resp = await client.get("/api/logs")
            assert logs_resp.status_code == 200, f"Get logs failed: {logs_resp.text}"
            logs_data = logs_resp.json()
            assert "running" in logs_data and "finished" in logs_data

            sys_logs_resp = await client.get("/api/system/logs")
            assert sys_logs_resp.status_code == 200, f"Get system logs failed: {sys_logs_resp.text}"

        finally:
            cleanup_lids = set(created_list_ids)
            if created_list_id is not None:
                cleanup_lids.add(created_list_id)
            for lid in cleanup_lids:
                with contextlib.suppress(httpx.HTTPError):
                    await client.delete(f"/api/lists/{lid}")

            if created_fav_gids:
                with contextlib.suppress(httpx.HTTPError):
                    await client.post(
                        "/api/favorites/remove",
                        json={"gids": created_fav_gids, "delete_local": False},
                    )

            if target_gallery_id is not None:
                with contextlib.suppress(httpx.HTTPError):
                    await client.patch(
                        f"/api/galleries/{target_gallery_id}/local",
                        json={"local_rating": None, "local_note": "", "local_tags": []},
                    )
                with contextlib.suppress(httpx.HTTPError):
                    await client.delete(f"/api/galleries/{target_gallery_id}/progress")
