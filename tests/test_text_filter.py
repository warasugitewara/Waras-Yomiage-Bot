from pathlib import Path

import pytest

import channel_store
from text_filter import filter_message


def test_empty_message_is_ignored() -> None:
    assert filter_message("   ", {}) is None


def test_url_is_labeled() -> None:
    assert filter_message("見て https://github.com/foo/bar", {}) == "見て GitHubリンク"
    assert filter_message("https://example.com/x", {}) == "URLリンク"


def test_mention_and_custom_emoji() -> None:
    assert filter_message("<@123> やあ <:smile:456>", {}) == "やあ smile"


def test_spoiler_and_codeblock_are_removed() -> None:
    assert filter_message("a ||ネタバレ|| b ```code``` c", {}) == "a b c"


def test_inline_code_content_is_read() -> None:
    assert filter_message("`ls` して", {}) == "ls して"


def test_horizontal_repeat_is_collapsed() -> None:
    assert filter_message("wwwwwww", {}) == "www"


def test_vertical_repeat_is_collapsed() -> None:
    assert filter_message("草\n草\n草\n草\n草", {}) == "草 草 草"


def test_long_text_is_truncated() -> None:
    assert filter_message("あいうえおかきくけこ", {}, max_length=5) == "あいうえお、以下省略"


def test_longest_dictionary_key_wins() -> None:
    d = {"東京": "とうきょう", "東京都": "とうきょうと"}
    assert filter_message("東京都", d) == "とうきょうと"


def test_ascii_dictionary_key_uses_word_boundaries() -> None:
    assert filter_message("cat scatter", {"cat": "ねこ"}) == "ねこ scatter"


def test_ascii_dictionary_key_is_case_insensitive() -> None:
    assert filter_message("CAT", {"cat": "ねこ"}) == "ねこ"


def test_empty_dictionary_key_is_ignored() -> None:
    assert filter_message("abc", {"": "x"}) == "abc"


def test_dictionary_update_is_reflected() -> None:
    d = {"cat": "ねこ"}
    assert filter_message("cat", d) == "ねこ"
    d["cat"] = "キャット"
    assert filter_message("cat", d) == "キャット"


def test_long_input_is_truncated_before_dictionary() -> None:
    """辞書適用前に切り詰めても、出力は従来通り max_length で切られる"""
    # 同じ語だけの繰り返しは3回にまとめられるので、2語を交互に並べる
    text = "ab cd " * 500
    result = filter_message(text, {"ab": "えー"}, max_length=10)
    assert result == "えー cd えー c、以下省略"


def test_frozenset_dictionary_is_accepted() -> None:
    assert filter_message("cat", frozenset({("cat", "ねこ")})) == "ねこ"


def test_word_dict_items_cache_is_invalidated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(channel_store, "_DICT_FILE", tmp_path / "dict.json")
    wd = channel_store.WordDict()
    wd.add(1, "cat", "ねこ")
    first = wd.items(1)
    assert wd.items(1) is first  # 変更がなければ同じオブジェクト
    wd.add(1, "dog", "いぬ")
    assert wd.items(1) == frozenset({("cat", "ねこ"), ("dog", "いぬ")})
    wd.remove(1, "cat")
    assert wd.items(1) == frozenset({("dog", "いぬ")})
    wd.import_dict(1, {"x": "えっくす"}, replace=True)
    assert wd.items(1) == frozenset({("x", "えっくす")})


def test_case_variants_resolve_deterministically() -> None:
    """大文字小文字だけ違う語は、書いたとおりの語を優先し、それ以外は並び順で決める（起動ごとに変わらない）"""
    d = {"ABC": "エービーシー", "abc": "あびし"}
    assert filter_message("ABC", d) == "エービーシー"
    assert filter_message("abc", d) == "あびし"
    assert filter_message("Abc", d) == "エービーシー"  # sorted で "ABC" が先


def test_case_variants_same_reading_regardless_of_hash_seed() -> None:
    import os
    import subprocess
    import sys
    from pathlib import Path

    code = "from text_filter import filter_message; print(filter_message('Abc abc ABC', {'ABC': 'X', 'abc': 'Y', 'aBc': 'Z'}))"
    results = set()
    for seed in ("1", "2", "3", "4"):
        env = {**os.environ, "PYTHONHASHSEED": seed}
        out = subprocess.run(
            [sys.executable, "-c", code], env=env, cwd=Path(__file__).parent.parent,
            capture_output=True, text=True, check=True,
        )
        results.add(out.stdout.strip())
    assert results == {"X Y X"}


