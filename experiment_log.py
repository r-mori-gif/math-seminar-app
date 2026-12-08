# -*- coding: utf-8 -*-
"""
実験用のログ・参加者ID管理モジュール（提案システムと、単一解答システムで共通）

1) すべてのログ行に、参加者ID・セッションID・条件・課題番号・問題ID・経過秒・版・種別 を付ける
      （スプレッドシートの I〜P 列。A〜H 列は、もとの列）
2) ログは、スプレッドシートの「シート2」タブに書く（なければ作り、見出し行も入れる）
3) 課題の開始（TASK_START）と終了（TASK_END）を記録する
"""
import datetime
import hashlib
import json
import re
import time
import unicodedata
import uuid

import streamlit as st

# ----------------------------------------------------
# 設定値
# ----------------------------------------------------
APP_VERSION = "exp-2026-12-v2"          # コードを変えたら更新する（どの版で取ったデータかを区別するため）
REQUIRE_PARTICIPANT_ID = True           # True: 参加者IDがないと開始できない
CONDITION_PROPOSED = "提案システム"
CONDITION_BASELINE = "従来の生成AI（単一解答）"
LOG_SHEET_NAME = "シート2"               # ログを書くタブの名前
PID_PATTERN = re.compile(r"^[A-Z0-9_-]{1,20}$")

# シートの列（A〜H は、もとの列。I〜P を追加）
BASE_COLUMNS = ["timestamp", "model", "turn", "speaker", "content",
                "prompt_tokens", "completion_tokens", "total_tokens"]
EXTRA_COLUMNS = ["participant_id", "session_id", "condition", "task_no", "problem_id",
                 "elapsed_sec", "app_version", "event_type"]
COLUMNS = BASE_COLUMNS + EXTRA_COLUMNS


# ----------------------------------------------------
# シート（「シート2」タブ）
# ----------------------------------------------------
def open_log_worksheet(spreadsheet, name=LOG_SHEET_NAME):
    """ログ用のタブを開く。なければ作る。1行目が空なら、見出し行を入れる。"""
    try:
        ws = spreadsheet.worksheet(name)
    except Exception:
        ws = spreadsheet.add_worksheet(title=name, rows=2000, cols=len(COLUMNS))
    try:
        if not any(str(c).strip() for c in ws.row_values(1)):
            ws.append_row(COLUMNS)
    except Exception:
        pass
    return ws


# ----------------------------------------------------
# 参加者情報
# ----------------------------------------------------
def normalize_pid(text):
    """全角→半角、空白除去、大文字化（P01 と ｐ０１ を同じIDとして扱う）。"""
    return unicodedata.normalize("NFKC", text or "").strip().upper()


def render_participant_form(condition):
    """開始画面に、実験情報の入力欄を出す。"""
    s = st.session_state
    st.markdown("#### 🧪 実験情報")
    c1, c2, c3 = st.columns(3)
    with c1:
        st.text_input("参加者ID（半角英数字。例: P01）", value=s.get("exp_pid", ""), key="exp_in_pid")
    with c2:
        st.number_input("課題番号（その参加者の何問目か）", min_value=1, max_value=20,
                        value=int(s.get("exp_next_task_no", 1)), step=1, key="exp_in_task")
    with c3:
        st.text_input("問題ID（任意。例: A1）", key="exp_in_problem")
    st.caption(f"実験条件: {condition}")


def participant_ok():
    pid = normalize_pid(st.session_state.get("exp_in_pid", ""))
    if not pid:
        return not REQUIRE_PARTICIPANT_ID
    return bool(PID_PATTERN.match(pid))


def begin_session(condition, prompts="", model=""):
    """議論（または解答）の開始時に呼ぶ。以降のログ行に、参加者IDなどが付く。"""
    s = st.session_state
    pid = normalize_pid(s.get("exp_in_pid", ""))
    task_no = int(s.get("exp_in_task", 1))
    s.exp_pid = pid
    s.exp_next_task_no = task_no + 1
    s.exp_meta = {
        "participant_id": pid,
        "session_id": uuid.uuid4().hex[:8],
        "condition": condition,
        "task_no": task_no,
        "problem_id": (s.get("exp_in_problem", "") or "").strip(),
        "started_at": time.time(),
        "prompt_hash": hashlib.md5((prompts or "").encode("utf-8")).hexdigest()[:8],
        "model": model,
        "end_logged": False,
    }


