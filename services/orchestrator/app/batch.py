"""P6 批量出图：需求单 → 道具清单 → 每个道具 N 张概念图 → 审核 → 待导入队列。

设计要点（面试要讲的部分）：
- **幂等**：job_id 由 (batch_id, 道具序号, 变体) 确定性生成。同一个批次重复提交（Dify 的 HTTP 节点重试、
  网络超时后重发）只会返回已有任务，不会重复出图；只补建缺失的任务，所以提交到一半断掉也能续上。
  batch_id 不传时取请求内容的哈希，同样内容再提交一次也会被去重。
- **同一个 batch_id 内容不同 → 409**：防止两份不同的需求单因为 id 撞了互相覆盖。
- **审核是闸门**：批次里的图 review=pending，只有 approved 的才进 /imports/pending；
  打回可以顺带「重画」（同一个 job_id 换 seed 重新排队），失败的单张也能单独重跑。
"""

from __future__ import annotations

import hashlib
import json
import random
import re
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

from .jobs import MAX_IMPORT_ATTEMPTS, JobStore, now_iso
from .timings import TimingStore
from .workflows import PROP_NEGATIVE, sanitize_asset_name

KIND = "concept_txt"
VARIANT_LETTERS = "abcd"
_ID_RE = re.compile(r"[^A-Za-z0-9_]")
_NAME_RE = re.compile(r"^[A-Z][A-Za-z0-9]{1,31}$")


class BatchItem(BaseModel):
    """一个道具。字段与 Dify 里 LLM 输出的 JSON schema 一致（services/dify/schema/props.schema.json）。"""
    name: str = Field(description="英文资产名，PascalCase，例如 Tankard")
    name_zh: str = Field("", max_length=20, description="中文名，审核页显示")
    prompt: str = Field(min_length=10, max_length=600, description="英文出图描述：外形、材质、细节")
    negative: str = Field("", max_length=400)
    size: str = Field("medium", pattern="^(small|medium|large)$")

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = v.strip()
        if not _NAME_RE.match(v):
            raise ValueError("name 必须是 PascalCase 英文（字母开头，只含字母数字，2–32 个字符），例如 WoodenStool")
        return v


class LlmInfo(BaseModel):
    """Dify 回报的 LLM 拆解信息，只用于耗时记录。"""
    model: str = ""
    attempts: int = Field(1, ge=1, le=10)
    duration_s: float = Field(0.0, ge=0)


class BatchRequest(BaseModel):
    batch_id: str | None = Field(None, max_length=80)
    requirement: str = Field("", max_length=4000)
    style: str = Field("", max_length=300, description="统一风格词，接在每个道具 prompt 后面")
    items: list[BatchItem] = Field(min_length=1, max_length=24)
    variants: int = Field(1, ge=1, le=4)
    style_ref: str | None = None
    seed: int | None = Field(None, ge=0, le=2**31 - 1)
    width: int | None = Field(None, ge=512, le=2048)
    height: int | None = Field(None, ge=512, le=2048)
    steps: int | None = Field(None, ge=1, le=80)
    source: str = Field("api", max_length=40)
    llm: LlmInfo | None = None

    @model_validator(mode="after")
    def _unique_names(self) -> "BatchRequest":
        seen: set[str] = set()
        for it in self.items:
            key = it.name.lower()
            if key in seen:
                raise ValueError(f"道具名重复：{it.name}")
            seen.add(key)
        return self

    def digest(self) -> str:
        """决定「是不是同一份需求」的内容哈希：不含 batch_id / source / llm 这类不影响出图的字段。"""
        body = self.model_dump(exclude={"batch_id", "source", "llm"})
        return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class ReviewAction(BaseModel):
    approve: list[str] = Field(default_factory=list)
    reject: list[str] = Field(default_factory=list)
    note: str = Field("", max_length=500)
    redraw: bool = False       # 打回的同时换 seed 重画


class BatchConflict(Exception):
    pass


def normalize_batch_id(raw: str | None, digest: str) -> str:
    """只留字母数字下划线（会成为 UE 目录名，P1 的 DIR-005 不允许连字符），统一 batch_ 前缀，限制长度。"""
    if not raw:
        return f"batch_{digest[:12]}"
    clean = _ID_RE.sub("", raw)
    if clean.startswith("batch_"):
        clean = clean[6:]
    clean = clean[:24]
    if not clean:
        raise ValueError("batch_id 去掉非法字符后为空")
    return f"batch_{clean}"


