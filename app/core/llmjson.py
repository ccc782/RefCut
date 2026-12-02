# -*- coding: utf-8 -*-
"""模型结构化输出的解析 / 校验 / 一次修复 / 异常留档（第103轮）。

外部模型偶发返回无法解析或结构非法的 JSON。以前只能人工重跑：
  · understanding：这一窗直接 "解析失败"，白花一次带图调用
  · decide：这一块取舍失败，靠分块里其它块兜底
第103轮固定成三级，次数写死，不做无限重试：

  1. 直接解析 + Schema 校验
  2. 失败 → 一次「只修格式」的请求（明确要求不得改 id / 数量 / 语义）
  3. 仍失败 → 返回 None，由调用方走已验证的规则降级；原始响应 + sha256 留档

铁律：
  · 不把空结果伪装成成功；
  · 不把无效候选 id 自动换成别的候选（非法就记错误、丢掉，不替换）；
  · 一次模型异常不能让整条 60 分钟任务从头开始（调用方只丢这一窗 / 这一块）。
"""
import hashlib
import json
import re
import threading
import time
from pathlib import Path

REPAIR_TEMPLATE = """下面是一段模型输出，它不是合法 JSON（或结构不符合约定）。
请只修复格式，让它成为可解析的 JSON。

硬性要求：
1. 不得修改任何 id、数量、顺序、语义；不许新增或删除条目。
2. 不得补充原文里没有的内容。
3. 只输出修复后的 JSON，不要解释，不要 markdown。

约定结构：
{schema}

原始输出：
{raw}
"""

_LOCK = threading.Lock()
_STATS = {"calls": 0, "parseFail": 0, "repaired": 0, "failed": 0, "byKind": {}}


def sha(text):
    return hashlib.sha256((text or "").encode("utf-8", "replace")).hexdigest()


def stats():
    with _LOCK:
        return json.loads(json.dumps(_STATS, ensure_ascii=False))


def _bump(kind, field):
    with _LOCK:
        _STATS["calls"] += 1 if field == "call" else 0
        _STATS[field] = _STATS.get(field, 0) + 1
        b = _STATS["byKind"].setdefault(kind, {"calls": 0, "parseFail": 0,
                                               "repaired": 0, "failed": 0})
        b[field] = b.get(field, 0) + 1


def parse(text):
    """从回复里挖 JSON 对象。返回 (obj|None, errorType)。"""
    s = (text or "").strip()
    if not s:
        return None, "empty"
    if s.startswith("```"):
        s = s.split("\n", 1)[-1]
        if s.rstrip().endswith("```"):
            s = s.rstrip()[:-3]
    i, j = s.find("{"), s.rfind("}")
    if i < 0:
        return None, "not_json"
    if j <= i:
        # 有左括号没右括号：更像被截断的 JSON，比 not_json 更好定位
        return None, "bad_json"
    raw = s[i:j + 1]
    for cand in (raw, re.sub(r",\s*([\]}])", r"\1", raw)):
        try:
            obj = json.loads(cand)
        except Exception:  # noqa: BLE001
            continue
        if isinstance(obj, dict):
            return obj, ""
    return None, "bad_json"


def _valid_ids_err(rows, ids):
    """候选 id 合法性：返回 (errors, dupCount)。非法 id 不替换，只报错。"""
    errs, seen, dup = [], set(), 0
    idset = set(ids or [])
    for r in rows or []:
        rid = r.get("id") if isinstance(r, dict) else r
        rid = str(rid or "").strip()
        if not rid:
            errs.append("empty_id")
            continue
        if rid not in idset:
            errs.append("invalid_id:" + rid[:24])
            continue
        if rid in seen:
            dup += 1
            errs.append("dup_id:" + rid[:24])
        seen.add(rid)
    return errs, dup


