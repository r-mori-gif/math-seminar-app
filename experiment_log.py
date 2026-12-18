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
APP_VERSION = "exp-2026-12-v3"          # コードを変えたら更新する（どの版で取ったデータかを区別するため）
REQUIRE_PARTICIPANT_ID = True           # True: 参加者IDがないと開始できない
CONDITION_PROPOSED = "提案システム"
CONDITION_BASELINE = "従来の生成AI（単一解答）"
CONDITION_UNAIDED = "自力（AIなし）"        # 解答提出アプリ（solution_app.py）の条件名
LOG_SHEET_NAME = "シート2"               # ログを書くタブの名前
PID_PATTERN = re.compile(r"^[A-Z0-9_-]{1,20}$")

# 画像をシートに残すときの設定（1セルは約5万字まで → base64を45,000字ずつに分けて、複数行に書く）
IMAGE_MAX_SIDE = 1280        # 長辺の最大ピクセル数
IMAGE_CHUNK_CHARS = 45000
IMAGE_MAX_CHUNKS = 8         # 1枚あたり最大8行（約27万バイトのJPEG）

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
    # 実験条件は、参加者の画面には出さない（ログの condition 列にだけ記録する）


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
    if sp.startswith("IMAGE_"):
        return "image"
    if sp.startswith("AI_FIGURE"):
        return "ai_figure_flag"
    if sp.startswith("SOLUTION_"):
        return "solution"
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
    if has_image and s.get("image_bytes"):                  # 画像で入力された問題文も、残す
        log_image(log_to_sheet, "problem_image", s.image_bytes, label="problem", turn=s.get("current_turn", "-"))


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


# ----------------------------------------------------
# 画像のログ（学習者が描いた図・撮った写真・手書きの解答など）
# ----------------------------------------------------
def _encode_image(img_bytes, max_side=IMAGE_MAX_SIDE, limit=IMAGE_CHUNK_CHARS * IMAGE_MAX_CHUNKS):
    """画像を、向きを直して縮小し、JPEG→base64にする。上限に収まるまで、画質→大きさの順に下げる。"""
    import base64
    import io
    from PIL import Image, ImageOps
    img = Image.open(io.BytesIO(img_bytes))
    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img, mask=img.split()[3])
        img = bg
    else:
        img = img.convert("RGB")
    side = max_side
    while side >= 320:
        cur = img
        if max(img.size) > side:
            k = side / max(img.size)
            cur = img.resize((max(1, int(img.width * k)), max(1, int(img.height * k))))
        for q in (85, 70, 55, 40):
            buf = io.BytesIO()
            cur.save(buf, format="JPEG", quality=q, optimize=True)
            b64 = base64.b64encode(buf.getvalue()).decode()
            if len(b64) <= limit:
                return b64, cur.size, len(buf.getvalue())
        side = int(side * 0.8)
    return None


def log_image(log_to_sheet, kind, img_bytes, label="", turn="-"):
    """画像を、シート2に残す。
    IMAGE_META 行（種類・大きさ・分割数）のあと、IMAGE_CHUNK 行に、base64を分割して書く。
    復元は export_images.py で行う。kind 例: learner_figure / problem_image / handwritten_solution
    成功したら image_id を返す。失敗しても、アプリは止めない。"""
    try:
        enc = _encode_image(img_bytes)
        if enc is None:
            raise ValueError("too large to encode")
        b64, (w, h), nbytes = enc
        image_id = hashlib.sha1(img_bytes).hexdigest()[:8]
        chunks = [b64[i:i + IMAGE_CHUNK_CHARS] for i in range(0, len(b64), IMAGE_CHUNK_CHARS)]
        log_to_sheet("IMAGE_META", json.dumps({"image_id": image_id, "kind": kind, "label": label, "width": w,
                                               "height": h, "jpeg_bytes": nbytes, "chunks": len(chunks)},
                                              ensure_ascii=False), turn=turn)
        for i, c in enumerate(chunks, 1):
            log_to_sheet("IMAGE_CHUNK", f"{image_id}|{i}/{len(chunks)}|{c}", turn=turn)
        return image_id
    except Exception as e:
        try:
            log_to_sheet("IMAGE_ERROR", json.dumps({"kind": kind, "label": label, "error": f"{type(e).__name__}: {e}"},
                                                   ensure_ascii=False), turn=turn)
        except Exception:
            pass
        return None


# ----------------------------------------------------
# AIが「図のようなもの」を出力したときの目印
# ----------------------------------------------------
_AI_SPEAKERS = ("アキト", "ハルタ", "生成AI")
_ASCII_ART = re.compile(r"[┌┐└┘├┤┬┴┼─│]|\+[-=]{2,}|/\s*\\|\\\s*/")


def detect_ai_figure(content):
    """AIの発言に、図のようなもの（コード・SVG・画像・文字で描いた図）が含まれるかを調べる。種類のリストを返す。"""
    text = content or ""
    kinds = []
    if "```" in text:
        kinds.append("code_block")
    if re.search(r"matplotlib|plt\.|import numpy", text):
        kinds.append("plot_code")
    if re.search(r"<svg|<img|!\[[^\]]*\]\(", text):
        kinds.append("svg_or_image_markup")
    if len([ln for ln in text.splitlines() if _ASCII_ART.search(ln)]) >= 2:
        kinds.append("ascii_figure")
    return kinds


def flag_ai_figure(log_to_sheet, speaker, content, turn="-"):
    """AIの発言に図のようなものがあれば、AI_FIGURE_FLAG 行を残す（本文は、元の発言の行にそのまま残っている）。"""
    try:
        if not str(speaker).startswith(_AI_SPEAKERS):
            return
        kinds = detect_ai_figure(content)
        if kinds:
            log_to_sheet("AI_FIGURE_FLAG", json.dumps({"speaker": str(speaker), "kinds": kinds,
                                                       "excerpt": (content or "")[:300]}, ensure_ascii=False), turn=turn)
    except Exception:
        pass
