"""1本ぶんの処理フロー（02 §5）と日次バッチのオーケストレーション。

ingest → match → tts → subs → motion → assemble（全フォーマット）→ cost → deliver

- 冪等性（NFR-02）: DELIVERED はスキップ（--forceで再実行）。TTS等の中間物は
  work/ にキャッシュされ、再実行時は再利用される。コスト計上はrenderイベントの
  有無で重複を防ぐ。
- 失敗隔離（NFR-04）: 動画単位で try/except し、バッチは継続する。
"""

from __future__ import annotations

import fcntl
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hp.remote import ConsoleClient

from hp.assemble import Timeline, build_timeline, pick_bgm, render_format
from hp.config import Config
from hp.costs import BudgetGuard, BudgetRejection, Ledger, build_cost_report, record_video_assets
from hp.formats import FormatPreset, resolve_formats
from hp import deliver as deliver_module
from hp.ingest import discover_plan_paths, ingest_plan, load_status, save_status
from hp.match import MatchResult, cut_uses_hook, match_cuts
from hp.models import ImageSource, NeededImage, Plan, Status, VideoStatus
from hp.paid.gemini_image import GeminiImageProvider
from hp.tts import TTSAdapter, build_tts_adapter
from hp.tts.base import TTSResult
from hp.util import get_logger, log_step, now_local, run_cmd, write_json


@dataclass
class VideoResult:
    video_id: str
    status: Status
    formats_rendered: list[str] = field(default_factory=list)
    error: str | None = None
    warnings: list[str] = field(default_factory=list)


@dataclass
class BatchResult:
    date: str
    results: list[VideoResult] = field(default_factory=list)

    @property
    def ok_count(self) -> int:
        return sum(1 for r in self.results if r.status == Status.DELIVERED)

    @property
    def failed(self) -> list[VideoResult]:
        return [r for r in self.results if r.status == Status.FAILED]


def _tts_all_cuts(
    plan: Plan,
    matched: MatchResult,
    adapter: TTSAdapter,
    work_dir: Path,
    voice_signature: str,
) -> dict[int, TTSResult]:
    """カット別TTS。生成済みmp3があれば再利用（冪等）。

    キャッシュキーはテキスト＋声設定のハッシュを含む。planのline修正や
    エンジン/声の変更時は自動で再合成され、旧音声の使い回しを防ぐ。
    """
    import hashlib

    results: dict[int, TTSResult] = {}
    tts_dir = work_dir / "tts"
    for mc in matched.cuts:
        use_hook = cut_uses_hook(matched, mc.cut)
        if mc.image_path is None and not use_hook:
            continue  # スキップ対象カットは音声も作らない
        sig = hashlib.sha1(
            f"{voice_signature}|{mc.cut.line}".encode("utf-8")
        ).hexdigest()[:10]
        out = tts_dir / f"cut{mc.cut.cut_no:02d}_{sig}.mp3"
        cached: TTSResult | None = None
        if out.exists() and out.stat().st_size > 0:
            from hp.util import SubprocessError, probe_audio_duration

            try:
                cached = TTSResult(
                    audio_path=out, duration_sec=probe_audio_duration(out), words=[]
                )
            except (SubprocessError, ValueError):
                out.unlink()  # 壊れたキャッシュは捨てて再合成
        results[mc.cut.cut_no] = cached or adapter.synthesize(mc.cut.line, out)
    return results


