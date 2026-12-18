# -*- coding: utf-8 -*-
"""
作図モジュール（数学ゼミ議論シミュレーション用） v4

流れ
  1) 図形問題では、必ず最初に、学習者が自分で図を用意する
        （白板に描く／手描きの図の写真をアップロード／カメラで撮る）
  2) 提出された図は、どんなに間違っていても、まずそれで議論を始める
        （システムは、図を読み取って、アキトとハルタに伝えるだけで、図は止めない）
  3) 議論の中で、その図では明らかに答えが出ないと分かったら、
        アキトまたはハルタが、学習者に図の描き直しを提案する
        → 学習者が「描き直す」を選ぶと、新しい図で議論を続ける
  4) エージェントは、図を描かない（コードも出さない）

作図の過程（時間・操作）、提出した図の読み取り結果、描き直しの提案と応答を、
スプレッドシートに記録する。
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

import experiment_log as ex   # 画像のログ（log_image）に使う
from PIL import Image, ImageDraw, ImageOps

try:
    from streamlit_drawable_canvas import st_canvas
    CANVAS_AVAILABLE = True
except Exception:                      # 未インストールでも本体が落ちないようにする
    st_canvas = None
    CANVAS_AVAILABLE = False

# ----------------------------------------------------
# 設定値
# ----------------------------------------------------
CANVAS_W, CANVAS_H = 720, 460
SHOW_TOOLBAR = True            # 元に戻す・やり直し・全消去（白板の「消す」に当たる）
PHOTO_MAX_SIDE = 1024          # 写真は、長い辺をこの長さに縮める（APIの費用と待ち時間を抑える）
LOG_THUMBNAIL_TO_SHEET = True  # 提出した図を、スプレッドシートにも画像として残す（見やすい大きさで、複数行に分けて）
THUMB_W = 480
SNAPSHOT_DIR = None            # 例: "drawing_logs" にすると、提出した図をファイルにも保存する
MAX_EVENTS_IN_SUMMARY = 200
REDRAW_MARKER = "【図の描き直しを提案】"

KIND_JA = {"line": "線分", "circle": "円", "rect": "四角形", "path": "手描き",
           "polygon": "多角形", "polyline": "折れ線", "ellipse": "楕円"}
INPUT_MODES = ["白板に描く", "写真をアップロード", "カメラで撮る"]
SOURCE_OF = {"白板に描く": "whiteboard", "写真をアップロード": "photo_upload", "カメラで撮る": "photo_camera"}

# 図形問題のとき、アキト／ハルタの最初のプロンプトに足す文
FIGURE_INSTRUCTION_A = (
    "\n【重要】この問題は図形問題です。学習者が先に図を描いて（または写真で）提出し、その図が最初のメッセージに添付されます。"
    "議論は、その図を使って始めてください。図は学習者の手描きで、不正確なことがあります。"
    "図が間違っていても、まずはその図で議論を始めてください。あなたが図を描いたり、図を描くコードを出したりしてはいけません。"
    "\n議論を進める中で、図が問題の条件と食い違っている、または必要な条件が欠けているために、"
    "この図からは答えが出せないことが明らかになったら、議論を止めて、学習者に図の描き直しを提案してください。"
    "何がどう足りない（違う）のかを言葉で伝え、その発言の最後に『" + REDRAW_MARKER + "』という1行を付けてください。"
    "同じ図について、提案は1回だけにしてください。まだ答えが出せる見込みがあるうちは、提案しないでください。"
    "学習者が図を描き直したら、新しい図を使って議論を続けてください。"
)
FIGURE_INSTRUCTION_B = (
    "\n【重要】この問題は図形問題です。学習者が先に図を描いて（または写真で）提出し、その図が最初のメッセージに添付されます。"
    "その図を見ながら議論してください。図が間違っていても、まずはその図で議論を始めます。図を描くコードは出さないでください。"
    "図で分からない所があれば、学習者の図について質問してください。"
    "議論の中で、この図からは答えが出せないと気づいたら、アキトと相談するように、学習者に図の描き直しを提案し、"
    "その発言の最後に『" + REDRAW_MARKER + "』という1行を付けてください（同じ図について、提案は1回だけ）。"
)

# ----------------------------------------------------
# セッション状態
# ----------------------------------------------------
STATE_DEFAULTS = {
    "learner_draws": False,          # 図形問題で、学習者が図を描くモードか
    "fig_phase": "discussion",       # "drawing"（図の用意中）／"discussion"（議論中）
    "fig_attempts": 0,               # 図を提出した回数（描き直しを含む）
    "fig_accepted_img": None,        # 議論に使っている図（画像のバイト列）
    "fig_accepted_mime": "image/png",
    "fig_source": None,              # whiteboard / photo_upload / photo_camera
    "fig_reading": None,             # 図の読み取り結果
    "fig_check": None,               # 図の確認結果（議論には影響しない）
    "fig_first_orig": {},            # 図を添える前の、最初のメッセージ
    "fig_redraw_suggested": False,   # エージェントが描き直しを提案中か
    "fig_suggest_count": 0,
    "fig_redraw_count": 0,
    "fig_redraw_declined": 0,
    "fig_attempt_log": [],
    "fig_summary_logged": False,
    "fig_events": [],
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


def _reset_canvas_tracking():
    s = st.session_state
    s.draw_last_sig = "[]"
    s.draw_last_count = 0
    s.draw_last_objs = []
    s.draw_image = None
    s.draw_started_at = None
    s.draw_last_activity_at = None


# ----------------------------------------------------
# 作図の記録（白板）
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
    s.fig_events.append({"attempt": s.fig_attempts + 1, "t": round(now - s.draw_started_at, 1),
                         "action": action, "n": n, "kinds": _kind_counts(objs)})
    s.draw_last_sig = sig
    s.draw_last_count = n
    s.draw_last_activity_at = now


def compute_metrics(now=None):
    """いま用意している図（白板）についての指標。"""
    s = st.session_state
    now = now or time.time()
    t0 = s.draw_started_at or now
    ev = [e for e in s.fig_events if e.get("attempt") == s.fig_attempts + 1]
    adds = [e for e in ev if e["action"] == "add"]
    removed = len([e for e in ev if e["action"] in ("remove", "clear")])
    times = [e["t"] for e in ev]
    gaps = [b - a for a, b in zip([0.0] + times[:-1], times)]
    idle = now - (s.draw_last_activity_at or t0)
    return {
        "attempt": s.fig_attempts + 1,
        "elapsed_sec": round(now - t0, 1),
        "time_to_first_stroke_sec": adds[0]["t"] if adds else None,
        "n_strokes": s.draw_last_count,
        "n_removed": removed,
        "longest_pause_sec": round(max(gaps + [idle]), 1),
    }


# ----------------------------------------------------
# 図の画像（白板・写真）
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
    """キャンバスのJSONから、図を近似的に描き直す（画像データが取れないときの代わり）。"""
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


def snapshot_image():
    """白板の図。(画像のバイト列, MIME) を返す。何も描かれていなければNone。"""
    s = st.session_state
    objs = s.draw_last_objs
    if not objs:
        return None
    if s.draw_image is not None:
        try:
            a = np.asarray(s.draw_image)
            if a.ndim == 3 and a[..., :3].min() < 240:      # 何か描かれている画像なら、そのまま使う
                return _to_png_bytes(Image.fromarray(a.astype("uint8"))), "image/png"
        except Exception:
            pass
    return _to_png_bytes(render_from_json(objs)), "image/png"


def normalize_photo(file_bytes):
    """写真を、向きを直して、縮小して、JPEGにする。(バイト列, MIME) を返す。"""
    img = Image.open(io.BytesIO(file_bytes))
    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img, mask=img.split()[3])
        img = bg
    else:
        img = img.convert("RGB")
    scale = PHOTO_MAX_SIDE / max(img.size)
    if scale < 1:
        img = img.resize((int(img.width * scale), int(img.height * scale)))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=88)
    return buf.getvalue(), "image/jpeg"


def _data_url(img_bytes, mime):
    return f"data:{mime};base64," + base64.b64encode(img_bytes).decode()


def _thumb_b64(img_bytes):
    img = Image.open(io.BytesIO(img_bytes)).convert("RGB")
    w = min(THUMB_W, img.width)
    img = img.resize((w, max(1, int(img.height * w / img.width))))
    for q in (60, 45, 30):
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=q)
        b64 = base64.b64encode(buf.getvalue()).decode()
        if len(b64) < 45000:                                  # スプレッドシートの1セルは約5万字まで
            return b64
    return ""


# ----------------------------------------------------
# AIによる図の読み取り（議論を止めない。エージェントへの情報と、記録のため）
# ----------------------------------------------------
READ_SYSTEM = """あなたは、高校数学の図形問題で、学習者が用意した図（手で描いた図、または手描きの図の写真）を読み取る担当です。
問題（文または画像）と、学習者の図の画像が与えられます。
図に何が表されているかを読み取り、問題の条件と比べて、次のJSONだけを出力してください。前置きや説明は書かないでください。

