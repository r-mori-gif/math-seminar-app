# -*- coding: utf-8 -*-
"""
数学問題の解答（生成AI）  ── 比較条件：従来の生成AI（単一解答）

提案システム（app.py）と、画面や入力はなるべく同じにして、AIの動きだけを、
通常の生成AI（チャット）と同じにしたもの。
  ・システムプロンプトも、役割設定も、制約も付けず、問題（と学習者の図）を、そのままAPIに渡す
  ・AIの返答を、そのまま表示する（数式の表示用の補正だけ、提案システムと同じものを使う）
  ・学習者は、続けて質問できる（通常のチャットと同じ）
ログは、提案システムと同じ「シート2」タブ・同じ列に書く（condition 列で区別できる）。
"""
import streamlit as st
import base64
import re
import datetime
from datetime import timezone, timedelta
import time
from openai import OpenAI
import gspread
import drawing_assist as da   # 図の入力（白板・写真）。提案システムと共通
import experiment_log as ex   # 参加者ID・ログ。提案システムと共通

# ----------------------------------------------------
# 1. ページ初期設定
# ----------------------------------------------------
st.set_page_config(page_title="数学問題の解答（生成AI）", layout="wide")
st.title("数学問題の解答（生成AI）")

SESSION_DEFAULTS = {
    "messages": [],            # APIに渡す会話の履歴
    "current_turn": 1,
    "discussion_log": [],      # 画面に表示する会話
    "system_started": False,
    "is_finished": False,
    "problem_text": "",
    "has_image": False,
    "is_geometry": False,
    "image_content": None,
    "image_bytes": None,
    "bl_need_reply": False,    # AIの返答を作る必要があるか
    "bl_failed": False,        # 直近の返答の取得に失敗したか
}
for _k, _v in SESSION_DEFAULTS.items():
    if _k not in st.session_state:
        st.session_state[_k] = _v if not isinstance(_v, (list, dict)) else type(_v)()

# 図の入力・参加者IDのモジュールの状態を初期化
da.init_state()

# APIの設定（提案システムと同じモデル・同じ記録先）
client = OpenAI(
    api_key=st.secrets.get("OPENAI_API_KEY"),
)
MODEL = "gpt-6-sol"
SPREADSHEET_ID = "1_sRw5amkLY_-O0sj2VlIJklr05DSXJ3Lf8DIYxVSw5c"

# 通常の生成AIと同じにするため、システムプロンプトは付けない（付ける場合は文字列を入れる）
BASELINE_SYSTEM_PROMPT = None
MAX_TOKENS = 4096     # 解答を最後まで出せるように、提案システム（1発言2048）より大きくしている

# ----------------------------------------------------
# 2. Googleスプレッドシート接続（「シート2」タブ）
# ----------------------------------------------------
@st.cache_resource
def init_gspread():
    try:
        creds_dict = dict(st.secrets["gcp_service_account"])
        if "private_key" in creds_dict:
            creds_dict["private_key"] = creds_dict["private_key"].replace("\\n", "\n")
            
        gc = gspread.service_account_from_dict(creds_dict)
        spreadsheet = gc.open_by_key(SPREADSHEET_ID)
        return ex.open_log_worksheet(spreadsheet)  # ログは「シート2」タブに書く（なければ作る）
    except Exception as e:
        st.error(f"❌ スプレッドシート接続失敗: {type(e).__name__} - {e}")
        return None

worksheet = init_gspread()

def log_to_sheet(speaker, content, usage=None, turn="-"):
    """スプレッドシート書き込み用ヘルパー関数"""
    if worksheet:
        try:
            jst = timezone(timedelta(hours=9), 'JST')
            timestamp = datetime.datetime.now(jst).strftime("%Y-%m-%d %H:%M:%S")
            p_tok = usage.get("prompt_tokens", 0) if usage else 0
            c_tok = usage.get("completion_tokens", 0) if usage else 0
            t_tok = usage.get("total_tokens", 0) if usage else 0
            
            row = [timestamp, MODEL, turn, speaker, content, p_tok, c_tok, t_tok] + ex.row_extras(speaker)
            worksheet.append_row(row)
        except Exception as e:
            st.sidebar.warning(f"スプレッドシート記録エラー: {e}")


def reset_session():
    """セッションの初期化関数"""
    da.log_summary_once(log_to_sheet)
    ex.log_task_end_once(log_to_sheet, "reset")
    for key in list(SESSION_DEFAULTS):
        if key in st.session_state:
            del st.session_state[key]
    da.reset_state()
    ex.end_session()

# ----------------------------------------------------
# 3. 数式の表示用の補正（提案システムと同じ）
# ----------------------------------------------------
def format_math_formulas(text):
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