def _try_paid_image_fallback(
    plan: Plan,
    matched: MatchResult,
    config: Config,
    ledger: Ledger,
    month: str,
    work_dir: Path,
    logger=None,
) -> None:
    """有料画像アダプタのフォールバック割り込み（05 §3）。

    順位: LIB →（enabled かつ 予算内 かつ plan側でGEMINI/GPT明示のときのみ）有料生成
    → Ken Burns代替（前カット流用）→ スキップ。
    既定は enabled:false のため何もしない。承認は BudgetGuard 経由のみ。
    """
    adapter_cfg = config.paid_adapters.gemini_image
    if not adapter_cfg.enabled:
        return

    guard = BudgetGuard(config, ledger)
    provider = GeminiImageProvider(adapter_cfg.model)
    for mc in matched.cuts:
        # 専用画像が無いカット（欠落 or 前カット流用予定）だけが対象
        if mc.source not in ("missing", "reuse_prev"):
            continue
        if mc.cut.image_source not in (ImageSource.GEMINI, ImageSource.GPT):
            continue
        out = work_dir / "paid" / f"cut{mc.cut.cut_no:02d}.png"
        if out.exists():
            # 再実行時は生成済みを再利用（二重課金防止）
            mc.image_path = out
            mc.source = "paid"
            mc.note = "有料生成済みキャッシュを再利用"
            continue
        try:
            approval = guard.charge(
                adapter_cfg.unit, 1, plan.video_id, "gemini_image", month
            )
            provider.generate_image(mc.cut.image_prompt or "", out, approval)
            guard.commit(approval, plan.video_id, "gemini_image",
                         note=f"cut{mc.cut.cut_no:02d}")
            mc.image_path = out
            mc.source = "paid"
            mc.note = f"有料アダプタで生成（¥{approval.estimated_jpy:.0f}）"
        except BudgetRejection as exc:
            if logger:
                # FR-11: 拒否理由をログにも残す（台帳のpaid_blockedとは別に）
                log_step(
                    logger, plan.video_id, "budget_guard", "rejected",
                    detail=f"cut{mc.cut.cut_no:02d} {exc.reason}: {exc.detail}",
                )
            matched.warnings.append(
                f"cut{mc.cut.cut_no:02d}: 有料生成は予算ガードにより拒否（{exc.reason}）。"
                "¥0フォールバックを継続"
            )
        except NotImplementedError:
            matched.warnings.append(
                f"cut{mc.cut.cut_no:02d}: この機能は実験的で、既定では使いません。0円の代わりの方法で続けます"
            )
            return  # スタブなら以降のカットも同じ


def _console_token_stale_on_server(
    config: Config,
    video_id: str,
    initial_token: str | None,
    console_managed: bool,
) -> bool:
    """Console 側で ↺QUEUED 等が入り updated_at が変わった／plan が削除されたら True。

    pull_queue は poll 先頭でのみ走るため、deliver 中の Console 操作はローカル status に
    反映されない。納品直前に API でトークンを照合し、古い render の Drive 転送を防ぐ（#70）。
    Console 未接続・不達時は fail-open（False）で通常納品に委ねる。
    """
    if not console_managed and initial_token is None:
        return False
    from hp.remote import ConsoleError, build_client

    try:
        client = build_client(config)
    except ConsoleError:
        return False
    if client is None:
        return False
    try:
        remote = client.get_json(f"/plans/{video_id}")
    except ConsoleError as exc:
        if "404" in str(exc):
            return True  # Console から削除済み＝納品しない
        return False
    if initial_token is None:
        return remote.get("queue_state") == "QUEUED"
    return remote.get("updated_at") != initial_token


def _claim_superseded(
    status_dir: Path,
    video_id: str,
    initial_token: str | None,
    console_managed: bool,
    *,
    config: Config | None = None,
    check_remote: bool = False,
) -> bool:
    """並行 pull_queue の再キュー(claim)で claim トークンが更新されていたら True。

    flock は process_video のみを排他し pull_queue は通るため、レンダ中に ↺QUEUED が
    入るとローカル status/plan が更新されうる。ingest 時点のトークンと食い違えば、
    古い plan の納品や DELIVERED 上書きを止める（#57 楽観ロックのローカル側補完）。

    check_remote=True のときは Console API も照合する（poll 先頭以外での ↺QUEUED 対策・#70）。
    """
    if not console_managed and initial_token is None:
        return False
    current = load_status(status_dir, video_id)
    if current is None:
        if initial_token is not None:
            return True
    elif current.claim_updated_at != initial_token:
        return True
    if check_remote and config is not None:
        return _console_token_stale_on_server(
            config, video_id, initial_token, console_managed,
        )
    return False


