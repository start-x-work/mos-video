"""Video-OS Console（Cloudflare Pages）との同期ブリッジ。

ページ側で投入されたplanキューをローカルへpullし、レンダリング後の
状態・コスト台帳・サムネイルをpushする。依存追加を避けるため
標準ライブラリ（urllib）のみで実装する。

レンダリング自体は従来どおりローカル（ffmpeg）。本モジュールは転送のみを担い、
実装原則（サブスクUI自動操作なし・有料API既定OFF）には影響しない。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from hp.config import Config
from hp.costs import Ledger
from hp.ingest import load_status, save_status
from hp.models import Status, VideoStatus
from hp.util import ensure_dir


@dataclass
class PullOutcome:
    """pull_queue の戻り値。reprocess は Console 再キュー投入で force 再実行が必要な video_id。"""

    video_ids: list[str] = field(default_factory=list)
    reprocess: frozenset[str] = frozenset()


class ConsoleError(RuntimeError):
    pass


class ConsoleClient:
    def __init__(self, api_base: str, token: str, timeout: int = 60):
        self.base = api_base.rstrip("/") + "/api"
        self.token = token
        self.timeout = timeout

    def _request(self, method: str, path: str, body: bytes | None = None,
                 content_type: str = "application/json") -> tuple[int, bytes]:
        req = urllib.request.Request(
            f"{self.base}{path}", data=body, method=method,
            headers={
                "authorization": f"Bearer {self.token}",
                "content-type": content_type,
                # Cloudflareのボット対策(error 1010)は既定の"Python-urllib"UAを弾くため、
                # 一般的なブラウザ相当のUAを名乗る（自社Pagesへの正規APIアクセス）
                "user-agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/126.0.0.0 Safari/537.36 Video-OS-hp/1.0"
                ),
                "accept": "application/json, */*",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()
        except urllib.error.URLError as exc:
            raise ConsoleError(f"Console接続失敗: {exc.reason}") from exc

    def get_json(self, path: str) -> dict:
        status, data = self._request("GET", path)
        if status >= 400:
            raise ConsoleError(f"GET {path} -> {status}: {data[:300]!r}")
        return json.loads(data)

    def post_json(self, path: str, payload: dict) -> dict:
        status, data = self._request(
            "POST", path, json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        if status >= 400:
            raise ConsoleError(f"POST {path} -> {status}: {data[:300]!r}")
        return json.loads(data)

    def put_file(self, path: str, file_path: Path, content_type: str) -> None:
        status, data = self._request("PUT", path, file_path.read_bytes(), content_type)
        if status >= 400:
            raise ConsoleError(f"PUT {path} -> {status}: {data[:300]!r}")

    def download(self, path: str, dest: Path) -> None:
        status, data = self._request("GET", path)
        if status >= 400:
            raise ConsoleError(f"GET {path} -> {status}")
        ensure_dir(dest.parent)
        dest.write_bytes(data)


def build_client(config: Config) -> ConsoleClient | None:
    """console.enabled かつ api_base・トークンが揃っているときのみクライアントを返す。"""
    c = config.console
    if not c.enabled or not c.api_base:
        return None
    token = os.environ.get(c.token_env, "")
    if not token:
        raise ConsoleError(
            f"環境変数 {c.token_env} にConsoleのAPIトークンを設定してください")
    return ConsoleClient(c.api_base, token)


_CONTENT_TYPES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".webp": "image/webp", ".mp4": "video/mp4",
}


def _file_md5(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _normalize_etag(raw: object) -> str:
    """R2 の etag を比較用に正規化する（引用符除去・小文字化）。

    単一PUTアップロードの etag は内容の MD5 16進。マルチパート等で `-N` 付きの
    場合はローカル MD5 と一致しないため、結果的に「再取得する」側に倒れる（安全）。
    """
    if not raw:
        return ""
    return str(raw).strip().strip('"').lower()


def list_console_video_ids(client: ConsoleClient) -> frozenset[str]:
    """Console D1 に現存する全 plan の video_id 集合（削除済みは含まれない）。

    削除検知に使う。`?ids=1` は LIMIT を掛けず全件返す軽量エンドポイントなので、
    ボードが 200 件を超えても取りこぼさない（正規 plan の誤スキップを防ぐ）。
    """
    data = client.get_json("/plans?ids=1")
    ids = data.get("ids")
    if not isinstance(ids, list):
        # API 未デプロイ等で `?ids=1` が無視され旧形式 {"plans": [...]} が返ると、
        # ids 欠落を空集合と解釈してしまい「全 plan 削除済み」と誤判定する（fail-closed）。
        # ここで ConsoleError を投げ、呼び出し側 _active_console_ids を fail-open させる。
        raise ConsoleError("/plans?ids=1 応答に ids 配列がありません（API未デプロイの可能性）")
    return frozenset(ids)


_KEEP = object()  # claim_updated_at を「変更しない」ことを表すセンチネル


def _mark_console_pull(status_dir: Path, video_id: str, claim_updated_at=_KEEP) -> None:
    """Console pull 由来 plan の印(console_managed)と、任意で claim トークンを永続化する。

    status 未作成なら PLANNED で作成する。ローカル inbox 専用 plan には付かないため、
    削除検知が誤ってローカル plan をスキップすることはない。claim_updated_at を渡すと
    楽観ロック用トークンとして保存し、渡さない(_KEEP)場合は既存トークンを保持する
    （新たな claim を伴わない PROCESSING 復旧などの経路用）。
    """
    st = load_status(status_dir, video_id)
    dirty = False
    if st is None:
        st = VideoStatus(video_id=video_id, status=Status.PLANNED)
        dirty = True
    if not st.console_managed:
        st.console_managed = True
        dirty = True
    if claim_updated_at is not _KEEP and st.claim_updated_at != claim_updated_at:
        st.claim_updated_at = claim_updated_at
        dirty = True
    # 変化が無ければ書き戻さない。毎 poll の PROCESSING 復旧で無条件に全体を save すると、
    # 別ワーカーが同じ status を RENDERED/DELIVERED へ進めた後に古いスナップショットで
    # 上書きしてしまうため（読取→書込レース・二重納品や状態巻き戻しの原因）。
    if dirty:
        save_status(status_dir, st)


def _reclaim_processing(status_dir: Path, client: ConsoleClient, video_id: str):
    """PROCESSING 復旧の所有権を確立する。戻り値: True=要再レンダ / False=そのまま / None=見送り。

    ローカルに claim トークンがあれば、このワーカーが claim 済み（通常の未ack復旧）なので
    そのトークンで所有権を主張できる。印だけ更新して False（再レンダ不要）を返す。

    トークンが無い（claim 直後クラッシュ / #57 以前の移行 plan）場合、一覧の updated_at は
    所有権の証拠にならない（別ワーカーが ↺QUEUED→再 claim 済みの可能性があり、その
    トークンを拾うと古いローカル結果が楽観ロックを通って新しい処理を握り潰す）。そこで
    /reclaim で atomic に新トークンを発行して所有権を取り直し、status を PLANNED に
    リセットして「現在の plan」から再レンダさせる（古いローカル結果を push させない）。
    True を返す。reclaim が失敗（既に PROCESSING でない）なら None を返し、呼び出し側は
    今回の poll では触らない（次 poll の QUEUED 分岐で正規に再 claim される）。

    既知の制限（単一マシン・単一 watch 運用前提）: reclaim は queue_state=PROCESSING の
    plan を無条件に reclaim できるため、「独立ワーカーが各自別データディレクトリで動く」
    構成では、別ワーカーが稼働中の PROCESSING を横取りしうる（Codex P1）。本 pipeline は
    1 台の Mac で単一 watch（LaunchAgent）運用＝共有データディレクトリのため、この経路は
    実際には起きない（トークンは共有 status に残り、他ワーカーは reclaim せず printのみ）。
    さらに render はローカル flock で相互排他される。任意の分散ワーカーで正しくするには
    lease + heartbeat（render 中に updated_at を更新し、失効した plan のみ reclaim 対象に
    する）が必要で、これは将来課題とする。
    """
    st = load_status(status_dir, video_id)
    if st is not None and st.claim_updated_at is not None:
        _mark_console_pull(status_dir, video_id)  # 既存トークン保持・印のみ（未ack復旧）
        return False
    rc = client.post_json(f"/plans/{video_id}/reclaim", {})
    if not rc.get("reclaimed"):
        return None  # 既に PROCESSING でない。次 poll に委ねる
    save_status(status_dir, VideoStatus(
        video_id=video_id, status=Status.PLANNED, console_managed=True,
        claim_updated_at=rc.get("updated_at")))
    return True


def ensure_claim_tokens(
    config: Config, client: ConsoleClient, logger: logging.Logger,
) -> None:
    """console_managed なのに claim トークンが無い status に Console の updated_at を同期する。

    移行(backfill)や #57 以前の plan では claim_updated_at が None のまま残りうる。
    この状態で status push すると expected_updated_at 未指定となり楽観ロックが効かず、
    レンダ中の ↺QUEUED を DELIVERED/DONE で握り潰す恐れがある。バッチ開始前に
    Console 上の updated_at をトークンとして保存し、以後の push で棄却できるようにする（#69）。
    """
    status_dir = config.path("data") / "status"
    if not status_dir.exists():
        return
    for path in status_dir.glob("*.json"):
        st = load_status(status_dir, path.stem)
        if st is None or not st.console_managed or st.claim_updated_at is not None:
            continue
        try:
            row = client.get_json(f"/plans/{path.stem}")
        except ConsoleError as exc:
            if "404" in str(exc):
                continue
            logger.warning(
                f"console: {path.stem} の claim トークン同期に失敗: {exc}")
            continue
        token = row.get("updated_at")
        if not token:
            continue
        st.claim_updated_at = token
        save_status(status_dir, st)


def pull_queue(config: Config, client: ConsoleClient, logger: logging.Logger) -> PullOutcome:
    """QUEUEDのplanをclaimし、plan.json＋素材をローカルinboxへ取り込む。"""
    pulled: list[str] = []
    reprocess: set[str] = set()
    status_dir = config.path("data") / "status"
    data = client.get_json("/plans?state=QUEUED")
    for item in data.get("plans", []):
        video_id = item["video_id"]
        claim = client.post_json(f"/plans/{video_id}/claim", {})
        if not claim.get("claimed"):
            continue  # 他のワーカーが取得済み
        claim_updated_at = claim.get("updated_at")  # 楽観ロックのトークン
        # 再処理意図の永続化は claim 直後に行う（fallible な plan書き込み・素材DLより前）。
        # claim で Console は PROCESSING になるため、この後で素材DL失敗やクラッシュが
        # 起きても、ローカル status が DELIVERED のままだと次 poll の PROCESSING 分岐が
        # （未ack完了と区別できず）再処理せず、再キューが恒久的に失われてしまう。
        local = load_status(status_dir, video_id)
        if local is not None and local.status in (
            Status.DELIVERED, Status.RENDERED, Status.FAILED,
        ):
            # Console の ↺QUEUED 再処理: ローカル status を PLANNED にリセットして意図を
            # 永続化する。以後 PROCESSING に見えても status 起点で再レンダされ、古い
            # final.mp4 の再利用・Console 状態の巻き戻しを防ぐ。in-memory の reprocess が
            # 揮発しても、この永続化により再処理が保証される。
            # FAILED も対象: failed_step=deliver/cost 時に final 再利用パスが有効なため、
            # plan 更新後の再キューでも古い final.mp4 が再納品されるのを防ぐ。
            reprocess.add(video_id)
            # console_managed と claim トークンを同一 write で永続化する。PLANNED だけ
            # 先に書くと _mark_console_pull 前のクラッシュで console_managed が落ち、
            # Console 削除検知が効かず削除済み plan を制作しうる（#67）。
            save_status(status_dir, VideoStatus(
                video_id=video_id,
                status=Status.PLANNED,
                console_managed=True,
                claim_updated_at=claim_updated_at,
            ))
        # Console 所有権(console_managed)と claim トークンを、claim 直後・fallible な
        # plan書き込み/素材DLより前に永続化する。DL失敗やクラッシュで印が付かないと、
        # その後ボードで force 削除された際に local-only 扱いとなり、残った素材で誤って
        # 制作・納品してしまう(P1)。トークンは最終 push の楽観ロックに使う。
        _mark_console_pull(status_dir, video_id, claim_updated_at)
        plan_path = config.path("inbox_plans") / f"{video_id}.json"
        ensure_dir(plan_path.parent)
        plan_path.write_text(
            json.dumps(item["plan"], ensure_ascii=False, indent=2), encoding="utf-8")
        # 素材は内容ハッシュ(etag)で差分判定して同期する。画像だけ差し替え・かつファイル
        # サイズが同一でも、ハッシュ不一致で確実に再取得される（旧画像残存の回帰を根絶）。
        _download_assets(config, client, video_id)
        pulled.append(video_id)
        logger.info(f"console: {video_id} をpullしました")

    # クラッシュ復旧: PROCESSINGのままローカルにplanが無いものを再取得
    data = client.get_json("/plans?state=PROCESSING")
    for item in data.get("plans", []):
        video_id = item["video_id"]
        plan_path = config.path("inbox_plans") / f"{video_id}.json"
        if plan_path.exists():
            # 所有権を確立（トークンありなら未ack復旧・なしなら atomic reclaim+再レンダ）。
            outcome = _reclaim_processing(status_dir, client, video_id)
            if outcome is None:
                continue  # 既に PROCESSING でない。次 poll の QUEUED 分岐に委ねる
            if outcome:
                reprocess.add(video_id)  # reclaim 済み＝現在の plan から再レンダ
            # 再キュー中に QUEUED 分岐が status リセット後・plan 書き込み前でクラッシュ
            # すると、古い plan が残ったまま status=PLANNED で再レンダされうる。復旧時に
            # Console の最新 plan へ更新して、古い plan の再納品を防ぐ（冪等：通常の
            # PROCESSING でも同一内容の上書きなので無害）。
            if item.get("plan"):
                plan_path.write_text(
                    json.dumps(item["plan"], ensure_ascii=False, indent=2),
                    encoding="utf-8")
            # 素材は毎poll内容ハッシュで差分同期する。素材アップロードが plan 更新後や
            # 再キューの素材DLクラッシュ後に完了しても、ハッシュ不一致となった時点で確実に
            # 再取得される（内容一致なら再DLせず無駄がない）。マーカーや plan_changed 判定は不要。
            _download_assets(config, client, video_id)
            # hp run の follow-up が日跨ぎ PROCESSING を追跡できるよう返す
            if video_id not in pulled:
                pulled.append(video_id)
            continue
        # ローカルに plan が無いクラッシュ復旧。所有権を確立してから plan・素材を取得する。
        outcome = _reclaim_processing(status_dir, client, video_id)
        if outcome is None:
            continue
        if outcome:
            reprocess.add(video_id)
        plan_path.write_text(
            json.dumps(item["plan"], ensure_ascii=False, indent=2), encoding="utf-8")
        _download_assets(config, client, video_id)
        pulled.append(video_id)
        logger.info(f"console: {video_id} を再取得しました（PROCESSING復旧）")
    return PullOutcome(video_ids=pulled, reprocess=frozenset(reprocess))


def _download_assets(
    config: Config, client: ConsoleClient, video_id: str,
) -> None:
    """Console の素材一覧をローカル inbox/images/{video_id}/ へ同期する。

    差分判定は R2 の etag（内容の MD5）とローカルファイルの MD5 の一致で行う。
    サイズではなく内容ハッシュで比較するため、Console 再キューで画像だけ差し替え
    （ファイルサイズが同一）でも確実に再取得され、旧画像で再レンダされる回帰を根絶する。
    etag が無い/比較不能（マルチパートの `-N` 付き等）の場合は安全側に倒して再取得する。
    """
    listing = client.get_json(f"/plans/{video_id}/assets")
    img_dir = config.path("inbox_images") / video_id
    for asset in listing.get("assets", []):
        name = asset["name"]
        dest = img_dir / name
        etag = _normalize_etag(asset.get("etag"))
        if etag and dest.exists() and _file_md5(dest) == etag:
            continue  # 内容一致 → 再取得不要
        client.download(f"/plans/{video_id}/assets/{name}", dest)


def push_video_result(config: Config, client: ConsoleClient, video_id: str,
                      logger: logging.Logger) -> None:
    """1本ぶんの状態・台帳・サムネイルをConsoleへ反映する（冪等）。"""
    status = load_status(config.path("data") / "status", video_id)
    if status is None:
        return
    if status.console_managed and status.claim_updated_at is None:
        # 楽観ロック不能＝無条件 push で ↺QUEUED を握り潰す恐れ。見送りし次 poll で
        # ensure_claim_tokens / pull reclaim 後に再送する（fail-closed・#69）。
        logger.warning(
            f"console: {video_id} は claim トークンが無いため状態反映を見送り"
            "（pull/reclaim でトークン取得後に再送されます）")
        return
    ledger = Ledger(config.path("data"), config.project.timezone)
    entries = ledger.entries_for_video(video_id)
    marginal = round(sum(
        e.get("jpy", 0) for e in entries if e.get("event") == "asset"))

    try:
        resp = client.post_json(f"/plans/{video_id}/status", {
            "pipeline_status": status.status.value,
            "formats_rendered": status.formats_rendered,
            "warnings": status.warnings,
            "marginal_cost_jpy": marginal,
            "duration_sec": status.duration_sec,
            "drive_path": status.drive_path,
            "failed_step": status.failed_step or "",
            "failed_reason": status.failed_reason or "",
            # 楽観ロック: claim 時のトークン。claim 以降に ↺QUEUED 等で Console 側
            # updated_at が変わっていれば、この push は適用されない（applied=false）。
            "expected_updated_at": status.claim_updated_at,
        })
    except ConsoleError as exc:
        if "404" in str(exc):
            # ページ経由でなくローカルinboxで作成された動画はD1キューに無い。
            # ボードには出ないが処理・納品は正常なので静かにスキップする。
            logger.info(f"console: {video_id} はキュー未登録のため状態反映をスキップ（ローカル作成）")
            return
        raise
    if resp.get("applied") is False:
        # 楽観ロック棄却: claim 以降に ↺QUEUED 等が入り、この結果は古い。台帳・サムネの
        # 上書きもせず静かに見送る。再キューは QUEUED のまま残り、次 poll で最新 plan を
        # claim し直して反映される（古い内容での納品・DONE 上書きを防ぐ）。
        logger.info(
            f"console: {video_id} の状態反映は競合で見送り（再キュー等でトークン失効）。"
            "次の再処理で最新 plan として反映されます。")
        return
    # 適用成功: Console の新 updated_at を新トークンとして保存する。この後の台帳/サムネ
    # 送信が失敗して push_batch が次 poll で再送しても、自分が適用した状態更新を古い
    # トークンで弾いてしまい台帳/サムネを永久に送れなくなる事故を防ぐ（冪等な再試行・P1）。
    new_token = resp.get("updated_at")
    if new_token is not None and status.claim_updated_at != new_token:
        status.claim_updated_at = new_token
        save_status(config.path("data") / "status", status)
    if entries:
        client.post_json("/ledger", {"entries": entries})  # サーバー側でハッシュ重複排除

    thumb = config.path("outbox") / video_id[:8] / video_id / "thumb.jpg"
    if thumb.exists():
        try:
            client.put_file(f"/plans/{video_id}/thumb", thumb, "image/jpeg")
        except ConsoleError as exc:
            logger.warning(f"console: サムネイル送信失敗（続行）: {exc}")
    logger.info(f"console: {video_id} の状態を反映しました（{status.status.value}）")


def push_batch(config: Config, client: ConsoleClient, video_ids: list[str],
               logger: logging.Logger) -> None:
    for vid in video_ids:
        try:
            push_video_result(config, client, vid, logger)
        except ConsoleError as exc:
            logger.warning(f"console: {vid} の反映に失敗（次回watchで再送）: {exc}")
