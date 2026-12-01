# -*- coding: utf-8 -*-
"""
作図モジュール（数学ゼミ議論シミュレーション用） v3

流れ
  1) 学習者が、道具のない白板に、問題の図を自分で描く（描画を助ける機能は付けない）
  2) 「提出」すると、AIが、図が問題の条件を表しているかを確認する
       - 合っていない  → 直す点を指示して、描き直してもらう
       - 合っている    → その図を、アキトとハルタの議論に渡して、図を使って議論する
  3) 作図の過程（時間・操作）と、提出ごとの確認結果を、スプレッドシートに記録する

図が条件に合っていることを確認してから議論に進むので、議論でつまずいた原因から、
「図が違っていたこと」を除いて考えられる。
"""
import base64
import copy
import hashlib
import io
import json
import os
import re
import time
import uuid
from collections import Counter

import numpy as np
import streamlit as st
from PIL import Image, ImageDraw

try:
    from streamlit_drawable_canvas import st_canvas
    CANVAS_AVAILABLE = True
except Exception:                      # 未インストールでも本体が落ちないようにする
    st_canvas = None
    CANVAS_AVAILABLE = False

# ----------------------------------------------------
# 設定値
# ----------------------------------------------------
ACCEPT_CONFIDENCE = 0.6        # AIの確信度がこれ以上で「合っている」と認める
OVERRIDE_AFTER_ATTEMPTS = 2    # 何回直しても通らないとき、「この図のまま議論に進む」を出す
CANVAS_W, CANVAS_H = 720, 460
SHOW_TOOLBAR = True            # 元に戻す・やり直し・全消去のボタン（白板の「消す」に当たる）
LOG_THUMBNAIL_TO_SHEET = True  # 提出した図の縮小画像を、スプレッドシートにも残す
THUMB_W = 480
SNAPSHOT_DIR = None            # 例: "drawing_logs" にすると、提出した図のPNGをファイルにも保存する
MAX_EVENTS_IN_SUMMARY = 200

KIND_JA = {"line": "線分", "circle": "円", "rect": "四角形", "path": "手描き",
           "polygon": "多角形", "polyline": "折れ線", "ellipse": "楕円"}

LEARNER_DRAWS_INSTRUCTION_A = (
    "\n【重要】この問題は図形問題で、学習者が自分で図を描いて提出します。"
    "議論は、学習者が描いた図が最初のメッセージに添付されてから始まります。"
    "その図に描かれている点・線・長さを使って議論し、あなたが新しく図を描くコードは出さないでください"
    "（学習者が求めた場合を除く）。図の読み取りに自信がないときは、断定せず、学習者に確認してください。"
)
LEARNER_DRAWS_INSTRUCTION_B = (
    "\n【重要】この問題は図形問題で、学習者が自分で図を描いて提出します。"
    "議論は、学習者が描いた図が最初のメッセージに添付されてから始まります。"
    "その図を見ながら議論し、図を描くコードは出さないでください。"
    "図で分からない所があれば、学習者の図について質問してください。"
)

# ----------------------------------------------------
# セッション状態
# ----------------------------------------------------
STATE_DEFAULTS = {
    "learner_draws": False,
    "fig_phase": "discussion",       # "drawing"（作図中）／"discussion"（議論中）
    "fig_attempts": 0,               # 提出した回数
    "fig_attempt_log": [],           # 提出ごとの確認結果
    "fig_last_result": None,         # 直近の確認結果（画面に表示する）
    "fig_accepted_png": None,        # 議論に使う図
    "fig_reading": None,             # 図の読み取り結果
    "fig_status": None,              # accepted / override / unchecked
    "fig_issues_left": [],           # 議論に進んだとき、残っていた指摘
    "fig_accepted_sec": None,        # 作図の開始から議論に進むまでの秒数
    "fig_summary_logged": False,
    "fig_events": [],                # 作図イベント（追加・削除など）
    "draw_started_at": None,
    "draw_last_sig": "[]",
    "draw_last_count": 0,
    "draw_last_activity_at": None,
    "draw_last_objs": [],
    "draw_image": None,
    "draw_session_id": None,
    "draw_debug": {},
}
STATE_KEYS = list(STATE_DEFAULTS)