def _should_reuse_existing_render(
    resume_failed_step: str | None,
    prior_status: Status | None = None,
) -> bool:
    """冪等再開時に既存 final.mp4 を再利用してよいか。

    FAILED 後の Console 再キューでは render 失敗時に残った final.mp4 を
    そのまま使うと破損動画を再納品してしまう。deliver/cost 失敗のみ再利用可。
    resume_failed_step / prior_status は process_video 開始時点の値（ループ前に保存）。
    ASSETS_READY で中断された partial final は再利用しない（RENDERED 完了後のみ可）。
    """
    if resume_failed_step is not None:
        return resume_failed_step in ("deliver", "cost")
    return prior_status == Status.RENDERED


def _collect_needed_images(matched: MatchResult) -> list[NeededImage]:
    needed = []
    for mc in matched.cuts:
        if mc.source in ("missing", "reuse_prev"):
            needed.append(
                NeededImage(
                    cut_no=mc.cut.cut_no,
                    lib_query=mc.cut.lib_query or None,
                    image_prompt=mc.cut.image_prompt or None,
                )
            )
    return needed


def process_video(
    plan_path: Path,
    config: Config,
    force: bool = False,
    formats_override: list[str] | None = None,
    tts_adapter: TTSAdapter | None = None,
    skip_deliver: bool = False,
) -> VideoResult:
    logger = get_logger(config.path("logs"))
    month = now_local(config.project.timezone).strftime("%Y-%m")
    ledger = Ledger(config.path("data"), config.project.timezone)

    # ── ingest ──────────────────────────────────────────────
    t0 = time.time()
    plan, status = ingest_plan(plan_path, config.path("data") / "status")
    # 1 plan=1 ファイルの不変条件（ファイル名 stem == plan.video_id）を明示的に検証する。
    # status/work/outbox/ledger/Drive と run_batch のロックはすべて video_id を鍵にするため、
    # 名前だけ違う同一 video_id のコピーが別ロックで同時処理されると二重納品しうる。
    if plan.video_id != plan_path.stem:
        raise ValueError(
            f"plan.video_id={plan.video_id} がファイル名 {plan_path.stem} と一致しません"
            "（1 plan=1 ファイルの不変条件違反）")
    log_step(logger, plan.video_id, "ingest", "ok", time.time() - t0)

    status_dir = config.path("data") / "status"
    initial_claim_token = status.claim_updated_at
    console_managed_at_start = status.console_managed

    def _abort_if_superseded(*, check_remote: bool = False) -> VideoResult | None:
        if not _claim_superseded(
            status_dir, plan.video_id, initial_claim_token, console_managed_at_start,
            config=config, check_remote=check_remote,
        ):
            return None
        log_step(logger, plan.video_id, "abort", "claim_superseded_by_requeue")
        current = load_status(status_dir, plan.video_id)
        return VideoResult(
            video_id=plan.video_id,
            status=current.status if current else Status.PLANNED,
            formats_rendered=current.formats_rendered if current else [],
            warnings=(current.warnings if current else []) + [
                "並行再キューにより処理を見送り（次 poll で最新 plan を反映）"],
        )

    # 出力・納品・レポートはplan日付（video_id先頭8桁）でキーする
    # （深夜バッチでも同一planが同一フォルダに揃う）
    date_str = plan.video_id[:8]

    if status.status == Status.DELIVERED and not force:
        log_step(logger, plan.video_id, "skip", "already_delivered")
        return VideoResult(
            video_id=plan.video_id,
            status=status.status,
            formats_rendered=status.formats_rendered,
        )

    # 再試行時の冪等判定用（ループ内で status は ASSETS_READY 等へ更新される）
    prior_status = status.status
    resume_failed_step = status.failed_step if status.status == Status.FAILED else None

    status.title = plan.title
    status.hero = plan.hero
    work_dir = config.path("work") / plan.video_id
    out_dir = config.path("outbox") / date_str / plan.video_id

    format_names = formats_override or plan.effective_formats(config.video.default_formats)
    formats: list[FormatPreset] = resolve_formats(
        format_names, config.video.format_overrides
    )

    current_step = "match"  # 失敗時に failed_step へ記録する現在工程
    try:
        # ── match ────────────────────────────────────────────
        t0 = time.time()
        matched = match_cuts(
            plan,
            config.path("inbox_images") / plan.video_id,
            config.path("library"),
            now_local(config.project.timezone).strftime("%Y-%m-%d"),
            min_px=config.video.source_image_min_px,
        )
        # 有料フォールバック（enabled時のみ・第2順位で割り込み）
        _try_paid_image_fallback(plan, matched, config, ledger, month, work_dir, logger)
        status.warnings = matched.warnings
        status.needed_images = _collect_needed_images(matched)
        renderable = [
            mc for mc in matched.cuts
            if mc.image_path is not None or cut_uses_hook(matched, mc.cut)
        ]
        if not renderable:
            raise RuntimeError("全カットの素材が不足しています（画像もライブラリ代替も不可）")
        status.status = Status.ASSETS_READY
        if (aborted := _abort_if_superseded()) is not None:
            return aborted
        save_status(status_dir, status)
        log_step(
            logger, plan.video_id, "match", "ok", time.time() - t0,
            f"handoff={matched.new_image_count} lib={matched.lib_image_count} "
            f"missing={matched.missing_cut_nos}",
        )

        # ── tts ──────────────────────────────────────────────
        current_step = "tts"
        t0 = time.time()
        adapter = tts_adapter or build_tts_adapter(config)
        voice_sig = (
            f"{config.tts.engine}|{config.tts.edge_voice}|{config.tts.rate}"
            f"|{config.tts.voicevox_speaker}"
        )
        tts_results = _tts_all_cuts(plan, matched, adapter, work_dir, voice_sig)
        log_step(logger, plan.video_id, "tts", "ok", time.time() - t0)

        # ── timeline（実尺ベース・全フォーマット共通）──────────
        timeline: Timeline = build_timeline(plan, matched, tts_results, config)
        status.duration_sec = round(timeline.total_sec, 2)

        # ── motion + assemble（フォーマットごと）──────────────
        current_step = "render"
        bgm_path, bgm_warning = pick_bgm(plan, config.path("assets_bgm"))
        if bgm_warning:
            matched.warnings.append(bgm_warning)
            status.warnings = matched.warnings
        narration_path = None
        rendered: list[str] = []
        freshly_rendered: set[str] = set()  # 今回実際に再レンダしたformat（skip_exists除く）
        for fmt in formats:
            t0 = time.time()
            final_path = out_dir / fmt.key / "final.mp4"
            if final_path.exists() and not force and _should_reuse_existing_render(
                resume_failed_step, prior_status
            ):
                rendered.append(fmt.key)
                log_step(logger, plan.video_id, f"render:{fmt.key}", "skip_exists")
                continue
            render_format(
                plan, matched, timeline, fmt, config, work_dir, final_path,
                narration_path=narration_path, bgm_path=bgm_path,
            )
            narration_path = work_dir / "audio" / "narration.wav"
            rendered.append(fmt.key)
            freshly_rendered.add(fmt.key)
            log_step(
                logger, plan.video_id, f"render:{fmt.key}", "ok", time.time() - t0,
                f"{fmt.width}x{fmt.height} {timeline.total_sec:.1f}s",
            )
        status.formats_rendered = rendered
        status.warnings = matched.warnings  # render中に追加された効果音警告等を反映
        status.status = Status.RENDERED
        if (aborted := _abort_if_superseded()) is not None:
            return aborted
        save_status(status_dir, status)

        # レポート用サムネイル（05 §4-2）: 先頭フォーマットの0.5秒地点。
        # 再キュー等で先頭formatを今回再レンダした場合は force=False でも更新する。
        # 設計方針（サムネはレポート用の付随物＝いかなる失敗も動画を FAILED にしない）:
        #  - 一時ファイルは thumb.jpg と同じ out_dir に置く → 同一FSなので replace が
        #    原子的（別FSでの EXDEV が起きない）。out_dir は配信対象だが、配信前の
        #    無条件クリーンアップで毎回孤児tempを消すため Drive へは届かない。
        #  - 孤児掃除・ffmpeg・replace の"全て"を1つの try で包む。掃除や確定を含め
        #    どの段の失敗（ACL/ロック/EXDEV/ffmpeg）も外側ハンドラへ抜けさせない。
        #  - 生成失敗時は既存 thumb を維持（消しても Console 側の旧サムネは残るため
        #    ローカル削除は無意味＝誤って良サムネを失う事故だけを招く）。
        thumb = out_dir / "thumb.jpg"
        tmp_thumb = out_dir / "thumb.tmp.jpg"
        try:
            tmp_thumb.unlink(missing_ok=True)  # 前回クラッシュ由来の孤児tempを配信前に除去
            first_key = rendered[0] if rendered else None
            first_final = out_dir / first_key / "final.mp4" if first_key else None
            thumb_stale = first_key in freshly_rendered
            if first_final and first_final.exists() and (
                not thumb.exists() or force or thumb_stale
            ):
                run_cmd(
                    ["ffmpeg", "-y", "-ss", "0.5", "-i", str(first_final),
                     "-frames:v", "1", "-vf", "scale=270:-2", str(tmp_thumb)]
                )
                tmp_thumb.replace(thumb)  # 同一dir＝原子的確定（部分状態なし）
        except Exception:
            try:
                tmp_thumb.unlink(missing_ok=True)  # 半端な一時ファイルの掃除（失敗も無視）
            except Exception:
                pass
            logger.warning(f"{plan.video_id}: サムネイル生成に失敗（続行・既存サムネ維持）")

        # ── cost（renderイベントの有無で二重計上を防止）────────
        current_step = "cost"
        if not ledger.has_event(plan.video_id, "render"):
            record_video_assets(
                ledger, plan.video_id,
                new_images=matched.new_image_count,
                hook_used=matched.hook_video_path is not None,
            )
            ledger.append(
                video_id=plan.video_id, event="render", qty=1,
                note=f"formats={','.join(rendered)}",
            )
        cost_report = build_cost_report(config, ledger, plan.video_id, month, rendered)
        write_json(out_dir / "cost.json", cost_report.model_dump(mode="json"))

        # ── deliver ──────────────────────────────────────────
        current_step = "deliver"
        t0 = time.time()
        deliver_module.write_captions(plan, formats, out_dir)
        if skip_deliver:
            # --no-deliver はRENDEREDで止める（後続の通常runがdeliverから再開できる）
            if (aborted := _abort_if_superseded(check_remote=True)) is not None:
                return aborted
            save_status(status_dir, status)
            log_step(logger, plan.video_id, "deliver", "skipped_by_flag")
            return VideoResult(
                video_id=plan.video_id,
                status=Status.RENDERED,
                formats_rendered=rendered,
                warnings=matched.warnings,
            )

        if (aborted := _abort_if_superseded(check_remote=True)) is not None:
            return aborted

        drive_path = deliver_module.deliver_video(
            config, plan, out_dir, date_str, logger
        )
        status.drive_path = drive_path
        status.status = Status.DELIVERED  # CSVのstatus列に最終状態を書くため先に遷移
        status.failed_step = None
        status.failed_reason = None
        if not ledger.has_event(plan.video_id, "deliver"):
            ledger.append(video_id=plan.video_id, event="deliver", note=drive_path)
        deliver_module.append_ledger_csv(
            config, plan, matched, cost_report, status, date_str
        )
        deliver_module.sync_ledger_csv(config, logger)  # 台帳のDrive同期（05 §4-3）
        deliver_module.post_schedule_hook(plan, out_dir)  # 将来拡張用no-op
        if (aborted := _abort_if_superseded(check_remote=True)) is not None:
            return aborted
        save_status(status_dir, status)
        log_step(logger, plan.video_id, "deliver", "ok", time.time() - t0)

        return VideoResult(
            video_id=plan.video_id,
            status=Status.DELIVERED,
            formats_rendered=rendered,
            warnings=matched.warnings,
        )

    except Exception as exc:  # 動画単位の隔離（NFR-04）
        if (aborted := _abort_if_superseded()) is not None:
            return aborted
        status.status = Status.FAILED
        status.failed_step = current_step
        status.failed_reason = str(exc)[:2000]
        save_status(config.path("data") / "status", status)
        # ffmpeg失敗時はコマンド全文＋stderr末尾50行が例外文字列に含まれる（02 §8）
        log_step(logger, plan.video_id, current_step, "failed", detail=str(exc)[:6000])
        return VideoResult(
            video_id=plan.video_id, status=Status.FAILED, error=str(exc),
            warnings=status.warnings,
        )