{
  "verdict": "ok | needs_fix | unclear のどれか1つ",
  "confidence": 0.0〜1.0,
  "solvable_from_figure": "yes | no | unsure のどれか1つ",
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
     "note": "何が足りない、または違うか（日本語、1文）"}
  ]
}

判定の基準:
- verdict: ok = 問題文にある点・線・円・長さ・角度・位置関係がすべて図に表され、形が条件と大きく矛盾しない。縮尺は正確でなくてよい。
           needs_fix = 条件が足りない、または条件と矛盾している。 unclear = 手書きや写真が読み取れず、判定できない。
- solvable_from_figure: この図と問題文があれば、答えを求めるのに必要な条件がそろい、矛盾もないか。
           yes = そろっている。 no = 条件の不足や矛盾のために、答えを求めることが明らかにできない。 unsure = 判断できない。
注意:
- 問題の答えや解き方、求める長さや角度の値は、どの項目にも書かないでください。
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


def read_figure(client, model, img_bytes, mime):
    """図を読み取る。失敗しても、議論は止めない（verdict="error" を返す）。"""
    s = st.session_state
    content = [{"type": "text", "text": f"【問題】\n{s.problem_text}"}]
    if s.get("has_image") and s.get("image_content"):
        content.append({"type": "text", "text": "（問題は次の画像です）"})
        content.append(s.image_content)
    content.append({"type": "text", "text": "次の画像が、学習者が用意した図です。"})
    content.append({"type": "image_url", "image_url": {"url": _data_url(img_bytes, mime)}})
    err = {"verdict": "error", "confidence": 0.0, "solvable_from_figure": "unsure", "issues": [], "reading": {}}
    try:
        resp = client.chat.completions.create(
            model=model,
            messages=[{"role": "system", "content": READ_SYSTEM}, {"role": "user", "content": content}],
            max_completion_tokens=1500,
        )
        d = _parse_json(resp.choices[0].message.content)
        if not d or d.get("verdict") not in ("ok", "needs_fix", "unclear"):
            return {**err, "_reason": "unparsable_response"}
        issues = []
        for it in d.get("issues") or []:
            if isinstance(it, dict) and (it.get("note") or it.get("instruction")):
                t = it.get("type") if it.get("type") in ISSUE_TYPES else "other"
                issues.append({"type": t, "condition": str(it.get("condition", "")),
                               "note": str(it.get("note") or it.get("instruction"))})
        try:
            conf = float(d.get("confidence", 0.0))
        except Exception:
            conf = 0.0
        sol = d.get("solvable_from_figure") if d.get("solvable_from_figure") in ("yes", "no", "unsure") else "unsure"
        out = {"verdict": d["verdict"], "confidence": conf, "solvable_from_figure": sol, "issues": issues,
               "reading": d.get("reading") if isinstance(d.get("reading"), dict) else {}, "_source": "llm"}
        u = getattr(resp, "usage", None)
        if u:
            out["_usage"] = {"prompt_tokens": getattr(u, "prompt_tokens", 0),
                             "completion_tokens": getattr(u, "completion_tokens", 0),
                             "total_tokens": getattr(u, "total_tokens", 0)}
        return out
    except Exception as e:
        return {**err, "_reason": f"api_error: {type(e).__name__}: {e}"}


