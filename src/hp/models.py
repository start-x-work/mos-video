"""plan.json のpydanticスキーマ（04_schemas_and_config.md 準拠）。"""

from __future__ import annotations

import re
from enum import Enum

from pydantic import BaseModel, Field, field_validator, model_validator

from hp.formats import DEFAULT_FORMATS, known_keys, resolve_formats

VIDEO_ID_RE = re.compile(r"^\d{8}_\d{2}_[a-z0-9-]{1,24}$")


class ImageSource(str, Enum):
    GEMINI = "GEMINI"          # AI生成（写実・空間）— Geminiで生成してアップ
    GPT = "GPT"                # AI生成（図解・抽象）— ChatGPTで生成してアップ
    LIB = "LIB"                # 素材ライブラリから自動引き当て
    HOOK_I2V = "HOOK_I2V"      # フック用の実写/I2V動画（cut01・hero時のみ）
    OWN = "OWN"                # 自分で用意した実写写真（撮影・スクショ等）をアップ


class Motion(str, Enum):
    ZOOM_IN = "zoom_in"
    ZOOM_OUT = "zoom_out"
    PAN_LR = "pan_lr"
    PAN_RL = "pan_rl"
    AUTO = "auto"


class SubtitleFont(str, Enum):
    GOTHIC = "gothic"          # ゴシック体（既定・視認性重視）
    MINCHO = "mincho"          # 明朝体（上品・エモい演出）
    HANDWRITING = "handwriting"  # 手書き風（柔らかい印象）


class SubtitlePosition(str, Enum):
    BOTTOM = "bottom"          # 下部（既定・UIセーフゾーン考慮）
    CENTER = "center"          # 画面中央（映像の余白を活かす演出）
    TOP = "top"                # 上部


MOTION_ROTATION = [Motion.ZOOM_IN, Motion.ZOOM_OUT, Motion.PAN_LR, Motion.PAN_RL]


class SubtitleStyle(BaseModel):
    """カット単位のテロップ演出指定（未指定の項目はconfig/plan既定にフォールバック）。"""

    font: SubtitleFont | None = None
    position: SubtitlePosition | None = None
    color: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")  # 例: #ffffff
    size_scale: float | None = Field(default=None, ge=0.5, le=2.0)  # 既定サイズ比
    box: bool | None = None  # 半透明の背景帯を出すか（余白演出時はfalse）


class Cut(BaseModel):
    cut_no: int = Field(ge=1, le=12)
    line: str = Field(min_length=1, max_length=45)
    subtitle: str | None = Field(default=None, max_length=26)
    image_source: ImageSource
    image_prompt: str | None = None
    # 画像内容の日本語説明（人間の把握用・v1.2追加。パイプラインは生成に使わない）
    image_prompt_ja: str | None = None
    lib_query: str | None = None
    motion: Motion = Motion.AUTO
    # 演出（v1.4）: テロップのカット別スタイル・効果音（ASMR等）
    subtitle_style: SubtitleStyle | None = None
    sfx: str | None = None  # 効果音タグ or assets/sfx/内のファイル名（無ければスキップ）

    @model_validator(mode="after")
    def _check_source_requirements(self) -> "Cut":
        if self.image_source in (ImageSource.GEMINI, ImageSource.GPT, ImageSource.HOOK_I2V):
            if not self.image_prompt:
                raise ValueError(
                    f"cut{self.cut_no:02d}: image_source={self.image_source.value} には "
                    "image_prompt が必須です"
                )
        if self.image_source == ImageSource.LIB and not self.lib_query:
            raise ValueError(f"cut{self.cut_no:02d}: image_source=LIB には lib_query が必須です")
        # OWN は image_prompt 不要（自分でアップするため）。あれば説明として保持
        return self

    def resolved_subtitle(self) -> str:
        """subtitle未指定時はlineをそのまま使う（長文はsubs側が複数キューに時分割）。"""
        return self.subtitle or self.line

    def resolved_motion(self, index: int) -> Motion:
        if self.motion != Motion.AUTO:
            return self.motion
        return MOTION_ROTATION[index % len(MOTION_ROTATION)]