def _acquire_video_lock(config: Config, video_id: str):
    """同一 video_id を複数の hp watch/run が同時レンダ/納品しないための排他ロック（単一マシン前提）。

    flock（advisory）を非ブロッキングで取得する。別ワーカーが保持していれば（BlockingIOError＝
    EAGAIN/EWOULDBLOCK）None を返し、呼び出し側はその動画をスキップする。ENOLCK/ENOTSUP 等の
    「競合ではない」失敗は握り潰さず送出し、run_batch の失敗ハンドラで可視化する（ロック不能な
    FS で全動画を永久スキップしないため）。プロセスがクラッシュしても FD が閉じて自動解放される。

    このロックは Console 側の claim トークン（楽観ロック）と併用する。ロックで同時実行を防ぎ、
    トークンで「↺QUEUED 中の古い render の push」を弾くことで、二重納品と再キュー消失の双方を防ぐ。
    """
    lock_dir = config.path("data") / "locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    handle = open(lock_dir / f"{video_id}.lock", "w")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None  # 別ワーカーが処理中
    except OSError:
        handle.close()
        raise  # 競合以外（ロック非対応FS等）は隠さず送出
    return handle


def _release_video_lock(handle) -> None:
    if handle is None:
        return
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()


def _sync_backfill_claim_token(
    client: "ConsoleClient", video_id: str, status: VideoStatus,
) -> None:
    """移行(backfill)で console_managed を付与する際、Console の updated_at をトークンにする（#69）。"""
    if status.claim_updated_at is not None:
        return
    try:
        row = client.get_json(f"/plans/{video_id}")
    except Exception:
        return
    token = row.get("updated_at")
    if token:
        status.claim_updated_at = token