# ----------------------------------------------------
# 4. 生成AIの呼び出し（そのまま）
# ----------------------------------------------------
def call_ai(history, turn):
    """会話の履歴を、そのままAPIに渡して、返答を受け取る。"""
    msgs = ([{"role": "system", "content": BASELINE_SYSTEM_PROMPT}] if BASELINE_SYSTEM_PROMPT else []) + history
    retries = 3
    while retries > 0:
        try:
            response = client.chat.completions.create(
                model=MODEL,
                messages=msgs,
                max_completion_tokens=MAX_TOKENS
            )
            text = response.choices[0].message.content.strip()
            usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
            if hasattr(response, "usage") and response.usage:
                usage["prompt_tokens"] = getattr(response.usage, "prompt_tokens", 0)
                usage["completion_tokens"] = getattr(response.usage, "completion_tokens", 0)
                usage["total_tokens"] = getattr(response.usage, "total_tokens", 0)
            if text:
                return text, usage
            retries -= 1
        except Exception as e:
            log_to_sheet("API_ERROR", f"{type(e).__name__}: {e}", turn=turn)   # 失敗も記録する
            time.sleep(3)
            retries -= 1
    log_to_sheet("API_FAILED", "再試行がすべて失敗しました", turn=turn)
    return None, None


def figure_part():
    s = st.session_state
    return {"type": "image_url", "image_url": {"url": da._data_url(s.fig_accepted_img, s.fig_accepted_mime)}}


def first_user_content():
    """最初のメッセージ：問題（と、学習者の図）を、そのまま渡す。"""
    s = st.session_state
    text = "この問題を解いてください。" if s.has_image else s.problem_text
    parts = [s.image_content] if s.has_image else []
    if s.get("learner_draws") and s.get("fig_accepted_img"):
        text += "\n\n（添付した図は、私が描いた図です。）"
        parts.append(figure_part())
    return text if not parts else [{"type": "text", "text": text}] + parts


# ----------------------------------------------------
# 5. UIの構築
# ----------------------------------------------------
if not st.session_state.system_started:
    # ── 入力設定画面（提案システムと同じ） ──
    st.subheader("📐 問題の条件設定")

    choice = st.radio("数学問題の入力形式を選択してください", ("テキスト直接入力", "PNG画像をアップロード"))

    uploaded_file = None
    problem_input_text = ""

    if choice == "PNG画像をアップロード":
        uploaded_file = st.file_uploader("問題を写したPNG画像", type=["png"])
        if uploaded_file is not None:
            st.image(uploaded_file, caption="アップロードされた問題のプレビュー", width=400)
    else:
        problem_input_text = st.text_area("解いて欲しい数学の問題を入力してください:", height=150)

    is_geom = st.checkbox("📐 この問題は図形問題ですか？（最初に学習者が図を描きます）", value=False)
    if is_geom and not da.CANVAS_AVAILABLE:
        st.info("白板に描くには streamlit-drawable-canvas が必要です（未インストールのため、写真での提出のみ使えます）。")

    ex.render_participant_form(ex.CONDITION_BASELINE)  # 参加者ID・課題番号・問題ID・実験条件

    if st.button("開始する", type="primary"):
        if choice == "テキスト直接入力" and not problem_input_text.strip():
            st.error("❌ 問題文テキストを入力してください。")
        elif choice == "PNG画像をアップロード" and uploaded_file is None:
            st.error("❌ 問題画像をアップロードしてください。")
        elif not ex.participant_ok():
            st.error("❌ 参加者IDを、半角英数字で入力してください（例: P01）。")
        else:
            ex.begin_session(condition=ex.CONDITION_BASELINE, prompts=BASELINE_SYSTEM_PROMPT or "", model=MODEL)
            st.session_state.has_image = (choice == "PNG画像をアップロード")
            st.session_state.is_geometry = is_geom
            st.session_state.learner_draws = is_geom           # 図形問題では、提案システムと同じく、最初に学習者が図を用意する
            st.session_state.fig_phase = "drawing" if is_geom else "discussion"

            if st.session_state.has_image:
                bytes_data = uploaded_file.getvalue()
                st.session_state.image_bytes = bytes_data
                image_base64 = base64.b64encode(bytes_data).decode("utf-8")
                st.session_state.image_content = {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/png;base64,{image_base64}"}
                }
                st.session_state.problem_text = "[画像の問題]"
            else:
                st.session_state.image_bytes = None
                st.session_state.image_content = None
                st.session_state.problem_text = problem_input_text

            log_to_sheet("SYSTEM", "========== [新規課題 開始（従来の生成AI）] ==========")
            log_to_sheet("USER_PROBLEM", f"[図形問題フラグ: {is_geom}] {st.session_state.problem_text}")
            log_to_sheet("SYSTEM", f"[図形問題（学習者が作図）: {is_geom}]")
            ex.log_task_start(log_to_sheet, st.session_state.problem_text, is_geom, st.session_state.has_image)

            st.session_state.system_started = True
            st.session_state.is_finished = False
            if not is_geom:
                st.session_state.messages = [{"role": "user", "content": first_user_content()}]
                st.session_state.bl_need_reply = True
            st.rerun()