def init_state():
    for k, v in STATE_DEFAULTS.items():
        if k not in st.session_state:
            st.session_state[k] = copy.deepcopy(v)
    if st.session_state.draw_session_id is None:
        st.session_state.draw_session_id = uuid.uuid4().hex[:8]


def reset_state():
    """セッションの初期化時に呼ぶ。キャンバスも新しいものに切り替える。"""
    ver = st.session_state.get("draw_canvas_version", 0) + 1
    for k in STATE_KEYS:
        if k in st.session_state:
            del st.session_state[k]
    st.session_state["draw_canvas_version"] = ver


# ----------------------------------------------------
# 作図の記録
# ----------------------------------------------------
def _norm_type(o):
    return str(o.get("type", "")).lower()      # Fabric.js のバージョンで大文字小文字が違う


def _kind_counts(objs):
    return dict(Counter(KIND_JA.get(_norm_type(o), _norm_type(o) or "不明") for o in objs))


def _signature(objs):
    rows = []
    for o in objs:
        try:
            rows.append([_norm_type(o),
                         int(round(float(o.get("left", 0) or 0))), int(round(float(o.get("top", 0) or 0))),
                         int(round(float(o.get("width", 0) or 0))), int(round(float(o.get("height", 0) or 0))),
                         len(o.get("path", []) or o.get("points", []) or [])])
        except Exception:
            rows.append([_norm_type(o)])
    return hashlib.md5(json.dumps(rows).encode()).hexdigest() if rows else "[]"


def track(res):
    """st_canvas の戻り値から、作図イベント（追加・削除・変更）を記録する。"""
    s = st.session_state
    now = time.time()
    if s.draw_started_at is None:
        s.draw_started_at = now
        s.draw_last_activity_at = now
    if res is None or getattr(res, "json_data", None) is None:
        s.draw_debug = {**s.draw_debug, "canvas_json_received": False}
        return
    objs = res.json_data.get("objects", []) or []
    s.draw_last_objs = objs
    has_img = getattr(res, "image_data", None) is not None
    if has_img:
        s.draw_image = res.image_data
    s.draw_debug = {**s.draw_debug, "canvas_json_received": True, "image_data_received": has_img}
    sig = _signature(objs)
    if sig == s.draw_last_sig:
        return
    n = len(objs)
    if n > s.draw_last_count:
        action = "add"
    elif n < s.draw_last_count:
        action = "clear" if n == 0 else "remove"
    else:
        action = "modify"
    s.fig_events.append({"t": round(now - s.draw_started_at, 1), "action": action, "n": n,
                         "kinds": _kind_counts(objs)})
    s.draw_last_sig = sig
    s.draw_last_count = n
    s.draw_last_activity_at = now


def compute_metrics(now=None):
    s = st.session_state
    now = now or time.time()
    t0 = s.draw_started_at or now
    ev = s.fig_events
    adds = [e for e in ev if e["action"] == "add"]
    removed = len([e for e in ev if e["action"] in ("remove", "clear")])
    times = [e["t"] for e in ev]
    gaps = [b - a for a, b in zip([0.0] + times[:-1], times)]
    idle = now - (s.draw_last_activity_at or t0)
    return {
        "elapsed_sec": round(now - t0, 1),
        "time_to_first_stroke_sec": adds[0]["t"] if adds else None,
        "n_strokes": s.draw_last_count,
        "n_removed_total": removed,
        "longest_pause_sec": round(max(gaps + [idle]), 1),
        "idle_sec": round(idle, 1),
        "n_attempts": s.fig_attempts,
    }


# ----------------------------------------------------
# 図の画像（キャンバスの画像が取れないときは、図形データから描き直す）
# ----------------------------------------------------
def _to_png_bytes(img):
    if img.mode == "RGBA":
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img, mask=img.split()[3])
        img = bg
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _f(o, key, default=0.0):
    try:
        v = o.get(key, default)
        return float(default if v is None else v)
    except Exception:
        return float(default)