# active_console_ids は frozenset そのものか、各 plan 前に再取得する Callable を受け取る。
# Callable にすると同一 poll 内の長時間レンダ中に削除された plan を誤制作しない（#70）。
ActiveConsoleIds = "frozenset[str] | None"
ActiveConsoleIdsProvider = "Callable[[], frozenset[str] | None] | frozenset[str] | None"


def _resolve_active_console_ids(provider):
    if provider is None or not callable(provider):
        return provider
    return provider()


def run_batch(
    config: Config,
    date: str | None = None,
    video_id: str | None = None,
    force: bool = False,
    formats_override: list[str] | None = None,
    tts_adapter: TTSAdapter | None = None,
    skip_deliver: bool = False,
    only_complete: bool = False,
    all_dates: bool = False,
    skip_video_ids: frozenset[str] | None = None,
    active_console_ids: "Callable[[], frozenset[str] | None] | frozenset[str] | None" = None,
    console: "ConsoleClient | None" = None,
) -> BatchResult:
    """only_complete=True はwatch用ゲート（02 §7）：plan＋素材が揃った動画のみ処理し、
    揃っていないものは状態を変えずに次のポーリングへ持ち越す。

    all_dates=True はinbox内の全日付を対象にする（watch既定）。
    Console経由で前日video_idのplanが素材完了しても、日付フィルタで取りこぼさないため。
    """
    filter_date = (
        None
        if all_dates
        else (date or now_local(config.project.timezone).strftime("%Y%m%d"))
    )
    plan_paths = discover_plan_paths(
        config.path("inbox_plans"), date=filter_date, video_id=video_id
    )
    batch = BatchResult(date=filter_date or now_local(config.project.timezone).strftime("%Y%m%d"))
    logger = get_logger(config.path("logs"))
    for plan_path in plan_paths:
        try:
            if skip_video_ids and plan_path.stem in skip_video_ids:
                continue
            # Console 削除検知: active_console_ids は Console D1 上の全 video_id。
            # console_managed（Console pull 由来）なのに現在 Console に無い plan は、
            # ボードで削除されたものとみなして制作・納品しない。ローカル inbox 専用
            # plan（console_managed=False）は対象外。active_console_ids is None は
            # Console 未接続/取得失敗の合図なので fail-open（何もスキップしない）。
            # Callable を渡すと各 plan 処理前に再取得し、同一 poll 内の長時間レンダ中に
            # 削除された plan を誤制作しない（#70）。
            resolved_active_ids = _resolve_active_console_ids(active_console_ids)
            if resolved_active_ids is not None:
                st = load_status(config.path("data") / "status", plan_path.stem)
                if (
                    st is not None
                    and st.console_managed
                    and plan_path.stem not in resolved_active_ids
                ):
                    log_step(logger, plan_path.stem, "skip", "console_deleted")
                    continue
                if (
                    st is not None
                    and not st.console_managed
                    and plan_path.stem in resolved_active_ids
                ):
                    # 移行(backfill): #50 デプロイ前に pull され console_managed 未設定の
                    # plan でも、現に Console 板上にあるなら Console 由来として印を付ける。
                    # 以後この plan が Console で削除されれば削除検知の対象になる。
                    st.console_managed = True
                    # token 無しで console_managed を付与すると無条件 push になるため、
                    # Console の updated_at を同一 write でトークンとして保存する（#69）。
                    if console is not None:
                        _sync_backfill_claim_token(console, plan_path.stem, st)
                    save_status(config.path("data") / "status", st)
            if only_complete and not _assets_ready(plan_path, config):
                log_step(logger, plan_path.stem, "watch_gate", "waiting_assets")
                continue
            # 同一 video_id を別ワーカーが処理中ならスキップ（二重レンダ/二重納品の防止）。
            # ロックキーは plan_path.stem。process_video が plan.video_id == stem を検証する
            # ため、有効な plan では stem がそのまま video_id となり、status/work/outbox/
            # ledger/Drive の宛先と一致したロックになる。
            lock = _acquire_video_lock(config, plan_path.stem)
            if lock is None:
                log_step(logger, plan_path.stem, "skip", "locked_by_other_worker")
                continue
            try:
                result = process_video(
                    plan_path, config, force=force, formats_override=formats_override,
                    tts_adapter=tts_adapter, skip_deliver=skip_deliver,
                )
            finally:
                _release_video_lock(lock)
        except Exception as exc:  # plan検証NG等、process_video到達前の失敗も隔離
            result = VideoResult(
                video_id=plan_path.stem, status=Status.FAILED, error=str(exc)
            )
            # 検証NGもレポートの失敗一覧に載せる（FR-15）。既存 status は上書きせず
            # console_managed / claim トークンを保持する。新規 VideoStatus で save すると
            # 削除検知が無効化され、楽観ロックなしの FAILED push が Console 再キューを
            # 握り潰す恐れがある（#68）。
            status_dir = config.path("data") / "status"
            existing = load_status(status_dir, plan_path.stem)
            if existing is not None:
                existing.status = Status.FAILED
                existing.failed_step = "ingest"
                existing.failed_reason = str(exc)[:2000]
                save_status(status_dir, existing)
            else:
                save_status(
                    status_dir,
                    VideoStatus(
                        video_id=plan_path.stem, status=Status.FAILED,
                        failed_step="ingest", failed_reason=str(exc)[:2000],
                    ),
                )
            log_step(logger, plan_path.stem, "ingest", "failed", detail=str(exc)[:2000])
        batch.results.append(result)
    return batch


def _assets_ready(plan_path: Path, config: Config) -> bool:
    """watchゲート用ドライラン：全カットに専用素材が揃っているか（副作用なし）。

    アップロード途中の取り違えを防ぐため、前カット流用（reuse_prev）は
    「未充足」として扱い、次のポーリングまで待つ。手動の `hp run` は
    従来どおりFR-03のフォールバック（流用/スキップ）で即時処理できる。
    """
    from hp.ingest import load_plan

    plan = load_plan(plan_path)  # 検証NGはFAILEDとして扱うため例外は上へ
    matched = match_cuts(
        plan,
        config.path("inbox_images") / plan.video_id,
        config.path("library"),
        now_local(config.project.timezone).strftime("%Y-%m-%d"),
        mark_used=False,
    )
    for mc in matched.cuts:
        if mc.source not in ("handoff", "library") and not cut_uses_hook(matched, mc.cut):
            return False
    return True
