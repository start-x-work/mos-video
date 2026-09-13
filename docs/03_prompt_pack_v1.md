# 03｜プロンプトパック v1.0（3モデル対応：Claude / GPT / Gemini）

> **正本管理ルール：** 本パックの正本はContent OS（Claudeプロジェクト）に置く。改訂は正本のみで行い、バージョンを上げて再配布する。各モデル側で勝手に改変しない（型のフォーク禁止）。
> **使い方：** タッチ1で、P1→P2→P3 を任意のモデルUIに順に貼る。1回の貼付で当日全本数ぶんを一括出力させる。

---

## P0｜スタイルプリセット（P2・P3の先頭に常に含める共通ブロック）

```
【STYLE_PRESET v1】
- アカウント属性：自社ビジネス系アカウント（Instagram Reels / TikTok）
- トーン：落ち着いたダーク基調のエディトリアル。誇張・煽り・絵文字過多を避ける
- 画像の共通様式：9:16縦（1080×1920想定）、被写体は中央〜下1/3を避けて配置
 （下部は字幕帯が載るため）、文字は画像内に入れない（字幕はシステム側で焼く）
- 禁止：実在人物の顔、実在ブランドロゴ、実クライアント情報、扇情的表現
- ナレーション文体：です・ます調。1カット1文、最大45文字。説教調禁止
```

※プリセットはアカウントごとに差し替え可能。変更時はバージョンを上げる（STYLE_PRESET v2…）。

---

## P1｜企画バッチプロンプト（テーマ→本日の企画N本）

```
あなたはショート動画の企画編集者です。
【STYLE_PRESET v1】（上記を貼る）

# 依頼
以下のテーマ群から、本日投稿するショート動画の企画を {N} 本作ってください。
テーマ：{テーマ or 200テーマリストからの抜粋を貼る}

# 各企画の出力項目
1. 仮タイトル（20字以内）
2. 冒頭フック（最初の3秒で画面に出す一言・15字以内）
3. 視聴者が得るもの（1行）
4. 構成メモ（カット数の目安：量産=5〜6 / ヒーロー=8〜10）
5. hero判定（true/false：この企画をヒーロー枠＝フックI2V付きにすべきか）

# 条件
- 同日内でフォーマットが被らないよう型を分散する
- 保存されやすい「後で見返す価値」を各企画に1つ入れる
```

---

## P2｜台本・カット割りJSON生成プロンプト

```
あなたはショート動画の構成作家です。
【STYLE_PRESET v1】（上記を貼る）

# 依頼
以下の企画を、指定スキーマの JSON に変換してください。
企画：{P1の出力から採用した企画を貼る}
video_id：{YYYYMMDD_seq_slug の形式で指定}

# 厳守事項
- 出力は**JSONのみ**。前置き・解説・コードブロック記号以外の文字を出力しない
- スキーマ（04_schemas_and_config.md と同一）：
{
  "schema_version": "1.0",
  "video_id": "string",
  "title": "string(20字以内)",
  "hero": false,
  "hook_text": "string(15字以内)",
  "cuts": [
    {
      "cut_no": 1,
      "line": "ナレーション1文(45字以内)",
      "subtitle": "字幕表示用(lineと同じか短縮形)",
      "image_source": "GEMINI | GPT | LIB | HOOK_I2V",
      "image_prompt": "画像生成プロンプト(英語・後述の書式)",
      "lib_query": "LIBのときのみ:タグ検索語",
      "motion": "zoom_in | zoom_out | pan_lr | pan_rl | auto"
    }
  ],
  "bgm": "auto",
  "caption": {
    "ig": "Instagram用キャプション(3行以内)",
    "tiktok": "TikTok用キャプション(2行以内)"
  }
}

# 設計規則
- cut_no=1 は必ずフック。hero=true のときのみ image_source を HOOK_I2V にし、
  image_prompt には「I2V化前提の1枚画像」のプロンプトを書く
- 量産回は cuts を5〜6、hero回は8〜10
- オープニング・締め・区切りなど汎用カットは image_source: LIB を優先
 （lib_query 例：「dark 背景 オープニング」）
- 新規生成カットの image_source は GEMINI / GPT を内容で割り振る：
  ・写実・空間・参照一貫性 → GEMINI
  ・図解・概念図・タイポなし抽象 → GPT
```

---

## P3｜画像プロンプトシート生成プロンプト（生成作業用の指示書に変換）