def render_from_json(objs, w=CANVAS_W, h=CANVAS_H):
    """キャンバスのJSONから、図を近似的に描き直す（手描き・線分・円・四角形）。"""
    img = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(img)
    color = (30, 77, 64)
    for o in objs:
        try:
            t = _norm_type(o)
            left, top = _f(o, "left"), _f(o, "top")
            sx, sy = _f(o, "scaleX", 1.0) or 1.0, _f(o, "scaleY", 1.0) or 1.0
            sw = max(1, int(round(_f(o, "strokeWidth", 3.0))))
            if t == "line":
                bw, bh = _f(o, "width") * sx, _f(o, "height") * sy
                dx, dy = _f(o, "x2") - _f(o, "x1"), _f(o, "y2") - _f(o, "y1")
                p1, p2 = ((left, top), (left + bw, top + bh)) if dx * dy >= 0 else ((left + bw, top), (left, top + bh))
                d.line([p1, p2], fill=color, width=sw)
            elif t in ("circle", "ellipse"):
                rx = (_f(o, "radius") or _f(o, "rx") or _f(o, "width") / 2) * sx
                ry = (_f(o, "radius") or _f(o, "ry") or _f(o, "height") / 2) * sy
                cx, cy = (left, top) if o.get("originX") == "center" else (left + rx, top + ry)
                d.ellipse([cx - rx, cy - ry, cx + rx, cy + ry], outline=color, width=sw)
            elif t == "rect":
                d.rectangle([left, top, left + _f(o, "width") * sx, top + _f(o, "height") * sy], outline=color, width=sw)
            elif t in ("path", "polyline", "polygon"):
                pts = []
                if t == "path":
                    for cmd in o.get("path", []):
                        nums = [float(x) for x in cmd[1:] if isinstance(x, (int, float))]
                        if len(nums) >= 2:
                            pts.append((nums[-2], nums[-1]))
                else:
                    pts = [(float(p["x"]), float(p["y"])) for p in o.get("points", [])]
                if pts:
                    mx, my = min(p[0] for p in pts), min(p[1] for p in pts)
                    pts = [(left + (x - mx) * sx, top + (y - my) * sy) for x, y in pts]
                    if len(pts) == 1:
                        d.ellipse([pts[0][0] - sw, pts[0][1] - sw, pts[0][0] + sw, pts[0][1] + sw], fill=color)
                    else:
                        d.line(pts + ([pts[0]] if t == "polygon" else []), fill=color, width=sw)
        except Exception:
            continue
    return img


def snapshot_png():
    """提出する図のPNG（バイト列）。何も描かれていなければNone。"""
    s = st.session_state
    objs = s.draw_last_objs
    if not objs:
        return None
    if s.draw_image is not None:
        try:
            a = np.asarray(s.draw_image)
            if a.ndim == 3 and a[..., :3].min() < 240:      # 何か描かれている画像なら、そのまま使う
                return _to_png_bytes(Image.fromarray(a.astype("uint8")))
        except Exception:
            pass
    return _to_png_bytes(render_from_json(objs))


def _data_url(png):
    return "data:image/png;base64," + base64.b64encode(png).decode()


def _thumb_b64(png):
    img = Image.open(io.BytesIO(png)).convert("RGB")
    w = min(THUMB_W, img.width)
    img = img.resize((w, int(img.height * w / img.width)))
    for q in (60, 45, 30):
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=q)
        b64 = base64.b64encode(buf.getvalue()).decode()
        if len(b64) < 45000:                                  # スプレッドシートの1セルは約5万字まで
            return b64
    return ""


# ----------------------------------------------------
# AIによる図の確認
# ----------------------------------------------------
JUDGE_SYSTEM = """あなたは、高校数学の図形問題で、学習者が手で描いた図を確認する担当です。
問題（文または画像）と、学習者が白板に手で描いた図の画像が与えられます。
図が「問題の条件を表しているか」だけを確認し、次のJSONだけを出力してください。前置きや説明は書かないでください。

{
  "verdict": "ok | needs_fix | unclear のどれか1つ",
  "confidence": 0.0〜1.0,
  "reading": {
    "points": ["図に書かれている点の名前"],
    "segments": ["図に描かれている線分（例: AB, BC）"],
    "circles": ["図に描かれている円と、その位置関係（例: 三角形ABCの内接円）"],
    "labels": ["書き込まれている長さや角度（例: AB=5）"],
    "relations": ["図から読み取れる位置関係（例: 点Dは辺AB上）"]
  },
  "issues": [
    {"type": "missing_point_label | missing_length_or_angle | missing_element | wrong_position | wrong_shape | unclear_handwriting | other",
     "condition": "問題文のどの条件に関することか",
     "instruction": "学習者への指示（日本語、1文）。例：「AB=5を、辺ABのそばに書き込んでください」"}
  ]
}

判定の基準:
- ok: 問題文にある点・線・円・長さ・角度・位置関係が、すべて図に表されていて、図の形が条件と大きく矛盾しない。縮尺は正確でなくてよい。
- needs_fix: 条件が足りない、または条件と矛盾している。issues に、直す点を具体的に書く。
- unclear: 手書きが読み取れず、判定できない。issues に unclear_handwriting を入れる。
注意:
- 図が条件を表しているかだけを見ます。問題の答えや解き方、求める長さや角度の値は、どの項目にも書かないでください。
- issues の instruction は、図の直し方の指示だけにして、解法のヒントにならないようにしてください。
- 図に必要なのは、問題文に明示された要素だけです。解くために後で必要になる補助線などは、求めないでください。
- 確信がないときは、confidence を下げ、断定しないでください。"""

