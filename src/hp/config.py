"""config.yaml / unit_prices.yaml ローダ。

NFR-05: 設定はすべて config.yaml に集約し、コード内ハードコードを禁止する。
"""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel

from hp import formats as formats_module
from hp.formats import DEFAULT_FORMATS


class PathsConfig(BaseModel):
    inbox_plans: str = "inbox/plans"
    inbox_images: str = "inbox/images"
    assets_bgm: str = "assets/bgm"
    assets_sfx: str = "assets/sfx"
    assets_fonts: str = "assets/fonts"
    library: str = "assets/library"
    work: str = "work"
    outbox: str = "outbox"
    data: str = "data"
    logs: str = "logs"


class ProjectConfig(BaseModel):
    timezone: str = "Asia/Tokyo"
    usd_jpy: float = 150


class VideoConfig(BaseModel):
    fps: int = 30
    crf: int = 20
    pad_before_sec: float = 0.25
    pad_after_sec: float = 0.35
    kenburns_zoom_max: float = 1.18
    source_image_min_px: int = 1080
    default_formats: list[str] = DEFAULT_FORMATS
    format_overrides: dict[str, dict] = {}


class SubtitleConfig(BaseModel):
    font_name: str = "Noto Sans CJK JP"
    font_size: int = 15  # 旧SRT+force_style時代の値（後方互換のため保持）
    # 字幕フォントの実ピクセル高 = min(出力幅, 出力高) × この比率（全フォーマット共通則）
    font_px_ratio: float = 0.055
    primary_colour: str = "&H00FFFFFF"
    back_colour: str = "&H66000000"
    border_style: int = 4
    max_chars_per_line: int = 13
    max_lines: int = 2
    margin_v: int = 64  # プリセットにsubtitle_margin_vがない場合のフォールバック（px）
    # 既定テロップ演出（plan/cutのsubtitle_styleが優先）
    default_font: str = "gothic"       # gothic | mincho | handwriting
    default_position: str = "bottom"   # bottom | center | top
    default_color: str = "#ffffff"
    default_box: bool = True           # 半透明の背景帯を出すか


class TtsConfig(BaseModel):
    engine: str = "voicevox"
    edge_voice: str = "ja-JP-KeitaNeural"
    rate: str = "+4%"
    voicevox_url: str = "http://127.0.0.1:50021"
    voicevox_speaker: int = 13


class AudioConfig(BaseModel):
    bgm_gain_db: float = -18
    bgm_fadeout_sec: float = 1.2
    narration_gain_db: float = 0
    sfx_gain_db: float = -6  # 効果音(ASMR)の音量。ナレーションより控えめ〜同等
    sfx_dir: str = "assets/sfx"


class BudgetConfig(BaseModel):
    monthly_budget_jpy: float = 5000
    block_when_exceeded: bool = True
    show_subscription_amortization: bool = False
    subscription_monthly_jpy: float = 0


class PaidAdapterConfig(BaseModel):
    enabled: bool = False
    model: str = ""
    # unit_prices.yaml 上の単価キー（BudgetGuard.charge に渡す）
    unit: str = ""


class PaidAdaptersConfig(BaseModel):
    gemini_image: PaidAdapterConfig = PaidAdapterConfig(
        model="gemini-3.1-flash-lite-image", unit="gemini_image.nano_banana_2_lite"
    )
    fal_i2v: PaidAdapterConfig = PaidAdapterConfig(
        model="hailuo-2.3-fast", unit="i2v.hailuo_23_fast_per_clip"
    )


class DeliverConfig(BaseModel):
    rclone_remote: str = "gdrive:SNS量産"
    ledger_csv: str = "data/ledger.csv"
    copy_caption: bool = True


class ConsoleConfig(BaseModel):
    """Video-OS Console（Cloudflare Pages）連携。enabled時、watch/runが
    ページ投入キューをpullし、結果をページへpushする。"""

    enabled: bool = False
    api_base: str = ""  # 自分の Cloudflare Pages の URL
    token_env: str = "HP_CONSOLE_TOKEN"  # APIトークンを渡す環境変数名


class HandoffInboxConfig(BaseModel):
    """素材投入経路（技術構成図L2）。local=ローカルinbox直投下 / drive=Drive監視フォルダをrcloneでpull。"""

    mode: str = "local"  # local | drive
    drive_remote: str = "gdrive:SNS量産/inbox"
    pull_interval_sec: int = 60  # watchモード時のpull間隔


class ReportConfig(BaseModel):
    open_after_run: bool = False


class Config(BaseModel):
    root: Path
    project: ProjectConfig = ProjectConfig()
    paths: PathsConfig = PathsConfig()
    video: VideoConfig = VideoConfig()
    tts: TtsConfig = TtsConfig()
    subtitle: SubtitleConfig = SubtitleConfig()
    audio: AudioConfig = AudioConfig()
    budget: BudgetConfig = BudgetConfig()
    paid_adapters: PaidAdaptersConfig = PaidAdaptersConfig()
    deliver: DeliverConfig = DeliverConfig()
    handoff_inbox: HandoffInboxConfig = HandoffInboxConfig()
    console: ConsoleConfig = ConsoleConfig()
    report: ReportConfig = ReportConfig()
    unit_prices: dict = {}

    def path(self, key: str) -> Path:
        return self.root / getattr(self.paths, key)


def _merge_dict(base: dict, override: dict) -> dict:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge_dict(merged[key], value)
        else:
            merged[key] = value
    return merged


def load_config(root: Path | str = ".", config_file: str = "config.yaml",
                 unit_prices_file: str = "unit_prices.yaml",
                 formats_file: str = "formats.yaml") -> Config:
    root = Path(root).resolve()
    config_path = root / config_file
    prices_path = root / unit_prices_file

    raw: dict = {}
    if config_path.exists():
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    # 運営の手元の設定は git の外（config.local.yaml）に置く。
    local_path = root / "config.local.yaml"
    if local_path.exists():
        local = yaml.safe_load(local_path.read_text(encoding="utf-8")) or {}
        if not isinstance(local, dict):
            raise ValueError("config.local.yaml はマッピングである必要があります")
        raw = _merge_dict(raw, local)

    prices: dict = {}
    if prices_path.exists():
        prices = yaml.safe_load(prices_path.read_text(encoding="utf-8")) or {}

    # formats.yaml が正本。存在すれば組み込みデフォルトを置き換える。
    formats_module.load_from_file(root / formats_file)

    console = ConsoleConfig(**raw.get("console", {}))
    if console.enabled and not console.api_base.strip():
        raise ValueError(
            "console.enabled が true ですが api_base が空です。"
            "自分の Cloudflare Pages の URL を config.yaml か config.local.yaml に入れてください。"
        )

    return Config(
        root=root,
        project=ProjectConfig(**raw.get("project", {})),
        paths=PathsConfig(**raw.get("paths", {})),
        video=VideoConfig(**raw.get("video", {})),
        tts=TtsConfig(**raw.get("tts", {})),
        subtitle=SubtitleConfig(**raw.get("subtitle", {})),
        audio=AudioConfig(**raw.get("audio", {})),
        budget=BudgetConfig(**raw.get("budget", {})),
        paid_adapters=PaidAdaptersConfig(**raw.get("paid_adapters", {})),
        deliver=DeliverConfig(**raw.get("deliver", {})),
        handoff_inbox=HandoffInboxConfig(**raw.get("handoff_inbox", {})),
        console=console,
        report=ReportConfig(**raw.get("report", {})),
        unit_prices=prices,
    )