def reading_to_text(reading):
    names = {"points": "点", "segments": "線分", "circles": "円", "labels": "書き込まれた長さ・角", "relations": "位置関係"}
    lines = []
    for k, label in names.items():
        v = (reading or {}).get(k)
        if v:
            lines.append(f"  - {label}: " + "、".join(str(x) for x in v))
    return "\n".join(lines) if lines else "  （読み取り結果なし）"


def _check_text(r):
    r = r or {}
    v = r.get("verdict")
    if v in (None, "error"):
        return "システムでは、図を確認できませんでした。"
    if v == "unclear":
        return "手書きや写真が読み取りにくく、条件と合っているかを確認できませんでした。"
    notes = "；".join(i["note"] for i in r.get("issues", []))
    parts = ["問題の条件を表した図に見えます。" if v == "ok" else
             "問題の条件と合っていない点があるかもしれません: " + (notes or "（詳細なし）")]
    if r.get("solvable_from_figure") == "no":
        parts.append("この図と問題文だけでは、答えを求められない可能性が高いです。まずはこの図で議論を始め、"
                     "明らかに無理だと分かった時点で、学習者に図の描き直しを提案してください。")
    return " ".join(parts)


# ----------------------------------------------------
# 図を、アキトとハルタの議論に渡す
# ----------------------------------------------------
def attach_figure_to_messages():
    """最初のメッセージ（問題）に、学習者の図と、その読み取り結果を添える（描き直しのときは差し替える）。"""
    s = st.session_state
    if not s.fig_first_orig:
        s.fig_first_orig = {"A": copy.deepcopy(s.messages_A[1]["content"]),
                            "B": copy.deepcopy(s.messages_B[1]["content"])}
    note = ("\n\n【学習者が描いた図】\n学習者が用意した図（手描きまたは手描きの図の写真）が、次の画像として添付されています。"
            "図が不正確でも、まずはこの図を使って議論してください。\n"
            f"- 図の読み取り（システムによる）:\n{reading_to_text(s.fig_reading)}\n"
            f"- システムの確認: {_check_text(s.fig_check)}")
    img = {"type": "image_url", "image_url": {"url": _data_url(s.fig_accepted_img, s.fig_accepted_mime)}}
    for key, msgs in (("A", s.messages_A), ("B", s.messages_B)):
        orig = copy.deepcopy(s.fig_first_orig[key])
        if isinstance(orig, list):
            new = [dict(x) for x in orig]
            for x in new:
                if x.get("type") == "text":
                    x["text"] = x["text"] + note
                    break
            new.append(img)
        else:
            new = [{"type": "text", "text": orig + note}, img]
        msgs[1] = {"role": msgs[1]["role"], "content": new}