def job_ids(batch_id: str, n_items: int, variants: int) -> list[tuple[int, int, str]]:
    return [(i, v, f"{batch_id}_{i + 1:02d}{VARIANT_LETTERS[v]}")
            for i in range(n_items) for v in range(variants)]


def item_params(req: BatchRequest, batch_id: str, i: int, v: int) -> dict[str, Any]:
    it = req.items[i]
    prompt = it.prompt.strip().rstrip(",.")
    if req.style.strip():
        prompt += ", " + req.style.strip()
    asset = it.name if req.variants == 1 else f"{it.name}_{VARIANT_LETTERS[v].upper()}"
    seed = (req.seed + i * 101 + v * 7) % (2**31) if req.seed is not None else random.randint(0, 2**31 - 1)
    negative = PROP_NEGATIVE + (", " + it.negative if it.negative.strip() else "")
    return {
        "prompt": prompt, "negative": negative, "asset": sanitize_asset_name(asset), "seed": seed,
        "style_ref": req.style_ref, "width": req.width, "height": req.height, "steps": req.steps,
        "batch_id": batch_id, "item_index": i, "variant": v, "item_name": it.name,
        "note_zh": it.name_zh, "size": it.size,
    }


def submit_batch(req: BatchRequest, jobs: JobStore, runner, store: TimingStore) -> tuple[str, bool, list[str]]:
    """返回 (batch_id, 是否新批次, 本次新建的 job_id 列表)。重复提交返回 (id, False, [])。"""
    digest = req.digest()
    batch_id = normalize_batch_id(req.batch_id, digest)
    existing = jobs.get_batch(batch_id)
    created_batch = False
    if existing is None:
        jobs.create_batch(batch_id, KIND, req.requirement, req.model_dump(), digest, req.source)
        created_batch = True
        if req.llm:
            now = datetime.now(timezone.utc)
            start = datetime.fromtimestamp(now.timestamp() - req.llm.duration_s, timezone.utc)
            store.record(job_id=batch_id, step="llm_decompose", asset="batch",
                         started_at=start.isoformat(timespec="milliseconds"),
                         ended_at=now.isoformat(timespec="milliseconds"), duration_s=req.llm.duration_s,
                         ok=True, retries=req.llm.attempts - 1,
                         note=f"{req.llm.model} → {len(req.items)} 个道具")
    elif existing["digest"] != digest:
        raise BatchConflict(f"batch_id {batch_id} 已存在且内容不同（换一个 batch_id，或不传让服务端按内容生成）")

    new_ids = []
    for i, v, job_id in job_ids(batch_id, len(req.items), req.variants):
        if jobs.get(job_id) is not None:
            continue          # 去重：这张图已经提交过（不管现在是什么状态）
        params = item_params(req, batch_id, i, v)
        runner.submit(KIND, params, job_id=job_id, batch_id=batch_id, review="pending")
        new_ids.append(job_id)
    return batch_id, created_batch, new_ids


def _ts(s: str | None) -> float | None:
    return datetime.fromisoformat(s).timestamp() if s else None


# 机器在干活的步骤（queue_wait 也算：有任务在排队，说明 GPU 正忙或马上要接着出）
MACHINE_STEPS = {"queue_wait", "preflight", "upload_inputs", "comfyui_generate", "download_outputs",
                 "write_exchange", "ue_fetch", "ue_autoimport"}
BUSY_GAP_S = 2.0  # 步骤之间的空隙（runner 切换任务、写库）小于它就视为连续，不算人等待