def validate_pick(obj, ids, roles):
    """取舍结果的结构校验。返回 errors 列表（空 = 合格）。"""
    errs = []
    if not isinstance(obj, dict):
        return ["not_object"]
    rows = obj.get("keep")
    if rows is None:
        rows = obj.get("ids") or obj.get("picks") or obj.get("selected")
    if not isinstance(rows, list):
        errs.append("keep_not_list")
        return errs
    if not rows:
        errs.append("keep_empty")
    if len(rows) > max(1, len(ids)):
        errs.append("keep_too_many")
    e, _ = _valid_ids_err(rows, ids)
    errs.extend(e[:6])
    for r in rows:
        if isinstance(r, dict):
            role = str(r.get("role") or "")
            if role and role not in roles:
                errs.append("bad_role:" + role[:12])
    hook = str(obj.get("hook") or "").strip()
    ending = str(obj.get("ending") or "").strip()
    for nm, v in (("hook", hook), ("ending", ending)):
        if v and v not in set(ids):
            errs.append("%s_invalid" % nm)
    return errs


EVENT_TYPES_DEFAULT = ("铺垫", "质疑", "互怼", "争论", "现场冲突", "转述冲突",
                       "嘲讽", "调侃", "笑点", "误解", "解释", "反转", "意外",
                       "情绪爆发", "回应", "结果", "其他")


def validate_window(obj, start, end, types=EVENT_TYPES_DEFAULT):
    """窗口理解结果的结构校验（只管结构，不管时间范围）。

    第103轮实测：模型会把跨窗口的对话写进当前窗口，t 超出窗口边界是正常
    现象，下游 analyze_window 本来就会把时间夹回窗口内。因此 t_out / t_order /
    conf_out / type_unknown 只记 warning（window_warnings），不能整窗判失败，
    否则一次格式修复请求也救不回来，最后白丢一窗内容（实测 w0001 就是这样）。
    """
    errs = []
    if not isinstance(obj, dict):
        return ["not_object"]
    evs = obj.get("events")
    if evs is None:
        return ["events_missing"]
    if not isinstance(evs, list):
        return ["events_not_list"]
    if len(evs) > 40:
        errs.append("events_too_many")
    bad_obj = [k for k, row in enumerate(evs[:80]) if not isinstance(row, dict)]
    if bad_obj:
        errs.append("event_not_object#%d" % bad_obj[0])
    rows = [r for r in evs if isinstance(r, dict)]
    empty = sum(1 for r in rows if not str(r.get("summary") or "").strip())
    if rows and empty > max(1, int(len(rows) * 0.3)):
        errs.append("summary_empty_ratio")
    return errs[:12]


def window_warnings(obj, start, end, types=EVENT_TYPES_DEFAULT):
    """窗口结果的软问题（时间越界 / 类型不认识 / 置信度越界），只用于留档。"""
    errs = []
    if not isinstance(obj, dict) or not isinstance(obj.get("events"), list):
        return errs
    lo, hi = float(start) - 2.0, float(end) + 2.0
    for k, row in enumerate(obj["events"][:80]):
        if not isinstance(row, dict):
            continue
        tr = row.get("t") or []
        if tr:
            if not isinstance(tr, list) or len(tr) < 2:
                errs.append("bad_t#%d" % k)
                continue
            from_c = _tc(tr[0])
            to_c = _tc(tr[1])
            if from_c is None or to_c is None:
                errs.append("bad_t#%d" % k)
            elif to_c <= from_c:
                errs.append("t_order#%d" % k)
            elif from_c < lo or to_c > hi:
                errs.append("t_out#%d" % k)
        c = row.get("confidence")
        if c is not None:
            try:
                c = float(c)
                if c < 0 or c > 1:
                    errs.append("conf_out#%d" % k)
            except Exception:  # noqa: BLE001
                errs.append("conf_bad#%d" % k)
        if not str(row.get("summary") or "").strip():
            errs.append("summary_empty#%d" % k)
        tp = str(row.get("type") or "")
        if tp and tp not in types:
            errs.append("type_unknown#%d" % k)
    return errs[:12]


def validate_recall(obj, seg_ids):
    """高召回结果的轻量校验：只要 moments 是可用的列表，不检查 u 是否在块内。

    召回块会故意带上前文/后文台词，u 引用超出块范围是正常现象，越界引用由
    调用方过滤。这里只拦「结构完全不对」的回复。
    """
    if not isinstance(obj, dict):
        return ["not_object"]
    ms = obj.get("moments")
    if ms is None:
        return ["moments_missing"]
    if not isinstance(ms, list):
        return ["moments_not_list"]
    if len(ms) > 25:
        return ["moments_too_many"]
    bad = [k for k, m in enumerate(ms) if not isinstance(m, dict)]
    if bad:
        return ["moment_not_object#%d" % bad[0]]
    return []