SOURCE_JA = {"whiteboard": "白板", "photo_upload": "写真", "photo_camera": "カメラ"}


def register_submission(img, source, result, log_to_sheet):
    """図の提出を、状態とログに記録する（提案システムと、単一解答システムで共通）。描き直しなら True を返す。"""
    s = st.session_state
    img_bytes, mime = img
    m = compute_metrics() if source == "whiteboard" else {"attempt": s.fig_attempts + 1}
    s.fig_attempts += 1
    s.fig_accepted_img, s.fig_accepted_mime = img_bytes, mime
    s.fig_source = source
    s.fig_check = result
    s.fig_reading = result.get("reading") or {}
    s.fig_phase = "discussion"
    s.fig_redraw_suggested = False
    redraw = s.fig_attempts > 1
    s.fig_attempt_log.append({"attempt": s.fig_attempts, "source": source, "verdict": result.get("verdict"),
                              "solvable": result.get("solvable_from_figure"),
                              "issue_types": [i["type"] for i in result.get("issues", [])]})
    log_to_sheet("DRAWING_SUBMIT",
                 json.dumps({"attempt": s.fig_attempts, "source": source, "redraw": redraw,
                             "figure_check": {k: v for k, v in result.items() if k != "_usage"},
                             "metrics": m}, ensure_ascii=False),
                 usage=result.get("_usage"), turn=s.get("current_turn", "-"))
    if LOG_THUMBNAIL_TO_SHEET:      # 提出した図を、画像として残す（IMAGE_META／IMAGE_CHUNK。復元は export_images.py）
        ex.log_image(log_to_sheet, "learner_figure", img_bytes,
                     label=f"attempt={s.fig_attempts};source={source}", turn=s.get("current_turn", "-"))
    if SNAPSHOT_DIR:
        try:
            os.makedirs(SNAPSHOT_DIR, exist_ok=True)
            ext = "png" if mime == "image/png" else "jpg"
            with open(os.path.join(SNAPSHOT_DIR, f"{s.draw_session_id}_attempt{s.fig_attempts}.{ext}"), "wb") as f:
                f.write(img_bytes)
        except Exception:
            pass
    return redraw