ISSUE_TYPES = {"missing_point_label", "missing_length_or_angle", "missing_element", "wrong_position",
               "wrong_shape", "unclear_handwriting", "other"}


def _parse_json(text):
    if not text:
        return None
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except Exception:
        return None


def judge_figure(client, model, png):
    """図が問題の条件を表しているかを、AIに確認させる。"""
    s = st.session_state
    content = [{"type": "text", "text": f"【問題】\n{s.problem_text}"}]
    if s.get("has_image") and s.get("image_content"):
        content.append({"type": "text", "text": "（問題は次の画像です）"})
        content.append(s.image_content)
    content.append({"type": "text", "text": "次の画像が、学習者が手で描いた図です。"})
    content.append({"type": "image_url", "image_url": {"url": _data_url(png)}})
    try:
        resp = client.chat.completions.create(
            model=model,
            messages=[{"role": "system", "content": JUDGE_SYSTEM}, {"role": "user", "content": content}],
            max_completion_tokens=1500,
        )
        d = _parse_json(resp.choices[0].message.content)
        if not d or d.get("verdict") not in ("ok", "needs_fix", "unclear"):
            return {"verdict": "error", "_reason": "unparsable_response", "issues": [], "reading": {}, "confidence": 0.0}
        issues = []
        for it in d.get("issues") or []:
            if isinstance(it, dict) and it.get("instruction"):
                t = it.get("type") if it.get("type") in ISSUE_TYPES else "other"
                issues.append({"type": t, "condition": str(it.get("condition", "")), "instruction": str(it["instruction"])})
        try:
            conf = float(d.get("confidence", 0.0))
        except Exception:
            conf = 0.0
        out = {"verdict": d["verdict"], "confidence": conf, "issues": issues,
               "reading": d.get("reading") if isinstance(d.get("reading"), dict) else {}, "_source": "llm"}
        u = getattr(resp, "usage", None)
        if u:
            out["_usage"] = {"prompt_tokens": getattr(u, "prompt_tokens", 0),
                             "completion_tokens": getattr(u, "completion_tokens", 0),
                             "total_tokens": getattr(u, "total_tokens", 0)}
        return out
    except Exception as e:
        return {"verdict": "error", "_reason": f"api_error: {type(e).__name__}: {e}",
                "issues": [], "reading": {}, "confidence": 0.0}


def is_accepted(result):
    return (result.get("verdict") == "ok" and result.get("confidence", 0) >= ACCEPT_CONFIDENCE
            and not result.get("issues"))


def reading_to_text(reading):
    names = {"points": "点", "segments": "線分", "circles": "円", "labels": "書き込まれた長さ・角", "relations": "位置関係"}
    lines = []
    for k, label in names.items():
        v = (reading or {}).get(k)
        if v:
            lines.append(f"  - {label}: " + "、".join(str(x) for x in v))
    return "\n".join(lines) if lines else "  （読み取り結果なし）"


def _issues_text(issues):
    return "；".join(i["instruction"] for i in issues) if issues else ""