def _tc(value):
    """'mm:ss' / 'hh:mm:ss' / 秒数 → 秒。"""
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value or "").strip()
    if not s:
        return None
    try:
        parts = [float(x) for x in s.split(":")]
    except Exception:  # noqa: BLE001
        return None
    if len(parts) == 1:
        return parts[0]
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    if len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    return None


def log_incident(log_path, rec):
    """一行一条 JSONL。写不了不抛：日志失败不能拖垮主流程。"""
    if not log_path:
        return
    try:
        p = Path(log_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(rec, ensure_ascii=False)
        with _LOCK:
            with p.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
    except Exception:  # noqa: BLE001
        pass


def ensure(raw, call_fn, kind, schema, validator, log_path="", label="",
           allow_repair=True, timeout=90):
    """解析 + 校验 + 最多一次格式修复。

    返回 {obj|None, status, errors, repairAttempts, repairedText, seconds}
    status: ok | repaired | failed | empty
    """
    t0 = time.time()
    _bump(kind, "call")
    obj, err = parse(raw)
    errors = [err] if err else (validator(obj) if obj is not None else ["empty"])
    if obj is not None and not errors:
        return {"obj": obj, "status": "ok", "errors": [],
                "repairAttempts": 0, "repairedText": "",
                "seconds": round(time.time() - t0, 2)}
    _bump(kind, "parseFail")
    base = {"status": "failed", "errors": errors[:12],
            "repairAttempts": 0, "repairedText": "",
            "seconds": round(time.time() - t0, 2)}
    if not (raw or "").strip():
        base["status"] = "empty"
        _bump(kind, "failed")
        _log(log_path, kind, label, raw, base, "none")
        return dict(base, obj=None)
    if not allow_repair:
        _bump(kind, "failed")
        _log(log_path, kind, label, raw, base, "none")
        return dict(base, obj=None)

    # 修复请求要看到足够长的原始响应；第106轮实测 6000 字符会在
    # 60 候选的分块响应中间截断，修出来的 JSON 仍不合法。
    prompt = REPAIR_TEMPLATE.format(schema=schema, raw=raw[:16000])
    try:
        r = call_fn(prompt, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        r = {"ok": False, "text": "", "error": "%s: %s" % (type(exc).__name__, exc)}
    base["repairAttempts"] = 1
    if not r.get("ok"):
        base["errors"] = (base["errors"] + ["repair_call_failed"])[:12]
        _bump(kind, "failed")
        _log(log_path, kind, label, raw, base, "none", repairError=r.get("error"))
        return dict(base, obj=None)

    fixed = r.get("text") or ""
    obj2, err2 = parse(fixed)
    errors2 = [err2] if err2 else (validator(obj2) if obj2 is not None else ["empty"])
    if obj2 is not None and not errors2:
        _bump(kind, "repaired")
        out = {"obj": obj2, "status": "repaired", "errors": [],
               # 这里必须保留完整文本：调用方要把它写进决策缓存并离线重放，
               # 截断会让重放解析失败，同一响应重放出不同方案。
               "repairAttempts": 1, "repairedText": fixed,
               "seconds": round(time.time() - t0, 2)}
        _log(log_path, kind, label, raw, out, "repaired")
        return out
    base["errors"] = (errors2 or ["repair_unparsable"])[:12]
    _bump(kind, "failed")
    _log(log_path, kind, label, raw, base, "none", repairError="still_invalid")
    return dict(base, obj=None)


def _log(log_path, kind, label, raw, res, used, **extra):
    rec = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "kind": kind,
           "label": str(label)[:80], "rawSha256": sha(raw),
           "rawChars": len(raw or ""), "raw": (raw or "")[:6000],
           "status": res.get("status"), "errors": res.get("errors"),
           "repairAttempts": res.get("repairAttempts", 0),
           "repaired": (res.get("repairedText") or "")[:4000],
           "finalUsed": used}
    rec.update(extra)
    log_incident(log_path, rec)