def test_repeated_custom_emoji_is_read_once() -> None:
    """同じカスタム絵文字の連打（間に空白があっても）は1回だけ読む"""
    assert filter_message("<:smile:1>" * 10, {}) == "smile"
    assert filter_message(" ".join(["<a:party_parrot:2>"] * 10), {}) == "party_parrot"
    assert filter_message("やった<:smile:1><:smile:1><:smile:1>", {}) == "やったsmile"


def test_repeated_unicode_emoji_is_collapsed() -> None:
    """Unicode の絵文字の連打も1つにまとめる（肌の色や ZWJ の合成絵文字も1つとして数える）"""
    assert filter_message("😂😂😂😂😂😂", {}) == "😂"
    assert filter_message("😂 😂 😂 😂", {}) == "😂"
    assert filter_message("👍🏻👍🏻👍🏻👍🏻", {}) == "👍🏻"
    family = "👨‍👩‍👧"
    assert filter_message(family * 3, {}) == family


def test_emoji_per_message_is_limited() -> None:
    """違う絵文字を並べても、1メッセージで読むのは3つまで"""
    assert filter_message("おはよう<:a:1><:b:2><:c:3><:d:4><:e:5>", {}) == "おはようabc"
    assert filter_message("🍣🍜🍙🍤🍱", {}) == "🍣🍜🍙"


def test_same_emoji_apart_is_not_merged() -> None:
    """文の間に置いた同じ絵文字は連打ではないので、上限の範囲で読む"""
    assert filter_message("<:w:1>あ<:w:1>い", {}) == "wあwい"
    assert filter_message("今日は☀️です", {}) == "今日は☀️です"


@pytest.mark.parametrize("text", ["?????????", "？？？？？？", "!!!!!", "・・・・・・", "?!?!?!", "??? ??? ???", "「？？？」", "?"])
def test_symbol_only_message_is_not_read(text: str) -> None:
    assert filter_message(text, {}) is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("え??????", "え?"),
        ("すごい!!! まじ???", "すごい! まじ?"),
        ("ほんと？？ それな", "ほんと？ それな"),
        ("本当？ (笑)", "本当？ (笑)"),
        ("1.5倍", "1.5倍"),
    ],
)
def test_symbol_run_is_collapsed_to_one(text: str, expected: str) -> None:
    assert filter_message(text, {}) == expected


def test_symbol_reading_from_dictionary_still_applies() -> None:
    # 「？→はてな」のように辞書に登録した記号は読む（辞書の後で記号をまとめるため）
    assert filter_message("?", {"?": "はてな"}) == "はてな"


def test_repeated_unit_and_word_are_limited() -> None:
    assert filter_message("abababababab", {}) == "ababab"
    assert filter_message("w w w w w w w w", {}) == "w w w"
    assert filter_message("草 草 草 草 草", {}) == "草 草 草"


@pytest.mark.parametrize("text", ["100000円", "1000000円", "1212121212", "2026年 10000000人"])
def test_digits_are_not_shortened(text: str) -> None:
    assert filter_message(text, {}) == text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("**重要** と __下線__ と ~~取り消し~~", "重要 と 下線 と 取り消し"),
        ("*斜体* と _斜体_", "斜体 と 斜体"),
        ("# 見出し", "見出し"),
        ("-# 小さい文字", "小さい文字"),
        ("> 引用です", "引用です"),
        (">>> 複数行\n引用", "複数行 引用"),
        ("- 箇条書き\n- 二つめ", "箇条書き 二つめ"),
        ("<t:1765800000:R> に集合", "日時 に集合"),
        ("</join:123456789012345678> を使って", "join を使って"),
        ("[公式サイト](https://example.com) を見て", "公式サイト を見て"),
        ("user_name さん", "user_name さん"),
        ("5 * 3 = 15", "5 * 3 = 15"),
    ],
)
def test_discord_markup_is_not_read(text: str, expected: str) -> None:
    assert filter_message(text, {}) == expected