# ----------------------------------------------------
# 図を、アキトとハルタの議論に渡す
# ----------------------------------------------------
def attach_figure_to_messages():
    """最初のメッセージ（問題）に、学習者が描いた図と、その読み取り結果を足す。"""
    s = st.session_state
    status = s.fig_status
    if status == "accepted":
        status_text = "問題の条件に合っていることを、システムが確認済みです。"
    elif status == "override":
        left = _issues_text(s.fig_issues_left)
        status_text = ("システムの確認では、次の点が条件と合っていない可能性が残っています"
                       "（学習者の判断で、この図で議論に進みます）: " + (left or "（詳細なし）")
                       + "。議論の中で、その点を図で確かめるよう促してください。")
    else:
        status_text = "システムでは、図が条件に合っているかを確認できませんでした。"
    note = ("\n\n【学習者が描いた図】\n学習者が手で描いた図が、次の画像として添付されています。"
            "この図を使って議論してください。\n"
            f"- 図の確認: {status_text}\n- 図の読み取り（システムによる）:\n{reading_to_text(s.fig_reading)}")
    img = {"type": "image_url", "image_url": {"url": _data_url(s.fig_accepted_png)}}
    for msgs in (s.messages_A, s.messages_B):
        first = msgs[1]
        c = first["content"]
        if isinstance(c, list):
            new = [dict(x) for x in c]
            for x in new:
                if x.get("type") == "text":
                    x["text"] = x["text"] + note
                    break
            new.append(img)
        else:
            new = [{"type": "text", "text": c + note}, img]
        msgs[1] = {"role": first["role"], "content": new}


def _log_attempt(log_to_sheet, attempt, result, png, m, accepted):
    s = st.session_state
    info = {"attempt": attempt, "verdict": result.get("verdict"), "confidence": result.get("confidence"),
            "accepted": accepted, "issues": result.get("issues"), "reading": result.get("reading"),
            "source": result.get("_source", "error"), "reason": result.get("_reason"), "metrics": m}
    s.fig_attempt_log.append({"attempt": attempt, "verdict": result.get("verdict"), "accepted": accepted,
                              "issue_types": [i["type"] for i in result.get("issues", [])],
                              "t": m["elapsed_sec"]})
    log_to_sheet("DRAWING_JUDGE", json.dumps(info, ensure_ascii=False), usage=result.get("_usage"),
                 turn=s.get("current_turn", "-"))
    if LOG_THUMBNAIL_TO_SHEET:
        b64 = _thumb_b64(png)
        if b64:
            log_to_sheet("DRAWING_IMAGE", f"attempt={attempt};jpeg_base64={b64}", turn=s.get("current_turn", "-"))
    if SNAPSHOT_DIR:
        try:
            os.makedirs(SNAPSHOT_DIR, exist_ok=True)
            with open(os.path.join(SNAPSHOT_DIR, f"{s.draw_session_id}_attempt{attempt}.png"), "wb") as f:
                f.write(png)
        except Exception:
            pass


def accept_figure(png, result, status, log_to_sheet):
    """図を確定して、議論の段階に進む。"""
    s = st.session_state
    m = compute_metrics()
    s.fig_accepted_png = png
    s.fig_reading = result.get("reading") or {}
    s.fig_status = status
    s.fig_issues_left = [] if status == "accepted" else (result.get("issues") or [])
    s.fig_accepted_sec = m["elapsed_sec"]
    s.fig_phase = "discussion"
    attach_figure_to_messages()
    label = {"accepted": f"図を提出しました（{s.fig_attempts}回目で、条件に合っていると確認）",
             "override": f"図を提出しました（{s.fig_attempts}回目。指摘が残ったまま、この図で議論に進みます）",
             "unchecked": "図を提出しました（システムでは確認できないまま、議論に進みます）"}[status]
    s.discussion_log.append({"role": "user", "speaker": "学習者（作図）", "content": f"✏️ {label}",
                             "usage": None, "image_png": png})
    log_to_sheet("DRAWING_ACCEPTED",
                 json.dumps({"status": status, "attempts": s.fig_attempts, "reading": s.fig_reading,
                             "issues_left": s.fig_issues_left, "metrics": m}, ensure_ascii=False),
                 turn=s.get("current_turn", "-"))
    st.rerun()


def log_summary_once(log_to_sheet):
    """作図の全体の記録を、スプレッドシートに1回だけ書き出す（議論終了時・初期化時に呼ぶ）。"""
    s = st.session_state
    if s.get("fig_summary_logged") or not s.get("learner_draws"):
        return
    if not (s.get("fig_events") or s.get("fig_attempt_log")):
        return
    ev = s.fig_events
    truncated = len(ev) > MAX_EVENTS_IN_SUMMARY
    if truncated:
        half = MAX_EVENTS_IN_SUMMARY // 2
        ev = ev[:half] + ev[-half:]
    m = compute_metrics()
    s.fig_summary_logged = True
    log_to_sheet("DRAWING_SUMMARY",
                 json.dumps({"session": s.draw_session_id, "status": s.fig_status, "attempts": s.fig_attempts,
                             "accepted_sec": s.fig_accepted_sec, "final_metrics": m,
                             "attempt_log": s.fig_attempt_log, "events": ev, "events_truncated": truncated},
                            ensure_ascii=False), turn=s.get("current_turn", "-"))


