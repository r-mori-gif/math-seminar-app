# -*- coding: utf-8 -*-
"""
解答の提出アプリ（AIなしで、自力で解いた解答を提出する）

・Googleフォームの「自力で解く」ページから、このアプリを開く
・解答は、文章でも、手書きの写真（アップロード／カメラ）でも、両方でもよい
・提出内容は、他の2つのアプリと同じ「シート2」タブに、同じ列で記録される
    SOLUTION_SUBMIT : 問題ID・答え・文章の解法・かかった時間・写真の枚数
    IMAGE_META / IMAGE_CHUNK : 写真（復元は export_images.py）
・氏名は扱わない（参加者IDだけ）
"""
import datetime
import json
from datetime import timedelta, timezone

import gspread
import streamlit as st

import experiment_log as ex

st.set_page_config(page_title="数学問題解決の学習", layout="wide")
st.title("数学問題解決の学習：解答の提出")

SPREADSHEET_ID = "1_sRw5amkLY_-O0sj2VlIJklr05DSXJ3Lf8DIYxVSw5c"
PROBLEM_CHOICES = ["A1", "A2", "B1", "B2", "PRAC（練習）"]
MAX_IMAGES = 4
MAX_NOTE_CHARS = 20000


@st.cache_resource
def init_gspread():
    try:
        creds_dict = dict(st.secrets["gcp_service_account"])
        if "private_key" in creds_dict:
            creds_dict["private_key"] = creds_dict["private_key"].replace("\\n", "\n")
        gc = gspread.service_account_from_dict(creds_dict)
        spreadsheet = gc.open_by_key(SPREADSHEET_ID)
        return ex.open_log_worksheet(spreadsheet)
    except Exception as e:
        st.error(f"❌ スプレッドシート接続失敗: {type(e).__name__} - {e}")
        return None


worksheet = init_gspread()

if "sol_nonce" not in st.session_state:
    st.session_state.sol_nonce = 0          # 提出後に入力欄を空にするための番号
if "sol_done" not in st.session_state:
    st.session_state.sol_done = None


def _now():
    jst = timezone(timedelta(hours=9), "JST")
    return datetime.datetime.now(jst).strftime("%Y-%m-%d %H:%M:%S")


def _phase(problem_id):
    if problem_id.startswith("A"):
        return "pre"
    if problem_id.startswith("B"):
        return "post"
    return "practice"


def submit(problem_id, answer, note, minutes, files):
    """提出内容を、まとめて1回でシートに書く。成功したら (行数, 画像の数) を返す。"""
    ex.begin_session(condition=ex.CONDITION_UNAIDED)
    rows = []

    def log_to_sheet(speaker, content, usage=None, turn="-"):
        rows.append([_now(), "-", turn, speaker, content, 0, 0, 0] + ex.row_extras(speaker))

    ok_images = 0
    log_to_sheet("SOLUTION_SUBMIT", json.dumps({
        "problem_id": problem_id, "phase": _phase(problem_id), "answer": answer,
        "note": note[:MAX_NOTE_CHARS], "minutes": minutes, "no_ai_confirmed": True,
        "n_images": len(files)}, ensure_ascii=False))
    for i, f in enumerate(files, 1):
        iid = ex.log_image(log_to_sheet, "handwritten_solution", f.getvalue(), label=f"{i}/{len(files)}")
        ok_images += 1 if iid else 0
    worksheet.append_rows(rows, value_input_option="RAW")
    ex.end_session()
    return len(rows), ok_images


# ----------------------------------------------------
# 画面
# ----------------------------------------------------
st.info("AIなしで解いた解答を、ここから提出します。文章でも、手書きの写真でも、両方でも構いません。"
        "提出したら、Googleフォームに戻って「次へ」を押してください。")

if st.session_state.sol_done:
    st.success(st.session_state.sol_done)

n = st.session_state.sol_nonce
c1, c2 = st.columns(2)
with c1:
    st.text_input("参加者ID（半角英数字。例: P01）", key="exp_in_pid")
with c2:
    choice = st.selectbox("問題ID", PROBLEM_CHOICES, key=f"sol_problem_{n}")
problem_id = choice.split("（")[0]

answer = st.text_input("答え（分からない場合は「不明」）", key=f"sol_answer_{n}")
note = st.text_area("解法の要点（文章で提出する場合。写真だけでも構いません）", height=150, key=f"sol_note_{n}")
minutes = st.number_input("かかったおおよその時間（分）", min_value=0.0, max_value=180.0, value=0.0, step=0.5,
                          key=f"sol_minutes_{n}")

mode = st.radio("手書きの解答の写真", ["なし", "写真をアップロード", "カメラで撮る"], horizontal=True, key=f"sol_mode_{n}")
files = []
if mode == "写真をアップロード":
    up = st.file_uploader(f"解答の写真（最大{MAX_IMAGES}枚）", type=["png", "jpg", "jpeg", "webp"],
                          accept_multiple_files=True, key=f"sol_files_{n}")
    files = list(up or [])
elif mode == "カメラで撮る":
    cam = st.camera_input("解答を撮影してください", key=f"sol_cam_{n}")
    files = [cam] if cam else []
st.caption("写真に、氏名・連絡先・顔・学籍番号などが写らないようにしてください。")
for f in files:
    st.image(f.getvalue(), width=260)

no_ai = st.checkbox("AI・検索・参考書は使いませんでした。", key=f"sol_noai_{n}")

if st.button("提出する", type="primary"):
    pid = ex.normalize_pid(st.session_state.get("exp_in_pid", ""))
    problems = []
    if not pid or not ex.participant_ok():
        problems.append("参加者IDを、半角英数字で入力してください。")
    if not answer.strip():
        problems.append("答えを入力してください（分からない場合は「不明」）。")
    if not note.strip() and not files:
        problems.append("解法の要点（文章）か、手書きの写真の、どちらかを入力してください。")
    if len(files) > MAX_IMAGES:
        problems.append(f"写真は最大{MAX_IMAGES}枚までです。")
    if not no_ai:
        problems.append("「AI・検索・参考書は使いませんでした」にチェックしてください。")
    if worksheet is None:
        problems.append("記録先に接続できていません。実験者に連絡してください。")
    if problems:
        for p in problems:
            st.error(p)
    else:
        try:
            st.session_state.exp_in_problem = problem_id
            nrows, nimg = submit(problem_id, answer.strip(), note.strip(), minutes, files)
            st.session_state.sol_done = (f"✅ 提出しました（{problem_id}／参加者ID {pid}）。"
                                         f"写真 {nimg} 枚。Googleフォームに戻って「次へ」を押してください。")
            st.session_state.sol_nonce += 1
            st.rerun()
        except Exception as e:
            if type(e).__name__ in ("RerunException", "StopException"):
                raise
            st.error(f"提出に失敗しました。もう一度押してください。直らなければ実験者に連絡してください。（{type(e).__name__}: {e}）")