def end_session():
    """セッションの初期化時に呼ぶ。参加者ID（と次の課題番号）は残す。"""
    st.session_state.pop("exp_meta", None)


def render_sidebar_info():
    """サイドバーに、いまの参加者IDと課題番号を小さく出す（入力ミスに気づくため）。"""
    meta = st.session_state.get("exp_meta")
    if meta:
        st.caption(f"参加者ID: {meta['participant_id']}　課題番号: {meta['task_no']}")


def event_type(speaker):
    sp = str(speaker)
    if sp.startswith("アキト") or sp.startswith("ハルタ"):
        return "agent_utterance"
    if sp.startswith("生成AI"):
        return "ai_response"
    if sp.startswith("USER_INTERVENTION"):
        return "learner_intervention"
    if sp == "USER_PROBLEM":
        return "problem"
    if sp.startswith("DRAWING_"):
        return "drawing"
    if sp.startswith("TASK_"):
        return "task"
    if sp.startswith("API_"):
        return "error"
    if sp == "SYSTEM":
        return "system"
    return "other"


def row_extras(speaker):
    """すべてのログ行の、I〜P 列。"""
    s = st.session_state
    meta = s.get("exp_meta") or {}
    started = meta.get("started_at")
    elapsed = round(time.time() - started, 1) if started else ""
    return [meta.get("participant_id", s.get("exp_pid", "")), meta.get("session_id", ""),
            meta.get("condition", ""), meta.get("task_no", ""), meta.get("problem_id", ""),
            elapsed, APP_VERSION, event_type(speaker)]


# ----------------------------------------------------
# 課題の開始・終了
# ----------------------------------------------------
def log_task_start(log_to_sheet, problem_text, is_geom, has_image):
    s = st.session_state
    meta = s.get("exp_meta") or {}
    log_to_sheet("TASK_START", json.dumps({
        "participant_id": meta.get("participant_id"), "session_id": meta.get("session_id"),
        "condition": meta.get("condition"), "task_no": meta.get("task_no"), "problem_id": meta.get("problem_id"),
        "problem_text": problem_text, "problem_is_image": has_image, "geometry": is_geom,
        "app_version": APP_VERSION, "prompt_hash": meta.get("prompt_hash"), "model": meta.get("model"),
        "started_at": datetime.datetime.fromtimestamp(meta.get("started_at", time.time())).isoformat(timespec="seconds"),
    }, ensure_ascii=False), turn=s.get("current_turn", "-"))


def log_task_end_once(log_to_sheet, reason):
    """課題の終了を、1回だけ記録する（reason: finished／reset）。"""
    s = st.session_state
    meta = s.get("exp_meta")
    if not meta or meta.get("end_logged"):
        return
    log = s.get("discussion_log", [])
    info = {
        "reason": reason,
        "finished_flag": bool(s.get("is_finished")),
        "duration_sec": round(time.time() - meta["started_at"], 1),
        "turns": max(int(s.get("current_turn", 1)) - 1, 0),
        "agent_utterances": len([l for l in log if l.get("role") == "assistant"]),   # 単一解答では、AIの返答の数
        "learner_interventions": len([l for l in log if str(l.get("speaker", "")).startswith("ユーザー（あなた）")]),
        "tokens_in_utterances": sum((l.get("usage") or {}).get("total_tokens", 0) for l in log),
    }
    if s.get("learner_draws"):
        info["figure"] = {"submissions": s.get("fig_attempts", 0), "redraws": s.get("fig_redraw_count", 0),
                          "redraw_suggested": s.get("fig_suggest_count", 0), "redraw_declined": s.get("fig_redraw_declined", 0),
                          "source_last": s.get("fig_source")}
    meta["end_logged"] = True
    log_to_sheet("TASK_END", json.dumps(info, ensure_ascii=False), turn=s.get("current_turn", "-"))
