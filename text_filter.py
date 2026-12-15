"""メッセージの前処理フィルター"""

import functools
import re

from config import get_config


# URL パターン
_URL_RE = re.compile(r"https?://\S+")

# URL サービス分類テーブル（マッチ順に評価）
_BUILTIN_URL_LABELS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"https?://(?:www\.)?github\.com/",         re.IGNORECASE), "GitHubリンク"),
    (re.compile(r"https?://(?:www\.)?youtu(?:\.be|be\.com)/", re.IGNORECASE), "YouTubeリンク"),
    (re.compile(r"https?://(?:www\.)?(?:twitter|x)\.com/", re.IGNORECASE), "Twitterリンク"),
    (re.compile(r"https?://(?:www\.)?twitch\.tv/",          re.IGNORECASE), "Twitchリンク"),
    (re.compile(r"https?://(?:www\.)?discord\.(?:com|gg)/", re.IGNORECASE), "Discordリンク"),
    (re.compile(r"https?://(?:www\.)?amazon\.(?:co\.jp|com)/", re.IGNORECASE), "Amazonリンク"),
    (re.compile(r"https?://(?:www\.)?nicovideo\.jp/",       re.IGNORECASE), "ニコニコリンク"),
    (re.compile(r"https?://(?:www\.)?pixiv\.net/",          re.IGNORECASE), "Pixivリンク"),
    (re.compile(r"https?://(?:www\.)?steamcommunity\.com/", re.IGNORECASE), "Steamリンク"),
]


def _parse_custom_url_labels(raw: str) -> list[tuple[re.Pattern, str]]:
    """CUSTOM_URL_LABELS（例: "example.com=例のURL,foo.org=フーのURL"）を解析する。

    ドメインはサブドメインも含めて一致させ、組み込みのラベルより優先する。不正な項目は無視する。
    """
    labels: list[tuple[re.Pattern, str]] = []
    for part in raw.split(","):
        domain, sep, label = part.partition("=")
        domain, label = domain.strip().lower(), label.strip()
        if not sep or not domain or not label:
            continue
        pattern = re.compile(rf"https?://(?:[^/]+\.)?{re.escape(domain)}(?:[/:?#]|$)", re.IGNORECASE)
        labels.append((pattern, label))
    return labels


# 運用者ごとの URL ラベル（.env の CUSTOM_URL_LABELS）を組み込みより先に評価する
_URL_LABELS = _parse_custom_url_labels(get_config().custom_url_labels) + _BUILTIN_URL_LABELS


def _classify_url(m: re.Match) -> str:
    url = m.group(0)
    for pattern, label in _URL_LABELS:
        if pattern.match(url):
            return label
    return "URLリンク"

# スポイラー ||...|| （ネタバレ防止のため中身ごと読み上げない）
_SPOILER_RE = re.compile(r"\|\|.+?\|\|", re.DOTALL)

# コードブロック ```...``` （読み上げ対象外。インラインより先に処理する）
_CODEBLOCK_RE = re.compile(r"```.*?```", re.DOTALL)

# インラインコード `...` （バッククォートのみ除去して中身は読む）
_INLINE_CODE_RE = re.compile(r"`([^`]+)`")

# Discord メンション (<@123>, <@!123>, <#123>, <@&123>)
_MENTION_RE = re.compile(r"<(?:@[!&]?|#)\d+>")

# 絵文字: カスタム絵文字 <:name:id> <a:name:id>（group 1 が名前）か、Unicode の絵文字
# （肌の色・異体字セレクタ・ZWJ でつないだ合成絵文字は1つとして扱う）
_EMOJI_BASE = "[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u2300-\u23FF]"
_EMOJI_MOD = "[\uFE0F\U0001F3FB-\U0001F3FF]*"
_EMOJI_RE = re.compile(
    rf"<a?:(\w+):\d+>|{_EMOJI_BASE}{_EMOJI_MOD}(?:\u200D{_EMOJI_BASE}{_EMOJI_MOD})*"
)

# 1メッセージで読む絵文字の上限（これを超えた分は読まない）
_EMOJI_MAX = 3

# 連続する改行・空白を1つに
_WHITESPACE_RE = re.compile(r"\s+")

# 5文字以上連続する同一文字（横方向スパム抑制）
_REPEAT_RE = re.compile(r"(.)\1{4,}")

# ASCII英数字のみの単語（単語境界適用対象の判定用）
_ASCII_WORD_RE = re.compile(r"^[a-zA-Z0-9]+$")

# 縦方向スパムで連続する同一行を最大3行に圧縮
_LINE_MAX_REPEAT = 3

# 辞書適用前に入力を max_length の何倍で切り詰めるか。
# 辞書の正規表現は「文字数 × 単語数」に比例して重くなるため、どうせ切り捨てる部分には適用しない
_PRE_DICT_LENGTH_FACTOR = 4

WordDictItems = frozenset[tuple[str, str]]


def _collapse_repeated_lines(text: str) -> str:
    """改行で繰り返される同一行を最大 _LINE_MAX_REPEAT 行に圧縮する。

    例:
        "w\\nw\\nw\\nw\\nw" → "w\\nw\\nw"
        "草\\n草\\n草\\n草" → "草\\n草\\n草"
    空行・空白のみの行は比較対象から除外（ただし出力には含めない）。
    """
    lines = text.splitlines()
    result: list[str] = []
    prev_stripped: str | None = None
    count = 0
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue  # 空行は捨てる（後続の whitespace collapse でどうせ消える）
        if stripped == prev_stripped:
            count += 1
        else:
            count = 1
            prev_stripped = stripped
        if count <= _LINE_MAX_REPEAT:
            result.append(stripped)   # stripped を使って余分な空白も除去
    return " ".join(result)           # 改行ではなく半角スペースで連結