def figure_log_entry(img_bytes, source, redraw):
    """議論ログ（画面表示用）に入れる、図の提出の1件。"""
    label = "図を描き直しました" if redraw else "図を提出しました"
    return {"role": "user", "speaker": "学習者（作図）", "content": f"✏️ {label}（{SOURCE_JA[source]}）",
            "usage": None, "figure_image": img_bytes}


def submit_figure(img, source, result, log_to_sheet):
    """図を提出して、議論の段階に進む（図が間違っていても止めない）。"""
    s = st.session_state
    redraw = register_submission(img, source, result, log_to_sheet)
    attach_figure_to_messages()
    if redraw:
        notice = ("【学習者が図を描き直しました】最初のメッセージの図を、新しい図に差し替えました。"
                  "新しい図を使って、議論を続けてください。")
        s.messages_A.append({"role": "user", "content": notice})
        s.messages_B.append({"role": "user", "content": notice})
    s.discussion_log.append(figure_log_entry(img[0], source, redraw))
    st.rerun()


def start_redraw():
    """図の用意の段階に戻る（描き直し）。"""
    s = st.session_state
    s.fig_phase = "drawing"
    s.fig_redraw_suggested = False
    s.fig_redraw_count += 1
    _reset_canvas_tracking()
    st.rerun()


def check_redraw_suggestion(text, log_to_sheet):
    """エージェントの発言に、描き直しの提案があれば、画面に提案を出す。"""
    s = st.session_state
    if not (s.get("learner_draws") and s.get("fig_phase") == "discussion" and REDRAW_MARKER in (text or "")):
        return
    s.fig_redraw_suggested = True
    s.fig_suggest_count += 1
    log_to_sheet("DRAWING_REDRAW_SUGGESTED",
                 json.dumps({"attempt": s.fig_attempts, "suggest_count": s.fig_suggest_count}, ensure_ascii=False),
                 turn=s.get("current_turn", "-"))