```
以下の plan JSON から、画像生成の作業シートを作ってください。
{P2の出力JSONを貼る}

# 出力形式（このまま印字して使う）
=== {video_id} 画像生成シート ===
[GEMINI] cut02: (image_prompt全文, 末尾に " , 9:16 vertical, no text, no watermark")
[GPT]    cut04: (同上)
[LIB]    cut01: ライブラリ検索語「...」→ 該当なければ [GEMINI] 用プロンプトを併記
[HOOK]   cut01: Gemini Flow用（I2V元画像プロンプト + 動きの指示1行）
...
# 末尾に「保存名一覧」：cut01.png, cut02.png, ... をそのまま列挙
```

**画像プロンプト書式（P2内で生成させる英語プロンプトの型）：**
`{被写体/シーン}, {構図(縦位置・余白指示)}, {ライティング}, dark editorial tone, muted color palette, cinematic, 9:16 vertical composition, empty lower third, no text, no watermark, no logo`

---

## モデル別アダプタ注意（貼るときの差分だけ）

| モデル | 差分 |
|---|---|
| Claude | そのままでOK。JSON出力が安定 |
| GPT | P2冒頭に「有効なJSONのみを出力。マークダウン記法を使わない」を追記 |
| Gemini | P2冒頭に「出力はコードブロックに入れず、素のJSONのみ」を追記。長い出力が途切れたら「続きをJSONの途中から出力」と指示 |

## 保存手順（タッチ1の締め）

1. P2の出力を `inbox/plans/{video_id}.json` として保存（1本1ファイル）
2. P3のシートに従い、Gemini / ChatGPT で画像を生成 → ダウンロード
3. `inbox/images/{video_id}/` に `cut01.png…` の名前で投下
4. hero回のみ：Gemini Flow で I2V を1本生成 → `{video_id}_hook.mp4` として同フォルダへ

## few-shot（P2出力の完全サンプル・1本分）

```json
{
  "schema_version": "1.0",
  "video_id": "20260707_01_shikumi-ka",
  "title": "仕組み化が先、努力は後",
  "hero": false,
  "hook_text": "頑張るほど遅くなる",
  "cuts": [
    {"cut_no": 1, "line": "頑張っているのに、なぜか成果が出ない状態には共通点があります。", "subtitle": "頑張るほど遅くなる理由", "image_source": "LIB", "image_prompt": "", "lib_query": "dark オープニング 抽象", "motion": "zoom_in"},
    {"cut_no": 2, "line": "原因は努力の量ではなく、判断が仕組みになっていないことです。", "subtitle": "原因は判断の未整備", "image_source": "GPT", "image_prompt": "abstract diagram of scattered decision nodes slowly aligning into one clear path, minimal geometric shapes, dark editorial tone, muted teal accents, cinematic lighting, 9:16 vertical composition, empty lower third, no text, no watermark, no logo", "lib_query": "", "motion": "pan_lr"},
    {"cut_no": 3, "line": "毎回ゼロから考える作業を、一度だけ型に変換します。", "subtitle": "一度だけ型に変換する", "image_source": "GEMINI", "image_prompt": "a single elegant blueprint sheet on a dark desk, soft directional light from left, shallow depth of field, dark editorial tone, muted color palette, cinematic, 9:16 vertical composition, empty lower third, no text, no watermark, no logo", "lib_query": "", "motion": "zoom_out"},
    {"cut_no": 4, "line": "型があると、判断は速くなり、質は落ちなくなります。", "subtitle": "速さと質は両立する", "image_source": "GEMINI", "image_prompt": "clean minimal workspace at night, one lamp, organized notes grid on dark wall, calm atmosphere, dark editorial tone, cinematic, 9:16 vertical composition, empty lower third, no text, no watermark, no logo", "lib_query": "", "motion": "pan_rl"},
    {"cut_no": 5, "line": "今日ひとつだけ、繰り返している判断を書き出してみてください。", "subtitle": "まず1つ書き出す", "image_source": "LIB", "image_prompt": "", "lib_query": "dark 締め ノート", "motion": "zoom_in"}
  ],
  "bgm": "auto",
  "caption": {
    "ig": "頑張る前に、判断を仕組みにする。\n毎回考えることを一度だけ型にすると、速さと質は両立します。\n保存して、今日ひとつ書き出すところから。",
    "tiktok": "努力の前に仕組み化。\n繰り返す判断を1つ、型にしてみてください。"
  }
}
```