def _merge(iv: list[tuple[float, float]], gap: float = 0.0) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for a, b in sorted(x for x in iv if x[1] > x[0]):
        if out and a <= out[-1][1] + gap:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def _minus(a: list[tuple[float, float]], b: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """区间集合 a − b（两者都已合并、有序）。"""
    out = []
    for s, e in a:
        cur = s
        for bs, be in b:
            if be <= cur or bs >= e:
                continue
            if bs > cur:
                out.append((cur, bs))
            cur = max(cur, be)
        if cur < e:
            out.append((cur, e))
    return out


def time_breakdown(batch: dict[str, Any], job_rows: list[dict[str, Any]], timing_rows: list[dict[str, Any]],
                   now: float | None = None) -> dict[str, Any]:
    """把「提交→最后一张入库」拆成人等待和机器时间。

    人等待 = 有图在等审核、且机器没有任何活在干的时间段（各图 review_wait 区间的并集，减去
    出图 / 入库步骤区间的并集）。边出图边审核时，等审核的那段被出图覆盖，算机器时间。
    机器时间 = 总耗时 − 人等待（包含 UE 拉取间隔、排队等这些系统自身的延迟）。
    还没审的图按「出完 → 现在」计入人等待，所以审核页上这个数会实时增长。
    """
    now = now if now is not None else datetime.now(timezone.utc).timestamp()
    created = _ts(batch["created_at"])
    ends = [_ts(j["imported_at"]) for j in job_rows if j.get("imported_at")]
    approved = [j for j in job_rows if j.get("review") == "approved"]
    finished = bool(approved) and all(j.get("imported_at") for j in approved) and not any(
        j["status"] in ("queued", "running") or (j["status"] == "done" and j.get("review") == "pending")
        for j in job_rows)
    end = max(ends) if finished and ends else now
    busy, waits = [], []
    llm_s = None
    for r in timing_rows:
        if r["step"] == "llm_decompose":
            llm_s = r["duration_s"]
            continue
        a, b = _ts(r["started_at"]), _ts(r["ended_at"])
        if a is None or b is None:
            continue
        if r["step"] in MACHINE_STEPS:
            busy.append((a, b))
        elif r["step"] == "review_wait":
            waits.append((a, b))
    for j in job_rows:  # 还在等审核的图
        if j["status"] == "done" and j.get("review") == "pending" and j.get("ended_at"):
            waits.append((_ts(j["ended_at"]), now))
    clip = [(max(a, created), min(b, end)) for a, b in _merge(waits)]
    human = sum(b - a for a, b in _minus(_merge(clip), _merge(busy, BUSY_GAP_S)))
    elapsed = end - created
    return {"elapsed_s": round(elapsed, 1), "review_wait_s": round(human, 1),
            "machine_s": round(elapsed - human, 1), "llm_s": llm_s, "finished": finished}


def batch_view(batch: dict[str, Any], job_rows: list[dict[str, Any]], public_url: str,
               timing_rows: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    items = []
    counts = {"queued": 0, "running": 0, "done": 0, "failed": 0, "cancelled": 0,
              "pending_review": 0, "approved": 0, "rejected": 0, "imported": 0, "import_failed": 0}
    for j in job_rows:
        p = j["params"]
        counts[j["status"]] = counts.get(j["status"], 0) + 1
        if j["status"] == "done" and j.get("review") == "pending":
            counts["pending_review"] += 1
        if j.get("review") == "approved":
            counts["approved"] += 1
        if j.get("review") == "rejected":
            counts["rejected"] += 1
        if j.get("imported_at"):
            counts["imported"] += 1
        failed_import = (j.get("import_attempts") or 0) >= MAX_IMPORT_ATTEMPTS and not j.get("imported_at")
        if failed_import:
            counts["import_failed"] += 1
        out = (j.get("outputs") or [{}])[0]
        items.append({
            "job_id": j["job_id"], "asset": j["asset"], "item": p.get("item_name"), "name_zh": p.get("note_zh"),
            "variant": VARIANT_LETTERS[p.get("variant", 0)], "prompt": p.get("prompt"), "seed": p.get("seed"),
            "status": j["status"], "review": j.get("review"), "review_note": j.get("review_note"),
            "error": j.get("error"), "imported_at": j.get("imported_at"),
            "imported_assets": (j.get("import_info") or {}).get("assets", []),
            "claimed_by": j.get("claimed_by"), "import_attempts": j.get("import_attempts") or 0,
            "import_error": j.get("import_error"), "import_failed": failed_import,
            "image_url": f"/jobs/{j['job_id']}/files/{out['file']}" if out.get("file") else None,
            "thumb_url": f"/jobs/{j['job_id']}/thumb" if j["status"] == "done" else None,
        })
    created = _ts(batch["created_at"])
    ends = [_ts(j["imported_at"]) for j in job_rows if j.get("imported_at")]
    approved = [j for j in job_rows if j.get("review") == "approved"]
    all_in = bool(approved) and all(j.get("imported_at") for j in approved) and counts["pending_review"] == 0 \
        and counts["queued"] == 0 and counts["running"] == 0
    return {
        "batch_id": batch["batch_id"], "requirement": batch.get("requirement"), "source": batch.get("source"),
        "created_at": batch["created_at"], "style": batch["payload"].get("style"),
        "variants": batch["payload"].get("variants", 1), "counts": counts, "items": items,
        "review_url": f"{public_url}/review/{batch['batch_id']}",
        "complete": all_in,
        "elapsed_to_last_import_s": round(max(ends) - created, 1) if ends and created else None,
        "time": time_breakdown(batch, job_rows, timing_rows) if timing_rows is not None else None,
    }


def apply_review(action: ReviewAction, batch_id: str, jobs: JobStore, runner,
                 store: TimingStore) -> list[dict[str, Any]]:
    results = []
    now = now_iso()
    for job_id in action.approve:
        j = jobs.get(job_id)
        if j is None or j.get("batch_id") != batch_id:
            results.append({"job_id": job_id, "ok": False, "reason": "不属于这个批次"})
            continue
        if j["status"] != "done":
            results.append({"job_id": job_id, "ok": False, "reason": f"还没出图（{j['status']}）"})
            continue
        if j.get("review") == "approved":
            results.append({"job_id": job_id, "ok": True, "reason": "已通过"})
            continue
        jobs.update(job_id, review="approved", reviewed_at=now, review_note=action.note or None)
        wait = (_ts(now) or 0) - (_ts(j["ended_at"]) or 0)
        store.record(job_id=job_id, step="review_wait", asset=j["asset"], started_at=j["ended_at"],
                     ended_at=now, duration_s=max(wait, 0.0), ok=True, note="通过")
        results.append({"job_id": job_id, "ok": True, "reason": "通过"})
    for job_id in action.reject:
        j = jobs.get(job_id)
        if j is None or j.get("batch_id") != batch_id:
            results.append({"job_id": job_id, "ok": False, "reason": "不属于这个批次"})
            continue
        if j.get("imported_at"):
            results.append({"job_id": job_id, "ok": False, "reason": "已入库，去 UE 里删除资产"})
            continue
        if j["status"] in ("queued", "running"):
            results.append({"job_id": job_id, "ok": False, "reason": "正在出图"})
            continue
        jobs.update(job_id, review="rejected", reviewed_at=now, review_note=action.note or None)
        if j["status"] == "done":
            store.record(job_id=job_id, step="review_wait", asset=j["asset"], started_at=j["ended_at"],
                         ended_at=now, duration_s=max((_ts(now) or 0) - (_ts(j["ended_at"]) or 0), 0.0),
                         ok=False, note=f"打回：{action.note}"[:200])
        if action.redraw:
            redraw(job_id, jobs, runner, new_seed=True)
            results.append({"job_id": job_id, "ok": True, "reason": "打回并重画"})
        else:
            results.append({"job_id": job_id, "ok": True, "reason": "打回"})
    return results


def redraw(job_id: str, jobs: JobStore, runner, new_seed: bool) -> dict[str, Any]:
    j = jobs.get(job_id)
    params = dict(j["params"])
    if new_seed:
        params["seed"] = random.randint(0, 2**31 - 1)
    params["redraws"] = int(params.get("redraws", 0)) + 1
    return runner.requeue(job_id, params)


def retry_item(job_id: str, batch_id: str, jobs: JobStore, runner) -> dict[str, Any]:
    """单张重跑：出图失败 / 取消 → 同 seed 重跑（多半是偶发错误）；被打回 → 换 seed；
    导入失败到上限 → 只清零导入次数，重新进待导入队列。"""
    j = jobs.get(job_id)
    if j is None or j.get("batch_id") != batch_id:
        raise KeyError(job_id)
    if j["status"] in ("failed", "cancelled"):
        return redraw(job_id, jobs, runner, new_seed=False)
    if j.get("review") == "rejected" or (j["status"] == "done" and j.get("review") == "pending"):
        return redraw(job_id, jobs, runner, new_seed=True)
    if j["status"] == "done" and not j.get("imported_at") and (j.get("import_attempts") or 0) > 0:
        jobs.update(job_id, import_attempts=0, import_error=None, claimed_by=None, claimed_at=None)
        return jobs.get(job_id)
    raise ValueError(f"当前状态（{j['status']} / 审核 {j.get('review')}）不需要重跑")
