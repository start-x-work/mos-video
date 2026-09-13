"""edge-tts アダプタ（無料）。WordBoundaryイベントから単語タイミングを取得する。"""

from __future__ import annotations

import asyncio
from pathlib import Path

from hp.tts.base import TTSAdapter, TTSResult, WordTiming
from hp.util import probe_audio_duration


class EdgeTTSAdapter(TTSAdapter):
    def __init__(self, voice: str, rate: str = "+0%"):
        self.voice = voice
        self.rate = rate

    def synthesize(self, text: str, out_path: Path) -> TTSResult:
        return asyncio.run(self._synthesize_async(text, out_path))

    async def _synthesize_async(self, text: str, out_path: Path) -> TTSResult:
        try:
            import edge_tts
        except ImportError as e:  # optional extra
            raise ImportError(
                "edge-tts が未インストールです。既定TTSは VOICEVOX です。"
                'edge を使う場合は `pip install -e ".[edge]"` を実行してください。'
            ) from e
        out_path.parent.mkdir(parents=True, exist_ok=True)
        communicate = edge_tts.Communicate(text, voice=self.voice, rate=self.rate)
        words: list[WordTiming] = []
        # 途中失敗で壊れたファイルを残さないよう、tmpに書いて成功時のみrename
        tmp_path = out_path.with_suffix(".tmp.mp3")
        wrote_audio = False
        try:
            with open(tmp_path, "wb") as f:
                async for chunk in communicate.stream():
                    if chunk["type"] == "audio":
                        f.write(chunk["data"])
                        wrote_audio = True
                    elif chunk["type"] == "WordBoundary":
                        start = chunk["offset"] / 1e7
                        dur = chunk["duration"] / 1e7
                        words.append(
                            WordTiming(text=chunk["text"], start_sec=start, end_sec=start + dur)
                        )
            if not wrote_audio:
                raise RuntimeError(f"edge-ttsから音声データを受信できませんでした: {text[:20]}…")
            tmp_path.replace(out_path)
        finally:
            tmp_path.unlink(missing_ok=True)
        duration = probe_audio_duration(out_path)
        return TTSResult(audio_path=out_path, duration_sec=duration, words=words)
