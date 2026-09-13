from __future__ import annotations

from hp.config import Config
from hp.tts.base import TTSAdapter, TTSResult, WordTiming
from hp.tts.voicevox import VoicevoxTTSAdapter

__all__ = ["TTSAdapter", "TTSResult", "WordTiming", "build_tts_adapter"]


def build_tts_adapter(config: Config) -> TTSAdapter:
    # 既定は VOICEVOX。edge は任意依存（`pip install -e ".[edge]"`）のため遅延 import。
    if config.tts.engine == "voicevox":
        return VoicevoxTTSAdapter(config.tts.voicevox_url, config.tts.voicevox_speaker)
    from hp.tts.edge import EdgeTTSAdapter  # optional: requires `edge-tts`
    return EdgeTTSAdapter(config.tts.edge_voice, config.tts.rate)
