# -*- coding: utf-8 -*-
"""
数式の表示の補正（提案システム・単一解答システムで共通）

生成AIの出力は、数式の書き方（区切り記号）が一定でない。Streamlitは、$...$（文中）と $$...$$（別行）しか
数式として表示しないので、次のように整えてから表示する。表示用の補正だけで、ログに残る本文は変えない。

  1) 複数行にわたる数式（\\[ ... \\] や $$ ... $$）を、1行の $$ ... $$ にまとめる
       （以前の補正は、行ごとに処理していたため、複数行の数式を壊して、数式がそのまま表示されていた）
  2) \\( ... \\) を $...$ に直す
  3) ```latex などのコードブロックを、数式にする
  4) 区切りのない数式（\\boxed{...} や \\frac{...}{...} など）を、$...$ または $$...$$ で囲む
  5) そのあと、もとからあった行ごとの補正（片方だけの $$ の修復など）をかける
"""
import re

_CODE_OR_MATH = re.compile(r"(```.*?```|\$\$.*?\$\$|\$[^$\n]+?\$|`[^`\n]+`)", re.S)
_BARE_CMD = re.compile(r"\\[A-Za-z]+")
# 数式として続く文字（日本語の文字は含めない）
_RUN = re.compile(r"(?:\\[A-Za-z]+|[A-Za-z0-9_^{}=+\-*/().,<>|&!\[\]:;\s])+")


def _collapse(s):
    return re.sub(r"\s*\n\s*", " ", s.strip())


def _display(m):
    return "\n\n$$ " + _collapse(m.group(1)) + " $$\n\n"


def _wrap_bare_line(line):
    """数式の区切りがない行の、数式の部分を囲む。"""
    if "$" in line or not _BARE_CMD.search(line):
        return line
    stripped = line.strip()
    m = _RUN.fullmatch(stripped)
    if m:                                       # 行全体が数式
        return "\n$$ " + stripped + " $$\n"

    def repl(mm):
        s = mm.group(0)
        if not _BARE_CMD.search(s):
            return s
        core = s.strip()
        lead = s[: len(s) - len(s.lstrip())]
        trail = s[len(s.rstrip()):]
        return f"{lead}${core}${trail}"
    return _RUN.sub(repl, line)


def normalize_math(text):
    if not text:
        return text
    # 3) ```latex / tex / math のコードブロック
    text = re.sub(r"```(?:latex|tex|math)\s*\n(.*?)```", _display, text, flags=re.S | re.I)
    # 1) 別行立ての数式を、1行にまとめる
    text = re.sub(r"\\\[(.*?)\\\]", _display, text, flags=re.S)
    text = re.sub(r"\$\$(.*?)\$\$", _display, text, flags=re.S)
    # 2) 文中の数式
    text = re.sub(r"\\\((.*?)\\\)", lambda m: "$" + _collapse(m.group(1)) + "$", text, flags=re.S)
    # 4) 区切りのない数式（数式・コードブロックの外だけ）
    parts = _CODE_OR_MATH.split(text)
    for k in range(0, len(parts), 2):
        parts[k] = "\n".join(_wrap_bare_line(ln) for ln in parts[k].split("\n"))
    out = "".join(parts)
    return re.sub(r"\n{3,}", "\n\n", out)


def _legacy_format(text):
    if not text:
        return text

    # 基本的な括弧表記の置換
    text = text.replace(r'\[', '$$').replace(r'\]', '$$')
    text = text.replace(r'\(', '$').replace(r'\)', '$')

    lines = text.split('\n')
    fixed_lines = []

    for line in lines:
        stripped = line.strip()

        # パターンA: 行頭が '=' や '\qquad', '\frac' などのLaTeX数式で始まり、末尾にだけ '$$' がある場合
        # 例: =(t^2...)$$ や \qquad t=...$$
        if re.match(r'^[=\\].*?\$\$$', stripped) and not stripped.startswith('$$'):
            line = '$$ ' + stripped

        # パターンB: 行頭に '$$' があり、末尾に '$$' がない場合
        elif stripped.startswith('$$') and stripped.count('$$') == 1:
            line = line + ' $$'

        # パターンC: 行の途中に単独で '$$' があり、手前が数式らしい記述の場合
        # 例: = (式) $$ ここからは文章...
        elif '$$' in line and line.count('$$') % 2 != 0:
            # 行頭から最初の '$$' までの間に LaTeX 記号があるかチェック
            prefix, suffix = line.split('$$', 1)
            if any(char in prefix for char in ['\\', '^', '_', '{', '}', '=']):
                line = '$$ ' + prefix.strip() + ' $$ ' + suffix.strip()

        fixed_lines.append(line)

    text = '\n'.join(fixed_lines)

    # 全体を通して $ や $$ の整合性をチェック（奇数個なら末尾を補正して赤文字エラーを防ぐ）
    if text.count('$$') % 2 != 0:
        text += '$$'

    return text


def format_math_formulas(text):
    """表示用に、数式を整える。"""
    if not text:
        return text
    return _legacy_format(normalize_math(text))