class Caption(BaseModel):
    ig: str = Field(min_length=1, max_length=300)
    tiktok: str = Field(min_length=1, max_length=150)
    # YouTube向け説明文。未指定ならdeliver側でigキャプションから自動生成する。
    youtube: str | None = Field(default=None, max_length=1000)


class Plan(BaseModel):
    schema_version: str
    video_id: str
    title: str = Field(min_length=1, max_length=20)
    hero: bool = False
    hook_text: str = Field(min_length=1, max_length=15)
    cuts: list[Cut] = Field(min_length=3, max_length=12)
    bgm: str = "auto"
    caption: Caption
    # 出力するSNSフォーマット群。未指定なら config.video.default_formats を使う。
    # 値は formats.py のプリセットキー、または all/vertical/horizontal/square。
    formats: list[str] | None = None
    # 動画全体のテロップ既定スタイル（v1.4）。各カットの subtitle_style が優先。
    subtitle_style: SubtitleStyle | None = None

    @field_validator("schema_version")
    @classmethod
    def _check_schema_version(cls, v: str) -> str:
        if v != "1.0":
            raise ValueError(f"schema_version は '1.0' 固定です（受領値: '{v}'）")
        return v

    @field_validator("video_id")
    @classmethod
    def _check_video_id(cls, v: str) -> str:
        if not VIDEO_ID_RE.match(v):
            raise ValueError(
                f"video_id は 'YYYYMMDD_NN_slug' 形式である必要があります（受領値: '{v}'）"
            )
        return v

    @field_validator("formats")
    @classmethod
    def _check_formats(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        if not v:
            raise ValueError("formats を指定する場合は1つ以上必要です")
        try:
            resolve_formats(v)
        except ValueError as exc:
            raise ValueError(str(exc)) from exc
        return v

    @model_validator(mode="after")
    def _check_cuts(self) -> "Plan":
        cut_nos = [c.cut_no for c in self.cuts]
        expected = list(range(1, len(self.cuts) + 1))
        if cut_nos != expected:
            raise ValueError(
                f"cuts.cut_no は1始まりの連番である必要があります（受領: {cut_nos}）"
            )
        for c in self.cuts:
            if c.image_source == ImageSource.HOOK_I2V and not (self.hero and c.cut_no == 1):
                raise ValueError(
                    "image_source=HOOK_I2V は hero=true かつ cut_no=1 のカットにのみ許可されます "
                    f"（cut{c.cut_no:02d}）"
                )
        return self

    def effective_formats(self, default_formats: list[str] | None = None) -> list[str]:
        return self.formats or default_formats or DEFAULT_FORMATS


class CostBreakdownItem(BaseModel):
    unit: str
    qty: float
    jpy: int


class CostReport(BaseModel):
    video_id: str
    marginal_cost_jpy: int
    breakdown: list[CostBreakdownItem]
    formats_rendered: list[str] = Field(default_factory=list)
    amortized_jpy: int | None = None
    budget_remaining_jpy: int


class Status(str, Enum):
    PLANNED = "PLANNED"
    ASSETS_READY = "ASSETS_READY"
    RENDERED = "RENDERED"
    DELIVERED = "DELIVERED"
    FAILED = "FAILED"


class NeededImage(BaseModel):
    """LIB未ヒット等で翌日のタッチ1回収が必要な画像（05 §4-2）。"""

    cut_no: int
    lib_query: str | None = None
    image_prompt: str | None = None


class VideoStatus(BaseModel):
    video_id: str
    status: Status = Status.PLANNED
    # Console pull 由来の plan であることの印（ローカル inbox 専用 plan と区別）。
    # Console 上で削除された plan をローカル watch が作り続けないための削除検知に使う。
    console_managed: bool = False
    # claim 時に Console が返した updated_at（楽観ロックのトークン）。最終 status push で
    # expected_updated_at として送り、claim 以降に ↺QUEUED 等で更新されていたら push を
    # 弾かせ、古い render で再キューを握り潰さない。claim 由来でなければ None。
    claim_updated_at: str | None = None
    failed_step: str | None = None
    failed_reason: str | None = None
    formats_rendered: list[str] = Field(default_factory=list)
    title: str = ""
    hero: bool = False
    duration_sec: float = 0.0
    warnings: list[str] = Field(default_factory=list)
    needed_images: list[NeededImage] = Field(default_factory=list)
    drive_path: str = ""
