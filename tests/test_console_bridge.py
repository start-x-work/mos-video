"""Consoleブリッジ（hp sync / remote.py）の回帰テスト。

Cloudflare実体は使わず、標準ライブラリのHTTPスタブサーバーでAPI契約を模倣する
（本物のFunctions APIとの統合はwrangler pages devに対する手動e2eで検証済み）。
"""

from __future__ import annotations

import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from hp.models import Status, VideoStatus
from hp.ingest import load_status, save_status
from hp.costs import Ledger
from hp.remote import (
    ConsoleClient, ConsoleError, PullOutcome, build_client, ensure_claim_tokens,
    list_console_video_ids, pull_queue, push_video_result,
)
from hp.util import get_logger
from tests.conftest import make_plan_dict

TOKEN = "unit-test-token"


def _next_clock(store) -> str:
    """本物の API の updated_at (ISO文字列) を模す単調増加トークン。"""
    store["clock"] = store.get("clock", 0) + 1
    return f"t{store['clock']}"


class _StubConsole(BaseHTTPRequestHandler):
    """最小限のConsole API契約を実装するスタブ。"""

    store = {}  # クラス変数: {"plans": {...}, "ledger": [], "statuses": {...}, "thumbs": {}}

    def _json(self, data, status=200):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def _authed(self):
        return self.headers.get("authorization") == f"Bearer {TOKEN}"

    def do_GET(self):
        if not self._authed():
            return self._json({"error": "UNAUTHORIZED"}, 401)
        s = self.store
        if self.path.startswith("/api/plans?ids="):
            if s.get("legacy_ids"):
                # API 未デプロイを模す: ?ids=1 が無視され旧形式 {"plans": [...]} を返す
                return self._json({"plans": [
                    {"video_id": vid} for vid in s["plans"]]})
            # 全 video_id を返す軽量一覧（削除検知用・LIMIT なし）
            return self._json({"ids": list(s["plans"].keys())})
        if self.path.startswith("/api/plans?state=QUEUED"):
            plans = [
                {"video_id": vid, "plan": p["plan"]}
                for vid, p in s["plans"].items() if p["queue_state"] == "QUEUED"
            ]
            return self._json({"plans": plans})
        if self.path.startswith("/api/plans?state=PROCESSING"):
            plans = [
                {"video_id": vid, "plan": p["plan"]}
                for vid, p in s["plans"].items() if p["queue_state"] == "PROCESSING"
            ]
            return self._json({"plans": plans})
        if self.path.endswith("/assets"):
            vid = self.path.split("/")[3]
            # 本物の R2 と同様に etag（配信内容の MD5）を付与する。asset_bytes を差し替えると
            # サイズ同一でも etag が変わり、クライアントの内容ハッシュ差分検知を検証できる。
            assets = []
            for a in s["plans"][vid].get("assets", []):
                data = s.get("asset_bytes", {}).get(vid, {}).get(a["name"], b"PNGDATA")
                assets.append({**a, "etag": hashlib.md5(data).hexdigest()})
            return self._json({"assets": assets})
        if "/assets/" in self.path:
            parts = self.path.split("/")
            vid, name = parts[3], parts[5]
            data = s.get("asset_bytes", {}).get(vid, {}).get(name, b"PNGDATA")
            s["downloads"] = s.get("downloads", 0) + 1  # 再DL回数（スキップ検証用）
            self.send_response(200)
            self.send_header("content-type", "image/png")
            self.end_headers()
            self.wfile.write(data)
            return
        # GET /api/plans/:id（claim トークン同期・納品前の updated_at 照合に使う単体取得）
        parts = self.path.split("/")
        if len(parts) == 4 and parts[1] == "api" and parts[2] == "plans":
            vid = parts[3]
            plan = s["plans"].get(vid)
            if plan is None:
                return self._json({"error": "NOT_FOUND"}, 404)
            return self._json({
                "video_id": vid,
                "queue_state": plan["queue_state"],
                "updated_at": plan.get("updated_at"),
                "plan": plan["plan"],
            })
        self._json({"error": "NO_ROUTE"}, 404)

    def do_POST(self):
        if not self._authed():
            return self._json({"error": "UNAUTHORIZED"}, 401)
        length = int(self.headers.get("content-length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        s = self.store
        parts = self.path.split("/")
        if self.path.endswith("/claim"):
            vid = parts[3]
            plan = s["plans"].get(vid)
            claimed = plan and plan["queue_state"] == "QUEUED"
            if claimed:
                plan["queue_state"] = "PROCESSING"
                plan["updated_at"] = _next_clock(s)  # claim トークンを更新
            return self._json({
                "claimed": bool(claimed),
                "updated_at": plan.get("updated_at") if plan else None,
            })
        if self.path.endswith("/reclaim"):
            vid = parts[3]
            plan = s["plans"].get(vid)
            reclaimed = plan and plan["queue_state"] == "PROCESSING"
            if reclaimed:
                plan["updated_at"] = _next_clock(s)  # 新トークン発行
            return self._json({
                "reclaimed": bool(reclaimed),
                "updated_at": plan.get("updated_at") if plan else None,
            })
        if self.path.endswith("/status"):
            vid = parts[3]
            plan = s["plans"].get(vid)
            exp = body.get("expected_updated_at")
            # 楽観ロック: expected_updated_at 指定時、現在の updated_at と不一致なら棄却
            if exp is not None and plan is not None and exp != plan.get("updated_at"):
                return self._json({"video_id": vid, "applied": False})
            s["statuses"][vid] = body
            new_token = None
            if plan is not None:
                plan["updated_at"] = _next_clock(s)  # 適用で updated_at が変わる
                new_token = plan["updated_at"]
            return self._json({"video_id": vid, "applied": True, "updated_at": new_token})
        if self.path == "/api/ledger":
            s["ledger"].extend(body.get("entries", []))
            return self._json({"inserted": len(body.get("entries", []))})
        self._json({"error": "NO_ROUTE"}, 404)

    def do_PUT(self):
        if not self._authed():
            return self._json({"error": "UNAUTHORIZED"}, 401)
        length = int(self.headers.get("content-length") or 0)
        data = self.rfile.read(length)
        if self.path.endswith("/thumb"):
            vid = self.path.split("/")[3]
            self.store["thumbs"][vid] = data
            # 本番 API と同様、thumb は has_thumb のみ（updated_at は楽観ロック用のため触らない）
            plan = self.store["plans"].get(vid)
            if plan is not None:
                plan["has_thumb"] = True
            return self._json({"uploaded": "thumb"}, 201)
        self._json({"error": "NO_ROUTE"}, 404)

    def log_message(self, *args):
        pass


@pytest.fixture
def stub_console():
    _StubConsole.store = {"plans": {}, "ledger": [], "statuses": {}, "thumbs": {}}
    server = HTTPServer(("127.0.0.1", 0), _StubConsole)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}", _StubConsole.store
    server.shutdown()


def test_build_client_requires_token(config, monkeypatch):
    config.console.enabled = True
    config.console.api_base = "http://example.invalid"
    monkeypatch.delenv("HP_CONSOLE_TOKEN", raising=False)
    from hp.remote import ConsoleError

    with pytest.raises(ConsoleError, match="HP_CONSOLE_TOKEN"):
        build_client(config)


def test_build_client_disabled_returns_none(config):
    # リポジトリのconfig.yamlの現在値に依存しないよう、無効化を明示して検証する
    config.console.enabled = False
    assert build_client(config) is None


def test_pull_queue_writes_inbox(config, stub_console, monkeypatch):
    base, store = stub_console
    plan = make_plan_dict("20260707_05_console")
    store["plans"]["20260707_05_console"] = {
        "queue_state": "QUEUED", "plan": plan,
        "assets": [{"name": "cut01.png", "size": 7}],
    }
    logger = get_logger(config.path("logs"))
    client = ConsoleClient(base, TOKEN)

    pulled = pull_queue(config, client, logger)
    assert pulled.video_ids == ["20260707_05_console"]
    assert pulled.reprocess == frozenset()
    plan_path = config.path("inbox_plans") / "20260707_05_console.json"
    assert json.loads(plan_path.read_text(encoding="utf-8"))["video_id"] == "20260707_05_console"
    assert (config.path("inbox_images") / "20260707_05_console" / "cut01.png").read_bytes() == b"PNGDATA"
    # claim済み: 2回目もPROCESSING+ローカルplanは素材同期対象として返す（hp run追跡用）
    assert pull_queue(config, client, logger).video_ids == ["20260707_05_console"]


def test_pull_queue_includes_processing_with_local_plan(config, stub_console):
    """HIGH: PROCESSING+ローカルplanは日跨ぎ hp run が follow-up できるよう pulled に含める。"""
    base, store = stub_console
    vid = "20260101_01_cross-day"
    plan = make_plan_dict(vid)
    plan_path = config.path("inbox_plans") / f"{vid}.json"
    plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    store["plans"][vid] = {
        "queue_state": "PROCESSING",
        "plan": plan,
        "updated_at": "t_local",
        "assets": [{"name": "cut01.png", "size": 7}],
    }
    # #57 の claim でトークン付き status が残る＝このワーカーが所有者（正常な日跨ぎ追跡）
    save_status(
        config.path("data") / "status",
        VideoStatus(video_id=vid, status=Status.DELIVERED,
                    console_managed=True, claim_updated_at="t_local"),
    )
    logger = get_logger(config.path("logs"))
    pulled = pull_queue(config, ConsoleClient(base, TOKEN), logger)
    assert pulled.video_ids == [vid]
    assert pulled.reprocess == frozenset()  # 所有者トークンあり＝reclaim/reprocess しない
    assert (config.path("inbox_images") / vid / "cut01.png").read_bytes() == b"PNGDATA"


def test_push_video_result_sends_status_ledger(config, stub_console):
    base, store = stub_console
    vid = "20260707_06_pushtest"
    store["plans"][vid] = {"queue_state": "PROCESSING", "plan": {}}
    save_status(
        config.path("data") / "status",
        VideoStatus(video_id=vid, status=Status.DELIVERED,
                    formats_rendered=["tiktok"], drive_path="gdrive:x/",
                    duration_sec=15.5, warnings=["w1"]),
    )
    ledger = Ledger(config.path("data"))
    ledger.append(video_id=vid, event="asset", unit="handoff.image", qty=3, jpy=0)
    ledger.append(video_id=vid, event="render", qty=1)

    logger = get_logger(config.path("logs"))
    push_video_result(config, ConsoleClient(base, TOKEN), vid, logger)

    st = store["statuses"][vid]
    assert st["pipeline_status"] == "DELIVERED"
    assert st["formats_rendered"] == ["tiktok"]
    assert st["marginal_cost_jpy"] == 0
    assert st["warnings"] == ["w1"]
    assert len(store["ledger"]) == 2


def test_pull_queue_processing_with_delivered_does_not_reprocess(config, stub_console):
    """P1回帰: ローカル DELIVERED × Console PROCESSING（配信後の状態push未ack）は
    再キューではないため reprocess に含めない。含めると Console 障害中に毎 poll
    force 再レンダ・再納品してしまう。真の再キューは QUEUED claim 分岐で status を
    リセットして区別する（下の test_pull_queue_requeue_resets_local_status 参照）。
    """
    base, store = stub_console
    vid = "20260707_08_push_unacked"
    plan = make_plan_dict(vid)
    plan_path = config.path("inbox_plans") / f"{vid}.json"
    plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    store["plans"][vid] = {
        "queue_state": "PROCESSING",
        "plan": plan,
        "updated_at": "t_local",
        "assets": [{"name": "cut01.png", "size": 7}],
    }
    # 所有者トークン付き DELIVERED（このワーカーが claim・納品済みで push が未ack）
    save_status(
        config.path("data") / "status",
        VideoStatus(video_id=vid, status=Status.DELIVERED,
                    formats_rendered=["tiktok"], console_managed=True,
                    claim_updated_at="t_local"),
    )
    pulled = pull_queue(config, ConsoleClient(base, TOKEN), get_logger(config.path("logs")))
    assert pulled.video_ids == [vid]        # 追跡はする（日跨ぎ PROCESSING）
    assert pulled.reprocess == frozenset()  # が、force 再レンダ対象にはしない
    # ローカル status は触らない（DELIVERED のまま＝二重納品しない）
    local = load_status(config.path("data") / "status", vid)
    assert local is not None and local.status == Status.DELIVERED


def test_pull_queue_marks_delivered_for_reprocess(config, stub_console):
    """HIGH: Console再キュー(QUEUED)でpullしたDELIVERED済みplanは force 再実行対象になる。"""
    base, store = stub_console
    vid = "20260707_07_requeue"
    plan = make_plan_dict(vid)
    store["plans"][vid] = {
        "queue_state": "QUEUED", "plan": plan,
        "assets": [{"name": "cut01.png", "size": 7}],
    }
    save_status(
        config.path("data") / "status",
        VideoStatus(video_id=vid, status=Status.DELIVERED, formats_rendered=["tiktok"]),
    )
    pulled = pull_queue(config, ConsoleClient(base, TOKEN), get_logger(config.path("logs")))
    assert pulled.video_ids == [vid]
    assert pulled.reprocess == frozenset({vid})


def test_pull_queue_requeue_resets_local_status(config, stub_console):
    """HIGH: QUEUED claim（明示的な再処理）はローカル完了 status を PLANNED にリセット
    して意図を永続化する。これにより後続 poll で PROCESSING に見えても、reprocess が
    揮発した後でも status 起点で再レンダされ、古い final.mp4 の再納品を防ぐ。
    """
    base, store = stub_console
    vid = "20260707_09_requeue_reset"
    plan = make_plan_dict(vid)
    store["plans"][vid] = {
        "queue_state": "QUEUED", "plan": plan,
        "assets": [{"name": "cut01.png", "size": 7}],
    }
    save_status(
        config.path("data") / "status",
        VideoStatus(video_id=vid, status=Status.DELIVERED, formats_rendered=["tiktok"]),
    )
    pull_queue(config, ConsoleClient(base, TOKEN), get_logger(config.path("logs")))
    local = load_status(config.path("data") / "status", vid)
    assert local is not None and local.status == Status.PLANNED
    assert local.formats_rendered == []  # 完了痕跡もクリア


def test_pull_queue_requeue_persists_reset_before_fallible_download(
    config, stub_console, monkeypatch
):
    """P1: 再キューの status リセットは claim 直後（fallible な素材DLより前）に永続化する。

    回帰: claim で Console は PROCESSING になる。リセットを素材DLの後に保存していると、
    DL失敗/クラッシュ時にローカルが DELIVERED のまま残り、次 poll の PROCESSING 分岐が
    再処理せず、再キューが恒久的に失われる。
    """
    base, store = stub_console
    vid = "20260707_10_requeue_dlfail"
    plan = make_plan_dict(vid)
    store["plans"][vid] = {
        "queue_state": "QUEUED", "plan": plan,
        "assets": [{"name": "cut01.png", "size": 7}],
    }
    save_status(
        config.path("data") / "status",
        VideoStatus(video_id=vid, status=Status.DELIVERED, formats_rendered=["tiktok"]),
    )
    import hp.remote as remote_mod

    def boom(*args, **kwargs):
        raise ConsoleError("download failed")

    monkeypatch.setattr(remote_mod, "_download_assets", boom)
    with pytest.raises(ConsoleError):
        pull_queue(config, ConsoleClient(base, TOKEN), get_logger(config.path("logs")))
    # 素材DLが落ちても、claim 直後に status は PLANNED へ永続化済み＝再キューは保持される
    local = load_status(config.path("data") / "status", vid)
    assert local is not None and local.status == Status.PLANNED


def test_pull_queue_processing_recovery_refreshes_stale_plan(config, stub_console):
    """P1: PROCESSING 復旧で、ローカルに古い plan が残っていても Console の最新 plan に
    更新する。再キューが status リセット後・plan 書き込み前でクラッシュした場合でも、
    古い plan が再レンダ・再納品されるのを防ぐ。
    """
    base, store = stub_console
    vid = "20260707_11_stale_plan"
    old_plan = make_plan_dict(vid)
    new_plan = make_plan_dict(vid)
    new_plan["cuts"][0]["line"] = "更新後の新しい台詞です。"
    plan_path = config.path("inbox_plans") / f"{vid}.json"
    plan_path.parent.mkdir(parents=True, exist_ok=True)
    plan_path.write_text(json.dumps(old_plan, ensure_ascii=False), encoding="utf-8")
    store["plans"][vid] = {
        "queue_state": "PROCESSING", "plan": new_plan,
        "assets": [{"name": "cut01.png", "size": 7}],
    }
    pull_queue(config, ConsoleClient(base, TOKEN), get_logger(config.path("logs")))
    refreshed = json.loads(plan_path.read_text(encoding="utf-8"))
    assert refreshed["cuts"][0]["line"] == "更新後の新しい台詞です。"


def test_pull_queue_requeue_refreshes_same_size_asset(config, stub_console):
    """HIGH: Console再キューで画像だけ差し替え（ファイルサイズ同一）でもローカル素材を更新する。

    回帰: _download_assets のサイズ一致スキップにより古い cut01.png が残り、
    更新後の台詞＋旧画像で再レンダ・再納品されてしまう。
    """
    base, store = stub_console
    vid = "20260707_20_same_size_asset"
    plan = make_plan_dict(vid)
    img_dir = config.path("inbox_images") / vid
    img_dir.mkdir(parents=True, exist_ok=True)
    old_img = img_dir / "cut01.png"
    old_img.write_bytes(b"OLD_IMG")  # 7 bytes
    store["plans"][vid] = {
        "queue_state": "QUEUED", "plan": plan,
        "assets": [{"name": "cut01.png", "size": 7}],
    }
    store["asset_bytes"] = {vid: {"cut01.png": b"NEW_IMG"}}  # 同じ7バイトの別画像
    save_status(
        config.path("data") / "status",
        VideoStatus(video_id=vid, status=Status.DELIVERED, formats_rendered=["tiktok"]),
    )
    pulled = pull_queue(config, ConsoleClient(base, TOKEN), get_logger(config.path("logs")))
    assert pulled.video_ids == [vid]
    assert pulled.reprocess == frozenset({vid})
    assert old_img.read_bytes() == b"NEW_IMG"  # サイズ同一でも更新される


def test_pull_queue_failed_requeue_resets_local_status(config, stub_console):
    """HIGH: Console再キュー(QUEUED)でpullしたFAILED(deliver)は PLANNED へリセットする。

    回帰: FAILED は failed_step=deliver 時に final.mp4 再利用が有効。plan 更新後の
    再キューでも status をリセットしないと古い final が再納品される。
    """
    base, store = stub_console
    vid = "20260707_21_failed_requeue"
    plan = make_plan_dict(vid)
    store["plans"][vid] = {
        "queue_state": "QUEUED", "plan": plan,
        "assets": [{"name": "cut01.png", "size": 7}],
    }
    save_status(
        config.path("data") / "status",
        VideoStatus(
            video_id=vid, status=Status.FAILED,
            failed_step="deliver", failed_reason="rclone error",
        ),
    )
    pulled = pull_queue(config, ConsoleClient(base, TOKEN), get_logger(config.path("logs")))
    assert pulled.video_ids == [vid]
    assert pulled.reprocess == frozenset({vid})
    local = load_status(config.path("data") / "status", vid)
    assert local is not None and local.status == Status.PLANNED
    assert local.failed_step is None


def _seed_recover_case(config, store, vid, *, local_bytes, server_bytes):
    """PROCESSING復旧pollの状態を作る: plan最新・status=PLANNED・ローカル/サーバ素材を指定。"""
    plan = make_plan_dict(vid)
    plan_path = config.path("inbox_plans") / f"{vid}.json"
    plan_path.parent.mkdir(parents=True, exist_ok=True)
    plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    img_dir = config.path("inbox_images") / vid
    img_dir.mkdir(parents=True, exist_ok=True)
    (img_dir / "cut01.png").write_bytes(local_bytes)
    save_status(
        config.path("data") / "status",
        VideoStatus(video_id=vid, status=Status.PLANNED),
    )
    store["plans"][vid] = {
        "queue_state": "PROCESSING", "plan": plan,  # plan 同一（内容ハッシュのみで判定）
        "assets": [{"name": "cut01.png", "size": len(server_bytes)}],
    }
    store["asset_bytes"] = {vid: {"cut01.png": server_bytes}}
    return img_dir


def test_pull_queue_recovery_refreshes_same_size_swap(config, stub_console):
    """P1根絶: PROCESSING復旧pollでも、plan 不変・同一サイズの別画像に差し替えられていれば
    内容ハッシュ(etag)不一致で確実に再取得する（マーカー不要・素材アップロード完了を待てる）。
    """
    base, store = stub_console
    vid = "20260707_23_recover_swap"
    img_dir = _seed_recover_case(
        config, store, vid, local_bytes=b"OLD_IMG", server_bytes=b"NEW_IMG")  # 同7バイト
    pull_queue(config, ConsoleClient(base, TOKEN), get_logger(config.path("logs")))
    assert (img_dir / "cut01.png").read_bytes() == b"NEW_IMG"  # ハッシュ不一致→再取得
    assert store.get("downloads", 0) == 1


def test_pull_queue_recovery_skips_when_content_identical(config, stub_console):
    """内容一致なら毎poll再DLしない: ローカルとサーバの素材が同一内容なら etag 一致で
    スキップし、大きな hook MP4 等を毎poll再取得する無駄を防ぐ。
    """
    base, store = stub_console
    vid = "20260707_24_recover_same"
    img_dir = _seed_recover_case(
        config, store, vid, local_bytes=b"SAME_IMG", server_bytes=b"SAME_IMG")
    pull_queue(config, ConsoleClient(base, TOKEN), get_logger(config.path("logs")))
    assert (img_dir / "cut01.png").read_bytes() == b"SAME_IMG"
    assert store.get("downloads", 0) == 0  # 内容一致→再DLなし


def test_list_console_video_ids_returns_all(config, stub_console):
    """削除検知の土台: /plans?ids=1 が Console 上の全 video_id を返す。"""
    base, store = stub_console
    for vid in ("20260707_30_a", "20260707_31_b", "20260707_32_c"):
        store["plans"][vid] = {"queue_state": "DELIVERED", "plan": make_plan_dict(vid)}
    ids = list_console_video_ids(ConsoleClient(base, TOKEN))
    assert ids == frozenset({"20260707_30_a", "20260707_31_b", "20260707_32_c"})


def test_pull_queue_marks_console_managed(config, stub_console):
    """pull した plan は console_managed=True で印され、削除検知の対象になる。"""
    base, store = stub_console
    vid = "20260707_33_managed"
    store["plans"][vid] = {
        "queue_state": "QUEUED", "plan": make_plan_dict(vid),
        "assets": [{"name": "cut01.png", "size": 7}],
    }
    pull_queue(config, ConsoleClient(base, TOKEN), get_logger(config.path("logs")))
    st = load_status(config.path("data") / "status", vid)
    assert st is not None and st.console_managed is True


def test_list_console_video_ids_fails_open_on_legacy_response(config, stub_console):
    """P1: API 未デプロイで ?ids=1 が旧形式 {"plans":...} を返したら ConsoleError を投げる。

    ids 欠落を空集合と解釈すると「全 plan 削除済み」と誤判定して全件スキップ（fail-closed）
    してしまうため。呼び出し側 _active_console_ids はこの例外で None（fail-open）に倒す。
    """
    base, store = stub_console
    store["plans"]["20260707_40_x"] = {
        "queue_state": "QUEUED", "plan": make_plan_dict("20260707_40_x")}
    store["legacy_ids"] = True
    with pytest.raises(ConsoleError):
        list_console_video_ids(ConsoleClient(base, TOKEN))


def test_pull_queue_marks_console_managed_before_download_failure(
    config, stub_console, monkeypatch,
):
    """P1: 素材DLが失敗しても console_managed は先に永続化されている。

    印が DL 後だと、DL失敗→その後 force 削除 で local-only 誤判定になり誤制作するため、
    claim 直後・DL より前に印す。
    """
    import hp.remote as remote_mod
    base, store = stub_console
    vid = "20260707_41_dlfail"
    store["plans"][vid] = {
        "queue_state": "QUEUED", "plan": make_plan_dict(vid),
        "assets": [{"name": "cut01.png", "size": 7}],
    }

    def boom(*a, **k):
        raise ConsoleError("素材DL失敗（模擬）")

    monkeypatch.setattr(remote_mod, "_download_assets", boom)
    with pytest.raises(ConsoleError):
        pull_queue(config, ConsoleClient(base, TOKEN), get_logger(config.path("logs")))
    st = load_status(config.path("data") / "status", vid)
    assert st is not None and st.console_managed is True  # DL失敗前に印済み


def test_pull_queue_stores_claim_token(config, stub_console):
    """claim 時の updated_at を楽観ロックのトークンとしてローカル status に保存する。"""
    base, store = stub_console
    vid = "20260707_52_token"
    store["plans"][vid] = {
        "queue_state": "QUEUED", "plan": make_plan_dict(vid),
        "assets": [{"name": "cut01.png", "size": 7}],
    }
    pull_queue(config, ConsoleClient(base, TOKEN), get_logger(config.path("logs")))
    st = load_status(config.path("data") / "status", vid)
    assert st is not None and st.claim_updated_at is not None


def test_push_video_result_applied_when_token_matches(config, stub_console):
    """トークン一致時は状態反映が適用される（applied=true・statuses に記録）。"""
    base, store = stub_console
    vid = "20260707_53_match"
    store["plans"][vid] = {
        "queue_state": "PROCESSING", "plan": make_plan_dict(vid), "updated_at": "t1"}
    save_status(
        config.path("data") / "status",
        VideoStatus(video_id=vid, status=Status.DELIVERED,
                    formats_rendered=["tiktok"], claim_updated_at="t1"),
    )
    push_video_result(config, ConsoleClient(base, TOKEN), vid, get_logger(config.path("logs")))
    assert store["statuses"].get(vid) is not None
    assert store["statuses"][vid]["pipeline_status"] == "DELIVERED"


def test_push_video_result_rejected_when_token_stale(config, stub_console):
    """楽観ロック: claim 後に ↺QUEUED で updated_at が変われば、古い render の DELIVERED
    push は適用されない（applied=false）。Console 状態・台帳は上書きされず、再キューが残る。
    """
    base, store = stub_console
    vid = "20260707_54_stale"
    store["plans"][vid] = {
        "queue_state": "PROCESSING", "plan": make_plan_dict(vid), "updated_at": "t1"}
    save_status(
        config.path("data") / "status",
        VideoStatus(video_id=vid, status=Status.DELIVERED,
                    formats_rendered=["tiktok"], claim_updated_at="t1"),
    )
    store["plans"][vid]["updated_at"] = "t2"  # ↺QUEUED 相当でトークン失効
    push_video_result(config, ConsoleClient(base, TOKEN), vid, get_logger(config.path("logs")))
    assert vid not in store["statuses"]  # 棄却され記録されない
    assert store["ledger"] == []  # 台帳も送られない


def test_push_video_result_refreshes_token_for_idempotent_retry(config, stub_console):
    """P1: 状態反映が適用されたら新 updated_at をトークンとして保存し、台帳/サムネ再送
    （次 poll の push_batch 再試行）でも自分の更新を弾かず冪等に再反映できる。
    """
    base, store = stub_console
    vid = "20260707_55_retry"
    store["plans"][vid] = {
        "queue_state": "PROCESSING", "plan": make_plan_dict(vid), "updated_at": "t1"}
    save_status(
        config.path("data") / "status",
        VideoStatus(video_id=vid, status=Status.DELIVERED,
                    formats_rendered=["tiktok"], claim_updated_at="t1"),
    )
    logger = get_logger(config.path("logs"))
    push_video_result(config, ConsoleClient(base, TOKEN), vid, logger)
    st = load_status(config.path("data") / "status", vid)
    # ローカルトークンが Console の新 updated_at に更新されている
    assert st is not None and st.claim_updated_at == store["plans"][vid]["updated_at"]
    # 再送（2回目）も棄却されず適用される
    store["statuses"].pop(vid, None)
    push_video_result(config, ConsoleClient(base, TOKEN), vid, logger)
    assert store["statuses"].get(vid) is not None


def test_pull_queue_recovers_processing_plan_missing_locally(config, stub_console):
    """PROCESSING 復旧: ローカルに plan が無い PROCESSING を再取得し console_managed を印す。

    復旧分岐（plan ファイル不在）が _mark_console_pull を正しく呼ぶ回帰（旧名残存の
    NameError で毎 poll 落ちて plan が永久スタックしないこと）。
    """
    base, store = stub_console
    vid = "20260707_60_recover"
    store["plans"][vid] = {
        "queue_state": "PROCESSING", "plan": make_plan_dict(vid),
        "assets": [{"name": "cut01.png", "size": 7}],
    }  # ローカルに plan ファイルは無い（クラッシュ復旧想定）
    pulled = pull_queue(config, ConsoleClient(base, TOKEN), get_logger(config.path("logs")))
    assert vid in pulled.video_ids
    assert (config.path("inbox_plans") / f"{vid}.json").exists()
    st = load_status(config.path("data") / "status", vid)
    assert st is not None and st.console_managed is True


def test_mark_console_pull_skips_write_when_unchanged(config, monkeypatch):
    """P1: 変化が無ければ書き戻さない（毎 poll の無条件 save による読取→書込レースを回避）。"""
    import hp.remote as remote_mod

    status_dir = config.path("data") / "status"
    save_status(status_dir, VideoStatus(
        video_id="20260707_61_noop", status=Status.DELIVERED,
        console_managed=True, claim_updated_at="t1"))
    calls = []
    monkeypatch.setattr(remote_mod, "save_status", lambda d, s: calls.append(s.video_id))
    remote_mod._mark_console_pull(status_dir, "20260707_61_noop")  # 既に印済・トークン保持→無書込
    assert calls == []
    remote_mod._mark_console_pull(status_dir, "20260707_61_noop", "t2")  # トークン変化→書込
    assert calls == ["20260707_61_noop"]


def test_processing_recovery_tokenless_reclaims_and_resets(config, stub_console):
    """tokenless 復旧: 一覧の updated_at を拾わず /reclaim で atomic に所有権を取り直し、
    status を PLANNED にリセットして現在の plan から再レンダさせる（古い結果を push しない）。
    """
    base, store = stub_console
    vid = "20260707_64_reclaim"
    plan_path = config.path("inbox_plans") / f"{vid}.json"
    plan_path.write_text(json.dumps(make_plan_dict(vid), ensure_ascii=False), encoding="utf-8")
    store["plans"][vid] = {
        "queue_state": "PROCESSING", "plan": make_plan_dict(vid),
        "updated_at": "t_console", "assets": [{"name": "cut01.png", "size": 7}],
    }
    # tokenless（claim直後クラッシュ/移行 plan）で、ローカルは古い DELIVERED
    save_status(
        config.path("data") / "status",
        VideoStatus(video_id=vid, status=Status.DELIVERED,
                    console_managed=True, claim_updated_at=None),
    )
    pulled = pull_queue(config, ConsoleClient(base, TOKEN), get_logger(config.path("logs")))
    st = load_status(config.path("data") / "status", vid)
    assert st is not None
    assert st.status == Status.PLANNED             # 現在の plan から再レンダさせる
    assert st.claim_updated_at not in (None, "t_console")  # reclaim で発行された新トークン
    assert vid in pulled.reprocess


def test_processing_recovery_with_token_keeps_and_no_reclaim(config, stub_console):
    """トークンあり（このワーカーが claim 済み＝未ack復旧）は reclaim/リセットせず、
    既存トークンを保持して再 push できるようにする（不要な再レンダを避ける）。
    """
    base, store = stub_console
    vid = "20260707_65_untacked"
    plan_path = config.path("inbox_plans") / f"{vid}.json"
    plan_path.write_text(json.dumps(make_plan_dict(vid), ensure_ascii=False), encoding="utf-8")
    store["plans"][vid] = {
        "queue_state": "PROCESSING", "plan": make_plan_dict(vid),
        "updated_at": "t_local", "assets": [{"name": "cut01.png", "size": 7}],
    }
    save_status(
        config.path("data") / "status",
        VideoStatus(video_id=vid, status=Status.DELIVERED,
                    console_managed=True, claim_updated_at="t_local"),
    )
    pulled = pull_queue(config, ConsoleClient(base, TOKEN), get_logger(config.path("logs")))
    st = load_status(config.path("data") / "status", vid)
    assert st is not None and st.status == Status.DELIVERED   # リセットしない
    assert st.claim_updated_at == "t_local"                   # 既存トークン保持
    assert vid not in pulled.reprocess


def test_reclaim_processing_returns_none_when_not_processing(config, stub_console):
    """reclaim 失敗（既に PROCESSING でない＝↺QUEUED 済み等）なら見送り（None）。"""
    import hp.remote as remote_mod

    base, store = stub_console
    vid = "20260707_66_notproc"
    store["plans"][vid] = {"queue_state": "QUEUED", "plan": make_plan_dict(vid)}
    result = remote_mod._reclaim_processing(
        config.path("data") / "status", ConsoleClient(base, TOKEN), vid)
    assert result is None


def test_push_delivered_after_thumb_does_not_invalidate_token(config, stub_console):
    """P1: サムネ PUT が updated_at を進めないため、--no-deliver→通常 run の2段階 push で
    DELIVERED が楽観ロック棄却されず Console に反映される。

    回帰: thumb PUT が updated_at を更新すると、RENDERED push 直後のトークンが失効し、
    後続の DELIVERED push が永久に applied=false になる（Console が RENDERED のまま固着）。
    """
    base, store = stub_console
    vid = "20260707_67_thumb_token"
    store["plans"][vid] = {
        "queue_state": "PROCESSING", "plan": make_plan_dict(vid), "updated_at": "t1"}
    save_status(
        config.path("data") / "status",
        VideoStatus(video_id=vid, status=Status.RENDERED,
                    formats_rendered=["tiktok"], claim_updated_at="t1"),
    )
    thumb = config.path("outbox") / vid[:8] / vid / "thumb.jpg"
    thumb.parent.mkdir(parents=True, exist_ok=True)
    thumb.write_bytes(b"JPEGDATA")
    logger = get_logger(config.path("logs"))
    client = ConsoleClient(base, TOKEN)

    push_video_result(config, client, vid, logger)  # RENDERED + thumb
    token_after_rendered = load_status(config.path("data") / "status", vid).claim_updated_at
    assert token_after_rendered is not None
    assert store["plans"][vid]["updated_at"] == token_after_rendered  # thumb で失効していない

    save_status(
        config.path("data") / "status",
        VideoStatus(video_id=vid, status=Status.DELIVERED,
                    formats_rendered=["tiktok"], claim_updated_at=token_after_rendered),
    )
    store["statuses"].pop(vid, None)
    push_video_result(config, client, vid, logger)  # DELIVERED（2段階目）
    assert store["statuses"][vid]["pipeline_status"] == "DELIVERED"


def test_pull_queue_requeue_reset_preserves_console_managed_before_mark(
    config, stub_console, monkeypatch,
):
    """#67: 再キューの status リセットは console_managed と claim トークンを同一 write で永続化。

    回帰: PLANNED だけ先に save すると _mark_console_pull 前のクラッシュで console_managed
    が落ち、Console 削除検知が効かず削除済み plan を制作・納品しうる。
    """
    base, store = stub_console
    vid = "20260707_68_requeue_crash"
    plan = make_plan_dict(vid)
    store["plans"][vid] = {
        "queue_state": "QUEUED", "plan": plan,
        "assets": [{"name": "cut01.png", "size": 7}],
    }
    save_status(
        config.path("data") / "status",
        VideoStatus(
            video_id=vid, status=Status.DELIVERED, console_managed=True,
            formats_rendered=["tiktok"], claim_updated_at="old",
        ),
    )
    import hp.remote as remote_mod

    def crash_before_mark(*args, **kwargs):
        raise RuntimeError("simulated crash before _mark_console_pull")

    monkeypatch.setattr(remote_mod, "_mark_console_pull", crash_before_mark)
    with pytest.raises(RuntimeError, match="simulated crash"):
        pull_queue(config, ConsoleClient(base, TOKEN), get_logger(config.path("logs")))
    local = load_status(config.path("data") / "status", vid)
    assert local is not None and local.status == Status.PLANNED
    assert local.console_managed is True
    assert local.claim_updated_at is not None and local.claim_updated_at != "old"


def test_push_rejected_when_console_managed_without_token_and_requeued(config, stub_console):
    """#69: 移行(backfill)で claim トークンが無い console_managed plan は楽観ロックが効かず、
    ↺QUEUED 後の DELIVERED push が再キューを DONE で握り潰す。

    回帰: expected_updated_at 未指定の無条件 push が、Console 再キュー(トークン更新)を
    無視して DELIVERED/DONE に上書きする。fail-closed で見送られること。
    """
    base, store = stub_console
    vid = "20260707_69_tokenless_stomp"
    store["plans"][vid] = {
        "queue_state": "QUEUED", "plan": make_plan_dict(vid), "updated_at": "t2",
    }
    save_status(
        config.path("data") / "status",
        VideoStatus(
            video_id=vid, status=Status.DELIVERED, console_managed=True,
            formats_rendered=["tiktok"], claim_updated_at=None,
        ),
    )
    push_video_result(config, ConsoleClient(base, TOKEN), vid, get_logger(config.path("logs")))
    assert vid not in store["statuses"]  # 棄却または見送り（再キューが握り潰されない）
    assert store["plans"][vid]["queue_state"] == "QUEUED"


def test_ensure_claim_tokens_syncs_from_console(config, stub_console):
    """#69: バッチ開始前に Console の updated_at を claim トークンとして同期する。"""
    base, store = stub_console
    vid = "20260707_70_sync"
    store["plans"][vid] = {
        "queue_state": "PROCESSING", "plan": make_plan_dict(vid), "updated_at": "t1",
    }
    save_status(
        config.path("data") / "status",
        VideoStatus(video_id=vid, status=Status.PLANNED, console_managed=True),
    )
    ensure_claim_tokens(
        config, ConsoleClient(base, TOKEN), get_logger(config.path("logs")))
    st = load_status(config.path("data") / "status", vid)
    assert st is not None and st.claim_updated_at == "t1"


def test_process_video_aborts_deliver_when_console_requeued_before_deliver(
    project, config, stub_console, fake_rclone, monkeypatch,
):
    """#70: poll 先頭以外の Console ↺QUEUED(updated_at 変更)を納品前 API 照合で検知し、
    古い render の Drive 転送を防ぐ（pull_queue 未実行でもローカル token は t1 のまま）。
    """
    import threading

    from hp.pipeline import process_video
    from tests.conftest import StubTTSAdapter, add_images, write_plan

    base, store = stub_console
    config.console.enabled = True
    config.console.api_base = base
    monkeypatch.setenv("HP_CONSOLE_TOKEN", TOKEN)

    plan_dict = make_plan_dict(formats=["tiktok"])
    vid = plan_dict["video_id"]
    write_plan(project, plan_dict)
    add_images(project, vid, [1, 2, 3])
    store["plans"][vid] = {
        "queue_state": "PROCESSING", "plan": plan_dict, "updated_at": "t1",
    }
    save_status(
        config.path("data") / "status",
        VideoStatus(
            video_id=vid, status=Status.PLANNED, console_managed=True,
            claim_updated_at="t1",
        ),
    )

    gate = threading.Event()
    released = threading.Event()

    class SlowTTS(StubTTSAdapter):
        def synthesize(self, text, out_path):
            gate.set()
            released.wait(timeout=5)
            return super().synthesize(text, out_path)

    result_holder: list = []

    def run_render():
        result_holder.append(
            process_video(
                config.path("inbox_plans") / f"{vid}.json",
                config,
                tts_adapter=SlowTTS(),
            )
        )

    t = threading.Thread(target=run_render)
    t.start()
    assert gate.wait(timeout=10)
    store["plans"][vid]["queue_state"] = "QUEUED"
    store["plans"][vid]["updated_at"] = "t_requeue"
    released.set()
    t.join(timeout=120)

    assert result_holder
    assert result_holder[0].status != Status.DELIVERED
    assert not list(fake_rclone.rglob("final.mp4"))