# ----------------------------------------------------
# 画面
# ----------------------------------------------------
def _feedback(result):
    v = result.get("verdict")
    if v == "error":
        st.error("図の確認に失敗しました（通信など）。もう一度「提出する」を押してください。")
        return
    if v == "unclear" or (v == "ok" and result.get("confidence", 0) < ACCEPT_CONFIDENCE):
        st.warning("図が読み取りにくく、確認できませんでした。点の名前や長さを、大きくはっきり書いて、もう一度提出してください。")
    else:
        st.warning("図を、次のように直して、もう一度提出してください。")
    for it in result.get("issues", []):
        st.markdown(f"- {it['instruction']}")


def render_drawing_phase(client, model, log_to_sheet):
    """作図の段階：白板に図を描いて提出する。合っていれば議論の段階に進む。"""
    init_state()
    s = st.session_state
    st.subheader("✏️ まず、問題の図を描いてください")
    if not CANVAS_AVAILABLE:
        st.error("streamlit-drawable-canvas が見つかりません。インストールしてください。")
        return
    st.caption("白板です。問題の条件を、自分の手で図にしてください。点の名前や、分かっている長さ・角も書き込みます。"
               "描けたら「提出する」を押すと、図が問題の条件に合っているかを確認します。")
    res = st_canvas(
        fill_color="rgba(0, 0, 0, 0)",
        stroke_width=3,
        stroke_color="#1E4D40",
        background_color="#FFFFFF",
        height=CANVAS_H, width=CANVAS_W,
        drawing_mode="freedraw",
        update_streamlit=True,
        display_toolbar=SHOW_TOOLBAR,
        key=f"learner_canvas_{s.get('draw_canvas_version', 0)}",
    )
    track(res)

    if st.button("📤 図を提出する", type="primary", key="fig_submit"):
        png = snapshot_png()
        if png is None:
            st.warning("まだ何も描かれていません。")
        else:
            with st.spinner("図を確認しています…"):
                s.fig_attempts += 1
                m = compute_metrics()
                result = judge_figure(client, model, png)
            accepted = is_accepted(result)
            _log_attempt(log_to_sheet, s.fig_attempts, result, png, m, accepted)
            s.fig_last_result = result
            if accepted:
                accept_figure(png, result, "accepted", log_to_sheet)

    last = s.fig_last_result
    if last:
        _feedback(last)
        errored = last.get("verdict") == "error"
        if errored or s.fig_attempts >= OVERRIDE_AFTER_ATTEMPTS:
            msg = ("図を確認できませんでした。確認なしで、この図で議論に進むこともできます。" if errored else
                   "指摘に納得できない場合や、描き直しが難しい場合は、この図のまま議論に進めます。")
            st.caption(msg)
            if st.button("この図のまま議論に進む", key="fig_override"):
                png = snapshot_png()
                if png is not None:
                    accept_figure(png, last, "unchecked" if errored else "override", log_to_sheet)

    with st.expander("🔧 作図の状態（うまく動かないとき確認）"):
        st.json({"キャンバスの図形データ": s.draw_debug.get("canvas_json_received"),
                 "キャンバスの画像データ": s.draw_debug.get("image_data_received"),
                 "ストローク数": s.draw_last_count, "記録した作図イベント数": len(s.fig_events),
                 "提出回数": s.fig_attempts,
                 "直近の確認結果": {k: last.get(k) for k in ("verdict", "confidence", "_source", "_reason")} if last else None,
                 "セッションID": s.draw_session_id})


def render_sidebar_figure():
    """議論中に、学習者が描いた図をサイドバーに表示する。"""
    s = st.session_state
    png = s.get("fig_accepted_png")
    if not png:
        return
    st.caption("✏️ あなたが描いた図")
    st.image(png)
    if s.get("fig_status") == "override":
        st.caption("※ 指摘が残ったまま議論に進んだ図です")