def _limit_emoji(text: str) -> str:
    """絵文字の連打で同じ名前を何度も読まないようにする。

    - 同じ絵文字が続いたら（間が空白だけでも）1つにまとめる
    - 1メッセージで読む絵文字は _EMOJI_MAX 個まで（それ以降は読まない）
    カスタム絵文字は名前に置き換え、Unicode の絵文字はそのまま残す。
    """
    kept = 0
    prev: str | None = None
    prev_end = 0

    def _replace(m: re.Match[str]) -> str:
        nonlocal kept, prev, prev_end
        token = m.group(0) if m.group(1) is None else m.group(1)
        consecutive = prev == token and not text[prev_end:m.start()].strip()
        prev, prev_end = token, m.end()
        if consecutive or kept >= _EMOJI_MAX:
            return ""
        kept += 1
        return token

    return _EMOJI_RE.sub(_replace, text)


@functools.lru_cache(maxsize=32)
def _compile_dict(
    items: frozenset[tuple[str, str]],
) -> tuple[re.Pattern[str], dict[str, str], dict[str, str]] | None:
    """辞書から置換用の正規表現と、(完全一致の表, 大文字小文字を無視した表) を生成する（辞書内容が同じ間は再利用）。

    正規表現の交替 (A|B) は「先に書いた方」を優先するため、長い語から並べる
    ことで最長一致にする。例: 「東京駅」を「東京」より先に試す。
    ASCII のみの単語は \b で単語境界を付けて部分一致を防ぐ。

    「ABC」と「abc」のように大文字小文字だけが違う語が両方あるときは、書いたとおりの語を優先し、
    どちらとも違う書き方（「Abc」など）は語の並び順で先の方を使う。frozenset の順に任せると
    文字列のハッシュ（起動ごとに変わる）で読みが決まり、再起動のたびに読みが変わってしまう。
    """
    # 空キーは空文字にマッチし全文字間へ展開されるため除外する
    sorted_words = sorted((w for w, _ in items if w), key=len, reverse=True)
    if not sorted_words:
        return None
    alternatives = []
    for word in sorted_words:
        esc = re.escape(word)
        if _ASCII_WORD_RE.fullmatch(word):
            alternatives.append(rf"\b{esc}\b")
        else:
            alternatives.append(esc)
    combined_pat = re.compile("|".join(alternatives), re.IGNORECASE)
    exact_dict = dict(items)
    lower_dict: dict[str, str] = {}
    for k, v in sorted(items):
        lower_dict.setdefault(k.lower(), v)
    return combined_pat, exact_dict, lower_dict


def filter_message(
    text: str,
    word_dict: dict[str, str] | WordDictItems,
    max_length: int = 100,
) -> str | None:
    """
    メッセージを読み上げ用テキストに変換する。
    読み上げ不要な場合は None を返す。
    word_dict に frozenset を渡すと、正規表現キャッシュの検索で辞書の複製を省ける。
    """
    # 空文字・空白のみは無視
    text = text.strip()
    if not text:
        return None

    # スポイラー・コードブロックは読み上げない（中身ごと除去）
    text = _SPOILER_RE.sub("", text)
    text = _CODEBLOCK_RE.sub("", text)
    # インラインコードはバッククォートだけ外して中身は読む
    text = _INLINE_CODE_RE.sub(lambda m: m.group(1), text)

    # URL をサービス名に置換（GitHub/YouTube 等は識別、その他は「URLリンク」）
    text = _URL_RE.sub(_classify_url, text)

    # メンションを除去
    text = _MENTION_RE.sub("", text)

    # 絵文字の連打を抑える（カスタム絵文字は名前で読む。例: <:smile:123> → smile）
    text = _limit_emoji(text)

    # 読み替え辞書を適用（大文字小文字区別なし）
    if word_dict:
        text = text[: max_length * _PRE_DICT_LENGTH_FACTOR]
        items = word_dict if isinstance(word_dict, frozenset) else frozenset(word_dict.items())
        compiled = _compile_dict(items)
        if compiled is not None:
            combined_pat, exact_dict, lower_dict = compiled

            def _dict_replace(m: re.Match[str]) -> str:
                word = m.group(0)
                if word in exact_dict:
                    return exact_dict[word]
                return lower_dict.get(word.lower(), word)

            text = combined_pat.sub(_dict_replace, text)

    # 縦方向スパム: 同じ行が3行以上連続する場合に圧縮
    text = _collapse_repeated_lines(text)

    # 連続空白を整理（改行もスペースに正規化）
    text = _WHITESPACE_RE.sub(" ", text).strip()

    # 横方向スパム: 同一文字の5連打以上を3文字に圧縮（wwwww→www、！！！！→！！！）
    text = _REPEAT_RE.sub(lambda m: m.group(1) * 3, text)

    # 空になったら無視
    if not text:
        return None

    # 長文カット
    if len(text) > max_length:
        text = text[:max_length] + "、以下省略"

    return text