else:
    # ── 解答中画面 ──
    with st.sidebar:
        st.header("📌 解いている問題")
        if st.session_state.has_image and st.session_state.image_bytes:
            st.image(st.session_state.image_bytes, caption="問題の画像", use_container_width=True)
        else:
            st.info(st.session_state.problem_text)

        da.render_sidebar_figure(log_to_sheet)  # 学習者が用意した図（いつでも描き直せる）
        ex.render_sidebar_info()                # 参加者IDと課題番号

        st.divider()
        st.subheader("⚙️ 進行状況")
        st.write(f"**AIの返答の数:** {len([l for l in st.session_state.discussion_log if l['role'] == 'assistant'])}")
        if st.session_state.is_geometry:
            st.success("📐 図形問題：学習者が図を用意します")

        if not st.session_state.is_finished and st.button("課題を終了する"):
            st.session_state.is_finished = True
            da.log_summary_once(log_to_sheet)
            ex.log_task_end_once(log_to_sheet, "finished")
            st.rerun()
        if st.button("セッションを初期化"):
            reset_session()
            st.rerun()

    # 図形問題：最初に学習者が図を用意（白板・写真）。提出すると、問題と図を、そのままAIに渡す
    if st.session_state.get("learner_draws") and st.session_state.get("fig_phase") == "drawing":
        redraw = st.session_state.fig_attempts > 0
        got = da.render_figure_input(
            "✏️ 図を描き直してください" if redraw else "✏️ まず、問題の図を用意してください",
            "問題の条件を、自分で図にしてください。点の名前や、分かっている長さ・角も書き込みます。"
            "図は、間違っていても構いません。提出すると、問題と図を、生成AIに渡します。",
            "📤 図を提出する")
        if got:
            img, source = got
            was_redraw = da.register_submission(img, source, {}, log_to_sheet)
            st.session_state.discussion_log.append(da.figure_log_entry(img[0], source, was_redraw))
            if not was_redraw:
                st.session_state.messages = [{"role": "user", "content": first_user_content()}]
            else:
                st.session_state.messages.append({"role": "user", "content": [
                    {"type": "text", "text": "図を描き直しました。この図で考え直してください。"}, figure_part()]})
            st.session_state.bl_need_reply = True
            st.rerun()
        st.stop()

    # 生成AIの返答を作る（最初の解答、または、続きの質問への返答）
    if st.session_state.bl_need_reply and not st.session_state.is_finished:
        with st.spinner("🤖 生成AIが回答を作成しています…"):
            reply, usage = call_ai(st.session_state.messages, st.session_state.current_turn)
        st.session_state.bl_need_reply = False
        if reply:
            st.session_state.bl_failed = False
            st.session_state.messages.append({"role": "assistant", "content": reply})
            st.session_state.discussion_log.append({"role": "assistant", "speaker": "生成AI",
                                                    "content": format_math_formulas(reply), "usage": usage})
            log_to_sheet("生成AI", reply, usage=usage, turn=st.session_state.current_turn)
            st.session_state.current_turn += 1
        else:
            st.session_state.bl_failed = True
        st.rerun()

    # 会話の表示
    st.subheader("💬 会話")
    for log in st.session_state.discussion_log:
        with st.chat_message(log["role"]):
            st.markdown(f"**{log['speaker']}**")
            if log.get("content"):
                st.markdown(log["content"])
            if log.get("figure_image"):
                st.image(log["figure_image"], caption="学習者が用意した図", width=360)
            if log.get("usage"):
                st.caption(f"📊 Prompt: {log['usage']['prompt_tokens']} | Completion: {log['usage']['completion_tokens']} | Total: {log['usage']['total_tokens']}")

    st.divider()

    if st.session_state.is_finished:
        st.success("🤝 課題を終了しました。お疲れ様でした。")
        if st.button("🔄 次の課題へ"):
            reset_session()
            st.rerun()
    else:
        if st.session_state.bl_failed:
            st.error("生成AIの返答を取得できませんでした。")
            if st.button("もう一度試す"):
                st.session_state.bl_need_reply = True
                st.rerun()
        question = st.chat_input("生成AIに質問する")
        if question and question.strip():
            st.session_state.discussion_log.append({"role": "user", "speaker": "ユーザー（あなた）",
                                                    "content": question, "usage": None})
            st.session_state.messages.append({"role": "user", "content": question})
            log_to_sheet("USER_INTERVENTION (To: 生成AI)", question, turn=st.session_state.current_turn)
            st.session_state.bl_need_reply = True
            st.rerun()