def render_redraw_banner(log_to_sheet):
    """エージェントが描き直しを提案したとき、学習者に選んでもらう。"""
    s = st.session_state
    if not (s.get("learner_draws") and s.get("fig_redraw_suggested")):
        return
    st.info("💡 アキト／ハルタが、図の描き直しを提案しています。今の図では、答えを出すのが難しいようです。")
    c1, c2 = st.columns(2)
    with c1:
        if st.button("✏️ 図を描き直す", type="primary", key="fig_redraw_yes"):
            log_to_sheet("DRAWING_REDRAW", json.dumps({"trigger": "agent_suggestion", "accepted": True}, ensure_ascii=False),
                         turn=s.get("current_turn", "-"))
            start_redraw()
    with c2:
        if st.button("このまま議論を続ける", key="fig_redraw_no"):
            s.fig_redraw_suggested = False
            s.fig_redraw_declined += 1
            log_to_sheet("DRAWING_REDRAW", json.dumps({"trigger": "agent_suggestion", "accepted": False}, ensure_ascii=False),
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
    s.fig_summary_logged = True
    log_to_sheet("DRAWING_SUMMARY",
                 json.dumps({"session": s.draw_session_id, "submissions": s.fig_attempts,
                             "redraw_count": s.fig_redraw_count, "redraw_suggested": s.fig_suggest_count,
                             "redraw_declined": s.fig_redraw_declined, "attempt_log": s.fig_attempt_log,
                             "events": ev, "events_truncated": truncated}, ensure_ascii=False),
                 turn=s.get("current_turn", "-"))


# ----------------------------------------------------
# 画面
# ----------------------------------------------------
def render_figure_input(heading, caption, submit_label):
    """図の入力（白板・写真・カメラ）と提出ボタン。提出されたとき、(画像, 入力方法) を返す。"""
    init_state()
    s = st.session_state
    st.subheader(heading)
    st.caption(caption)
    mode = st.radio("図の入力方法", INPUT_MODES, horizontal=True, key="fig_input_mode")
    source = SOURCE_OF[mode]
    ver = f"{s.get('draw_canvas_version', 0)}_{s.fig_attempts}"
    img = None

    if mode == "白板に描く":
        if not CANVAS_AVAILABLE:
            st.error("streamlit-drawable-canvas が見つかりません。インストールするか、写真で提出してください。")
        else:
            res = st_canvas(
                fill_color="rgba(0, 0, 0, 0)", stroke_width=3, stroke_color="#1E4D40", background_color="#FFFFFF",
                height=CANVAS_H, width=CANVAS_W, drawing_mode="freedraw", update_streamlit=True,
                display_toolbar=SHOW_TOOLBAR, key=f"learner_canvas_{ver}",
            )
            track(res)
    else:
        if mode == "写真をアップロード":
            f = st.file_uploader("手描きの図を撮った写真（または画像）", type=["png", "jpg", "jpeg"], key=f"fig_upload_{ver}")
        else:
            f = st.camera_input("手描きの図を撮影してください", key=f"fig_camera_{ver}")
        if f is not None:
            try:
                img = normalize_photo(f.getvalue())
                st.image(img[0], caption="読み込んだ図", width=420)
            except Exception:
                st.error("画像を読み込めませんでした。別の画像を選んでください。")

    submitted = None
    if st.button(submit_label, type="primary", key="fig_submit"):
        if mode == "白板に描く":
            img = snapshot_image()
        if img is None:
            st.warning("まだ図がありません。" + ("描いてから" if mode == "白板に描く" else "写真を選んでから") + "提出してください。")
        else:
            submitted = (img, source)

    with st.expander("🔧 作図の状態（うまく動かないとき確認）"):
        st.json({"入力方法": mode, "キャンバスの図形データ": s.draw_debug.get("canvas_json_received"),
                 "キャンバスの画像データ": s.draw_debug.get("image_data_received"), "ストローク数": s.draw_last_count,
                 "提出回数": s.fig_attempts, "セッションID": s.draw_session_id})
    return submitted


def render_drawing_phase(client, model, log_to_sheet):
    """図の用意の段階：白板に描く／写真を読み込む。提出すると、そのまま議論に進む。"""
    init_state()
    s = st.session_state
    redraw = s.fig_attempts > 0
    got = render_figure_input(
        "✏️ 図を描き直してください" if redraw else "✏️ まず、問題の図を用意してください",
        "問題の条件を、自分で図にしてください。点の名前や、分かっている長さ・角も書き込みます。"
        "図は、間違っていても構いません。提出すると、まずその図で議論を始めます。",
        "📤 図を提出して、議論に進む")
    if got:
        img, source = got
        with st.spinner("図を読み取っています…"):
            result = read_figure(client, model, img[0], img[1])
        submit_figure(img, source, result, log_to_sheet)


def render_sidebar_figure(log_to_sheet):
    """議論中に、学習者の図をサイドバーに表示する。いつでも描き直せる。"""
    s = st.session_state
    img = s.get("fig_accepted_img")
    if not img:
        return
    st.caption("✏️ あなたが用意した図")
    st.image(img)
    if s.get("fig_phase") == "discussion" and st.button("✏️ 図を描き直す", key="fig_redraw_sidebar"):
        log_to_sheet("DRAWING_REDRAW", json.dumps({"trigger": "learner", "accepted": True}, ensure_ascii=False),
                     turn=s.get("current_turn", "-"))
        start_redraw()
