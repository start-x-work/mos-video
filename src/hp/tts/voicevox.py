"""VOICEVOX ローカルエンジン アダプタ（FR-18・任意実装）。

事前に `voicevox_engine` をローカル起動しておく必要がある
(https://github.com/VOICEVOX/voicevox_engine)。accent_phrases のモーラ長を
積算した粗い単語タイミングを返す（edge-tts のWordBoundaryほど厳密ではない）。
"""

from __future__ import annotations
import json
import urllib.parse
import urllib.request
from pathlib import Path

from hp.tts.base import TTSAdapter, TTSResult, WordTiming
from hp.util import probe_audio_duration


class VoicevoxTTSAdapter(TTSAdapter):
    def __init__(self, base_url: str, speaker: int):
        self.base_url = base_url.rstrip("/")
        self.speaker = speaker

    def _post(self, path: str, params: dict | None = None, body: bytes | None = None) -> bytes:
        qs = f"?{urllib.parse.urlencode(params)}" if params else ""
        req = urllib.request.Request(f"{self.base_url}{path}{qs}", data=body or b"", method="POST")
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.read()

    def synthesize(self, text: str, out_path: Path) -> TTSResult:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        query_raw = self._post(
            "/audio_query", params={"text": text, "speaker": self.speaker}
        )
        query = json.loads(query_raw)
        audio = self._post(
            "/synthesis",
            params={"speaker": self.speaker},
            body=json.dumps(query).encode("utf-8"),
        )
        out_path.write_bytes(audio)

        words: list[WordTiming] = []
        cursor = query.get("prePhonemeLength", 0.0)
        for phrase in query.get("accent_phrases", []):
            phrase_text = "".join(m.get("text", "") for m in phrase.get("moras", []))
            phrase_len = sum(
                (m.get("consonant_length") or 0.0) + (m.get("vowel_length") or 0.0)
                for m in phrase.get("moras", [])
            )
            if phrase.get("pause_mora"):
                pm = phrase["pause_mora"]
                phrase_len += (pm.get("consonant_length") or 0.0) + (pm.get("vowel_length") or 0.0)
            words.append(
                WordTiming(text=phrase_text, start_sec=cursor, end_sec=cursor + phrase_len)
            )
            cursor += phrase_len

        duration = probe_audio_duration(out_path)
        return TTSResult(audio_path=out_path, duration_sec=duration, words=words)
