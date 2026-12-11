"""
Interactive Multi-Agent Gift Pipeline Platform Engine.
Wraps the real 4-Agent + Circuit Breaker pipeline (src/agents.py) with:
  - Thread-safe live run execution & granular stage events
  - Persistent state (assets/platform_runs/state.json)
  - Real Volcano Ark execution (live_ark) + Circuit Breaker fault drill (breaker_drill)
  - Human Dead-Letter Queue (L2 DLQ) resolution & manual replacement upload
  - L3 Data Gap curation & HALF-OPEN 1-sample Canary recovery
"""

from __future__ import annotations

import base64
import copy
import json
import re
import shutil
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

PLATFORM_DIR = Path(__file__).resolve().parent
PART2_DIR = PLATFORM_DIR.parent
SRC_DIR = PART2_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from agents import (
    AssetGeneratorAgent,
    CircuitBreakerHub,
    CulturalPlannerAgent,
    FatalArkBillingOrAuthError,
    QualityGateAgent,
    VFXPackagerAgent,
    call_ark_seedream,
    call_ark_vlm_json,
    derive_missing_visual_concepts,
    load_ark_env,
    load_cultural_rules,
    HUMAN_HANDOFF_STATUS,
    build_human_handoff_bundle,
)
from safe_zone_check import (
    apply_top_feather_gradient,
    evaluate_panel_icon_readability,
    evaluate_pk_micro_scene_safe_zone,
    extract_clean_alpha_png,
)

ASSETS_DIR = PART2_DIR / "assets"
PLATFORM_RUNS_DIR = ASSETS_DIR / "platform_runs"
RUN4_ARCHIVE_DIR = PART2_DIR / "assets_run4_bhutan_breaker_evidence"
STATE_FILE = PLATFORM_RUNS_DIR / "state.json"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_rel(path: Path, runs_dir: Path) -> str:
    try:
        return str(path.relative_to(PART2_DIR)).replace("\\", "/")
    except ValueError:
        try:
            return "assets/platform_runs/" + str(path.relative_to(runs_dir)).replace("\\", "/")
        except ValueError:
            return path.name
def existing_file(p: Path) -> Path | None:
    """The file itself, or its compressed .webp twin (the hosted demo ships history images as WebP)."""
    if p.exists():
        return p
    w = p.with_suffix(".webp")
    return w if w.exists() else None


def _to_media_url(rel_path: str | None, prefix: str = "/media/assets/") -> str | None:
    if not rel_path:
        return None
    norm = str(rel_path).replace("\\", "/").lstrip("/")
    if norm.startswith("assets/platform_runs/"):
        return "/media/platform_runs/" + norm[len("assets/platform_runs/") :]
    if norm.startswith("assets/"):
        return "/media/assets/" + norm[len("assets/") :]
    return prefix + norm


def _make_synthetic_png(path: Path, color: tuple[int, int, int], size: tuple[int, int] = (720, 1280), label: str = "TEST") -> None:
    """Create a clean dark-sky 9:16 test image for offline_mock_test / fast breaker drills."""
    path.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGB", size, (0, 0, 0))
    draw = ImageDraw.Draw(im)
    w, h = size
    # Lower 62% luminous stage + emblem
    draw.rounded_rectangle([int(w * 0.08), int(h * 0.42), int(w * 0.92), int(h * 0.96)], radius=36, fill=color)
    draw.ellipse([int(w * 0.25), int(h * 0.46), int(w * 0.75), int(h * 0.80)], fill=(246, 211, 101), outline=(255, 255, 255), width=6)
    im.save(path, format="PNG")


def _make_synthetic_icon(path: Path, color: tuple[int, int, int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGB", (512, 512), (0, 0, 0))
    draw = ImageDraw.Draw(im)
    draw.ellipse([86, 86, 426, 426], fill=color, outline=(246, 211, 101), width=14)
    im.save(path, format="PNG")


AGENT1_DYNAMIC_CULTURAL_PROMPT = """# Role
你是 TikTok LIVE 全球 50 大区虚拟礼物管线的「Agent 1 · 全球文化考据与企划官（Dynamic Global Cultural Planner）」。
运营会用自然语言直接描述想要的国家/地区、节日或礼物创意。你的职责是从需求文本中自动识别目标地区与文化语境，并输出严格符合《CulturalBrief》规范的单个 JSON 对象，确保下游生成的礼物高度契合当地真实文化特征、审美配色与禁忌红线（严禁跨文化串台，例如日式建筑不可混入中式飞檐，韩服不可混入和服等）。

# Output JSON Schema (strictly valid JSON only, no extra prose)
{
  "region_code": "UPPERCASE_ASCII_SLUG (e.g. JP_SAKURA, BR_CARNIVAL, IN_DIWALI, KR_CHUSEOK, FR_PARIS)",
  "region_name": "中文大区/主题名 (e.g. 日本京都樱花季)",
  "country_or_locale": "具体国家或地区 (e.g. Japan / Kyoto)",
  "festival": "节日或文化主题",
  "resource_tier": "high_resource | mid_resource | low_resource",
  "expected_subject": "rich English visual description strictly faithful to authentic local cultural elements",
  "panel_icon_subject": "a single bold centered 3D local cultural icon suitable for a 48x48px gift tray",
  "motif_whitelist": ["4 to 6 authentic local cultural motifs/architecture/flora/crafts in English"],
  "forbidden_motifs": ["4 to 6 authentic local cultural/religious taboos or cross-cultural mix-ups to strictly avoid"],
  "safe_substitution_map": {
    "generic_taboo_or_sensitive_item": "authentic local culturally respectful equivalent"
  },
  "color_palette": {
    "primary": "#HEX",
    "secondary": "#HEX",
    "accent": "#HEX",
    "description": "中文配色风格说明"
  },
  "vfx_preset": "golden_stardust | neon_marigold | water_blessing | crystal_aura"
}"""

PRESET_REGION_KEYWORDS: dict[str, tuple[str, ...]] = {
    "MENA_RAMADAN": ("mena", "ramadan", "中东", "沙特", "迪拜", "阿联酋", "阿拉伯", "斋月", "开斋", "dallah", "fanous", "清真"),
    "LATAM_DIA_MUERTOS": ("latam", "muertos", "墨西哥", "亡灵节", "万寿菊", "alebrije", "拉美亡灵"),
    "SEA_SONGKRAN": ("sea_songkran", "songkran", "泰国", "泼水节", "宋干", "泰式"),
    "BTN_HIMALAYA": ("btn_himalaya", "bhutan", "不丹", "喜马拉雅", "宗喀语", "吉祥八宝", "雪狮", "tshechu"),
}


def _match_preset_region(raw_idea: str, region_hint: str = "", explicit_code: str = "") -> str | None:
    if explicit_code and explicit_code != "AUTO" and explicit_code in PRESET_REGION_KEYWORDS:
        return explicit_code
    haystack = f"{region_hint} {raw_idea}".lower()
    for code, kws in PRESET_REGION_KEYWORDS.items():
        if any(kw in haystack for kw in kws):
            return code
    return None


def _build_offline_dynamic_brief(
    task_id: str,
    raw_idea: str,
    region_hint: str,
    gift_tier: str,
    render_mode: str,
    display_title: str,
    required_exact_script: str,
) -> dict[str, Any]:
    hint_clean = (region_hint or display_title or "GLOBAL").strip()
    slug = re.sub(r"[^A-Za-z0-9]+", "_", hint_clean).strip("_").upper()
    if not slug:
        if any(k in raw_idea for k in ("日本", "京都", "樱花", "东京")):
            slug, locale = "JP_SAKURA", "Japan / Kyoto"
        elif any(k in raw_idea for k in ("巴西", "狂欢", "桑巴")):
            slug, locale = "BR_CARNIVAL", "Brazil / Rio"
        elif any(k in raw_idea for k in ("韩国", "首尔", "中秋")):
            slug, locale = "KR_CHUSEOK", "South Korea"
        elif any(k in raw_idea for k in ("印度", "排灯")):
            slug, locale = "IN_DIWALI", "India"
        else:
            slug, locale = f"GLOBAL_{uuid.uuid4().hex[:4].upper()}", hint_clean
    else:
        locale = hint_clean
    return {
        "agent_type": "dynamic_offline_fallback",
        "task_id": task_id,
        "region_code": slug,
        "region_name": hint_clean,
        "country_or_locale": locale,
        "resource_tier": "mid_resource",
        "strict_single_mesh": False,
        "strict_min_interior_holes": 0,
        "gift_tier": gift_tier,
        "render_mode": render_mode,
        "festival": hint_clean,
        "raw_idea": raw_idea,
        "expected_subject": raw_idea,
        "panel_icon_subject": f"a bold centered 3D local cultural gift icon for {display_title}",
        "required_exact_script": required_exact_script,
        "motif_whitelist": [f"Authentic {locale} cultural heritage motifs", "Traditional local architecture and floral ornaments"],
        "forbidden_motifs": ["cross-cultural architectural mix-up", "gore", "offensive symbols"],
        "safe_substitution_map": {"sensitive item": f"authentic {locale} festive floral ornament"},
        "color_palette": {"primary": "#1E3A5F", "secondary": "#B8860B", "accent": "#F6D365", "description": f"{hint_clean} 在地文化特色配色"},
        "vfx_preset": "golden_stardust",
    }


# 展示层的标题与说明修正（只影响页面显示，不改原始运行记录）。
RUN_DISPLAY_FIXES: dict[str, dict[str, str]] = {
    "v4_case_a1_mena": {"display_title": "斋月金翼猎隼（中东）"},
    "v4_case_a2_latam": {"display_title": "亡灵节万寿菊灵兽（墨西哥）"},
    "v4_case_a3_sea": {"display_title": "泼水节祥瑞白象（泰国）"},
    "v4_case_b_mena_sanitized": {
        "display_title": "斋月月夜圣泉（违规元素自动改写）",
        "history_note": "需求里故意写了香槟杯和十字架。Agent 2 在写指令前就把它们拦下，改成阿拉伯咖啡壶和椰枣。",
    },
    "v4_case_c_btn_circuit_breaker": {
        "display_title": "不丹无尽结圣坛（铭文纠错）",
        "history_note": "第 1 轮宗喀语铭文少了一个元音符号，被质检拦下；把错误和修改意见带入第 2 轮后通过。",
    },
    "run_141918_9b728a": {
        "display_title": "新加坡创意礼物（地区识别错误）",
        "history_note": "需求写的是新加坡，Agent 1 却把它归到了中东斋月大区（礼物名称也是表单里残留的旧名称）。",
        "hide_in_online_demo": "1",
    },
    "run_133848_707b67": {
        "history_note": "这是一次熔断演练：失败是人为注入的，没有调用生图模型，图片复用了第 4 轮的真实失败图。用来演示熔断后的转人工流程。",
    },
    "run_213753_d86b6f": {
        "display_title": "巴西狂欢节高价礼物",
        "history_note": "第 1 轮背景不是纯黑，被拦；第 2 轮去掉了背景，又缺了文化要求里的里约天际线，被拦；第 3 轮把天际线放进舞台范围内后通过。",
    },
}


def _strip_fallback(obj: Any) -> Any:
    """Old records still carry fields of the removed fallback-emblem step; hide them from the UI."""
    if isinstance(obj, dict):
        for k in [k for k in obj if k.startswith("fallback")]:
            del obj[k]
        for v in obj.values():
            _strip_fallback(v)
    elif isinstance(obj, list):
        for v in obj:
            _strip_fallback(v)
    return obj


def _apply_display_fix(run: dict[str, Any]) -> dict[str, Any]:
    fix = RUN_DISPLAY_FIXES.get(run.get("run_id", ""))
    if fix:
        run.update(fix)
    fb = run.get("final_bundle")
    if isinstance(fb, dict) and str(fb.get("delivery_status", "")).startswith("FALLBACK"):
        run["final_bundle"] = build_human_handoff_bundle(run.get("run_id") or run.get("task_id", ""), run.get("cultural_brief") or {})
    return _strip_fallback(run)


BATCH_CONCURRENCY = 2
BATCH_MAX_LINES = 20


def parse_batch_lines(text_or_lines: Any) -> list[dict[str, str]]:
    """One order per line. "地区 | 需求" sets the region hint; a line without "|" is the whole need."""
    lines = text_or_lines if isinstance(text_or_lines, list) else str(text_or_lines or "").splitlines()
    orders: list[dict[str, str]] = []
    for raw in lines:
        line = str(raw).strip().lstrip("-•·").strip()
        if not line or line.startswith("#"):
            continue
        for sep in ("|", "｜"):
            if sep in line:
                region, idea = line.split(sep, 1)
                orders.append({"region_hint": region.strip(), "raw_idea": idea.strip() or region.strip()})
                break
        else:
            orders.append({"region_hint": "", "raw_idea": line})
    return orders


class PlatformEngine:
    def __init__(self, state_file: Path = STATE_FILE, runs_dir: Path = PLATFORM_RUNS_DIR) -> None:
        self.state_file = state_file
        self.runs_dir = runs_dir
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.rules = load_cultural_rules()
        self._state = self._load_or_init_state()
        self._state.setdefault("batches", [])
        # Batch orders share a small pool of workers so a big batch never floods the model API.
        self.batch_slots = threading.Semaphore(BATCH_CONCURRENCY)

    def _load_or_init_state(self) -> dict[str, Any]:
        if self.state_file.exists():
            try:
                return json.loads(self.state_file.read_text(encoding="utf-8"))
            except Exception:
                pass

        # Seed DLQ & Data Gaps from real historical Run 4 archive so Human Center has authentic items immediately
        seeded_dlq: list[dict[str, Any]] = []
        run4_dlq_p = RUN4_ARCHIVE_DIR / "dead_letter_queue.json"
        if run4_dlq_p.exists():
            try:
                for item in json.loads(run4_dlq_p.read_text(encoding="utf-8")):
                    seeded_dlq.append(
                        {
                            **item,
                            "source": "historical_run4_archive",
                            "status": "PENDING_HUMAN",
                            "human_notes": "",
                            "replacement_alpha_url": None,
                            "failed_image_urls": [
                                "/media/run4/case_c_btn_circuit_breaker_try1.png",
                                "/media/run4/case_c_btn_circuit_breaker_try2.png",
                                "/media/run4/case_c_btn_circuit_breaker_try3.png",
                            ],
                            "updated_at_utc": _utc_now(),
                        }
                    )
            except Exception:
                pass

        seeded_gaps: list[dict[str, Any]] = []
        run4_gap_p = RUN4_ARCHIVE_DIR / "data_gap_manifest.json"
        if run4_gap_p.exists():
            try:
                for g in json.loads(run4_gap_p.read_text(encoding="utf-8")):
                    seeded_gaps.append(
                        {
                            **g,
                            "source": "historical_run4_archive",
                            "lora_status": "GAP_LOGGED",
                            "updated_at_utc": _utc_now(),
                        }
                    )
            except Exception:
                pass

        region_breakers = {
            rc: {
                "region_code": rc,
                "region_name": cfg["region_name"],
                "resource_tier": cfg["resource_tier"],
                "state": "OPEN" if rc == "BTN_HIMALAYA" else "CLOSED",
                "note": (
                    "历史 Run 4 熔断演练态（可点击 L3 缺口反哺 -> 发起 HALF-OPEN 金丝雀验证复通）"
                    if rc == "BTN_HIMALAYA"
                    else "正常通电运行"
                ),
                "updated_at_utc": _utc_now(),
            }
            for rc, cfg in self.rules["regions"].items()
        }

        state = {
            "runs": [],
            "dlq": seeded_dlq,
            "data_gaps": seeded_gaps,
            "region_breakers": region_breakers,
        }
        self._save_state_unlocked(state)
        return state

    def _save_state_unlocked(self, state: dict[str, Any] | None = None) -> None:
        s = state if state is not None else self._state
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.state_file)

    def _load_v4_baselines(self) -> list[dict[str, Any]]:
        log_p = ASSETS_DIR / "run_logs.json"
        if not log_p.exists():
            return []
        try:
            data = json.loads(log_p.read_text(encoding="utf-8"))
        except Exception:
            return []
        out: list[dict[str, Any]] = []
        for t in data.get("tasks", []):
            fb = t.get("final_bundle") or {}
            ib = fb.get("panel_icon_bundle") or {}
            out.append(
                {
                    "run_id": f"v4_{t['task_id']}",
                    "task_id": t["task_id"],
                    "source": "v4_baseline",
                    "execution_mode": "live_ark",
                    "status": "completed",
                    "stage": "done",
                    "display_title": t["display_title"],
                    "region_code": t["cultural_brief"]["region_code"],
                    "festival": t["cultural_brief"]["festival"],
                    "gift_tier": t["gift_tier"],
                    "gift_coins": t["gift_coins"],
                    "render_mode": t["cultural_brief"].get("render_mode", "unified_micro_scene"),
                    "raw_idea": t["cultural_brief"]["raw_idea"],
                    "total_elapsed_sec": t["total_elapsed_sec"],
                    "created_at_utc": data.get("generated_at_utc", ""),
                    "cultural_brief": t["cultural_brief"],
                    "attempts": t["attempts"],
                    "circuit_breaker": t["circuit_breaker"],
                    "final_bundle": {
                        **fb,
                        "raw_url": _to_media_url(fb.get("raw_image_path")),
                        "alpha_url": _to_media_url(fb.get("alpha_image_path")),
                        "panel_icon_url": _to_media_url(ib.get("alpha_icon_path")),
                        "panel_icon_48_url": _to_media_url(ib.get("icon_48_path")),
                    },
                    "chat_samples_are_mock": True,
                    "chat_samples": t.get("chat_samples", []),
                    "events": [
                        {"ts": data.get("generated_at_utc", ""), "node": "done", "level": "ok", "msg": f"v4 实测基线资产（{fb.get('delivery_status')}）"}
                    ],
                }
            )
        for b in out:
            for a in b.get("attempts") or []:
                gm = a.setdefault("generation_meta", {})
                if not gm.get("raw_url"):
                    gm["raw_url"] = _to_media_url(gm.get("local_path"))
        run4 = self._load_run4_archive()
        if run4 is not None:
            out.append(run4)
        return out

    def _load_run4_archive(self) -> dict[str, Any] | None:
        """历史第 4 轮不丹用例：真实超时熔断（352.4s）。图片在 assets_run4_bhutan_breaker_evidence/。"""
        log_p = RUN4_ARCHIVE_DIR / "run_logs.json"
        if not log_p.exists():
            return None
        try:
            data = json.loads(log_p.read_text(encoding="utf-8"))
            t = next(x for x in data.get("tasks", []) if str(x.get("task_id", "")).startswith("case_c"))
        except Exception:
            return None
        attempts = copy.deepcopy(t.get("attempts") or [])
        for a in attempts:
            gm = a.setdefault("generation_meta", {})
            gm["raw_url"] = f"/media/run4/case_c_btn_circuit_breaker_try{a.get('attempt_index')}.png"
        brief = t.get("cultural_brief") or {}
        return {
            "run_id": "run4_btn_breaker",
            "task_id": t["task_id"],
            "source": "historical_run4_archive",
            "execution_mode": "live_ark",
            "status": "completed",
            "stage": "done",
            "display_title": "不丹吉祥八宝徽章（第 4 轮 · 真实熔断）",
            "region_code": brief.get("region_code", "BTN_HIMALAYA"),
            "festival": brief.get("festival", ""),
            "gift_tier": t.get("gift_tier", "High"),
            "gift_coins": t.get("gift_coins", 0),
            "render_mode": brief.get("render_mode", ""),
            "raw_idea": brief.get("raw_idea", ""),
            "total_elapsed_sec": 352.4,
            "created_at_utc": "2026-12-08T13:25:36+00:00",
            "cultural_brief": brief,
            "attempts": attempts,
            "circuit_breaker": t.get("circuit_breaker"),
            "final_bundle": build_human_handoff_bundle(t["task_id"], brief),
            "dlq_id": "DLQ-CASE_C_BTN_CIRCUIT_BREAKER",
            "gap_id": "GAP-BTN_HIMALAYA-001",
            "chat_samples_are_mock": True,
            "chat_samples": t.get("chat_samples", []),
            "events": [],
        }

    def get_bootstrap(self) -> dict[str, Any]:
        with self.lock:
            baselines = self._load_v4_baselines()
            platform_runs = copy.deepcopy(self._state["runs"])
            # Newest platform runs first, then v4 baselines
            all_runs = [_apply_display_fix(r) for r in list(reversed(platform_runs)) + baselines]
            # The 5 big gifts were produced by the CLI pipeline from one task list: show them as one batch.
            cli_ids = [r["run_id"] for r in all_runs if r.get("source") == "v4_baseline"]
            for i, r in enumerate((r for r in all_runs if r.get("source") == "v4_baseline"), start=1):
                r["batch_id"], r["batch_index"] = "cli_task_list", i
            batches = copy.deepcopy(self._state.get("batches", []))
            if cli_ids:
                batches.append({"batch_id": "cli_task_list", "title": "命令行批量 · 一张任务清单 5 单", "source": "cli", "run_ids": cli_ids})
            try:
                env = load_ark_env()
                models = {
                    "vlm": env["ARK_VLM_MODEL"],
                    "t2i": env["ARK_IMAGE_MODEL"],
                    "ark_configured": True,
                }
            except Exception:
                models = {
                    "vlm": "doubao-seed-2-1-lite-260915",
                    "t2i": "doubao-seedream-5-5-261028",
                    "ark_configured": False,
                }

            regions_meta = [
                {
                    "region_code": rc,
                    "region_name": cfg["region_name"],
                    "country_or_locale": cfg["country_or_locale"],
                    "resource_tier": cfg["resource_tier"],
                    "forbidden_motifs": cfg["forbidden_motifs"],
                    "motif_whitelist": cfg["motif_whitelist"],
                    "safe_substitution_map": cfg["safe_substitution_map"],
                }
                for rc, cfg in self.rules["regions"].items()
            ]
            return {
                "models": models,
                "global_coverage_summary": self.rules["global_coverage_summary"],
                "regions": regions_meta,
                "runs": all_runs,
                "dlq": _strip_fallback(copy.deepcopy(self._state["dlq"])),
                "batches": batches,
                "data_gaps": copy.deepcopy(self._state["data_gaps"]),
                "region_breakers": copy.deepcopy(self._state["region_breakers"]),
            }

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self.lock:
            for r in self._state["runs"]:
                if r["run_id"] == run_id:
                    return _apply_display_fix(copy.deepcopy(r))
        for b in self._load_v4_baselines():
            if b["run_id"] == run_id:
                return _apply_display_fix(b)
        return None

    def _append_event(self, run_obj: dict[str, Any], node: str, msg: str, level: str = "info") -> None:
        with self.lock:
            run_obj["stage"] = node
            run_obj["events"].append({"ts": _utc_now(), "node": node, "level": level, "msg": msg})
            self._save_state_unlocked()

    def submit_run(self, payload: dict[str, Any], synchronous: bool = False) -> dict[str, Any]:
        explicit_code = str(payload.get("region_code") or "AUTO").strip()
        region_hint = str(payload.get("region_hint") or "").strip()

        gift_tier = str(payload.get("gift_tier") or "High")
        if gift_tier not in ("Micro", "Mid", "High", "Mega"):
            gift_tier = "High"

        execution_mode = str(payload.get("execution_mode") or "live_ark")
        if execution_mode not in ("live_ark", "breaker_drill", "offline_mock_test"):
            execution_mode = "live_ark"

        raw_idea = str(payload.get("raw_idea") or "").strip()
        if not raw_idea:
            raise ValueError("raw_idea 不能为空，请输入礼物创意需求。")

        matched_preset = _match_preset_region(raw_idea, region_hint, explicit_code)
        initial_region = matched_preset or (explicit_code if explicit_code and explicit_code != "AUTO" else "AUTO_DETECT")

        run_id = f"run_{datetime.now().strftime('%H%M%S')}_{uuid.uuid4().hex[:6]}"
        display_title = str(payload.get("display_title") or raw_idea[:18]).strip()
        festival = str(payload.get("festival") or region_hint or (self.rules["regions"][matched_preset]["region_name"] if matched_preset else "全球自由文化识别")).strip()
        gift_coins = int(payload.get("gift_coins") or (10 if gift_tier == "Micro" else 8888))
        req_script = str(payload.get("required_exact_script") or "").strip()
        is_canary = bool(payload.get("is_canary", False))
        batch_id = str(payload.get("batch_id") or "") or None

        render_mode = self.rules["global_baseline"]["tier_render_modes"].get(gift_tier, "unified_micro_scene")

        run_record: dict[str, Any] = {
            "run_id": run_id,
            "task_id": run_id,
            "source": "platform_canary" if is_canary else f"platform_{execution_mode}",
            "execution_mode": execution_mode,
            "is_canary": is_canary,
            "status": "queued" if batch_id else "running",
            "stage": "queued",
            "batch_id": batch_id,
            "batch_index": payload.get("batch_index"),
            "display_title": display_title,
            "region_code": initial_region,
            "region_hint": region_hint,
            "festival": festival,
            "gift_tier": gift_tier,
            "gift_coins": gift_coins,
            "render_mode": render_mode,
            "raw_idea": raw_idea,
            "required_exact_script": req_script,
            "total_elapsed_sec": 0.0,
            "created_at_utc": _utc_now(),
            "cultural_brief": None,
            "attempts": [],
            "circuit_breaker": {"state": "CLOSED", "tripped": False, "trip_rule": "NONE"},
            "final_bundle": None,
            "dlq_id": None,
            "gap_id": None,
            "error_message": None,
            "chat_samples_are_mock": True,
            "chat_samples": [
                {"user": "Live_Viewer_01", "text": f"送出 {display_title}！当地文化氛围拉满"},
                {"user": "PK_Judge", "text": "PK 双主播人脸区完全零遮挡！"},
            ],
            "events": [
                {"ts": _utc_now(), "node": "queued", "level": "info", "msg": f"任务已创建（模式：{execution_mode}，地区：{region_hint or initial_region}，档位：{gift_tier}）"}
            ],
        }

        with self.lock:
            self._state["runs"].append(run_record)
            self._save_state_unlocked()

        if synchronous:
            self._execute_run(run_record)
            return self.get_run(run_id) or run_record

        target = self._run_batch_item if batch_id else self._execute_run
        t = threading.Thread(target=target, args=(run_record,), daemon=True)
        t.start()
        return copy.deepcopy(run_record)

    def submit_batch(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Batch order: one line per gift; orders queue up and run BATCH_CONCURRENCY at a time."""
        orders = parse_batch_lines(payload.get("lines") or payload.get("text") or "")
        if not orders:
            raise ValueError("批量下单至少需要一行需求。")
        if len(orders) > BATCH_MAX_LINES:
            raise ValueError(f"一次最多 {BATCH_MAX_LINES} 单，当前 {len(orders)} 单。")
        batch_id = f"batch_{datetime.now().strftime('%H%M%S')}_{uuid.uuid4().hex[:4]}"
        common = {k: payload[k] for k in ("gift_tier", "gift_coins", "execution_mode") if k in payload}
        batch = {"batch_id": batch_id, "created_at_utc": _utc_now(), "title": str(payload.get("title") or f"批量下单 · {len(orders)} 单"), "run_ids": []}
        with self.lock:
            self._state["batches"].insert(0, batch)
        runs = []
        for i, o in enumerate(orders, start=1):
            run = self.submit_run({**common, **o, "batch_id": batch_id, "batch_index": i})
            batch["run_ids"].append(run["run_id"])
            runs.append(run)
        with self.lock:
            self._save_state_unlocked()
        return {**copy.deepcopy(batch), "runs": runs}

    def _run_batch_item(self, run_obj: dict[str, Any]) -> None:
        with self.batch_slots:
            rc = run_obj.get("region_code")
            with self.lock:
                rb = self._state["region_breakers"].get(rc) if rc else None
                held = bool(rb and rb.get("state") == "OPEN")
                if held:
                    run_obj["status"] = "held"
                    self._save_state_unlocked()
            if held:
                self._append_event(run_obj, "human", f"「{rb.get('region_name', rc)}」已熔断，这一单先暂停、不消耗算力；该地区试跑 1 单通过后再生产。", level="warn")
                return
            with self.lock:
                run_obj["status"] = "running"
                self._save_state_unlocked()
            self._append_event(run_obj, "queued", f"批量第 {run_obj.get('batch_index')} 单开始生产（同时最多 {BATCH_CONCURRENCY} 单）")
            self._execute_run(run_obj)

    def _execute_run(self, run_obj: dict[str, Any]) -> None:
        t0 = time.time()
        run_id = run_obj["run_id"]
        run_dir = self.runs_dir / run_id
        raw_dir = run_dir / "raw"
        alpha_dir = run_dir / "alpha"
        icons_dir = run_dir / "icons"
        for d in (raw_dir, alpha_dir, icons_dir):
            d.mkdir(parents=True, exist_ok=True)

        mode = run_obj["execution_mode"]
        task_dict = {
            "task_id": run_id,
            "display_title": run_obj["display_title"],
            "region_code": run_obj["region_code"],
            "festival": run_obj["festival"],
            "gift_tier": run_obj["gift_tier"],
            "gift_coins": run_obj["gift_coins"],
            "expected_subject": run_obj["raw_idea"],
            "panel_icon_subject": f"a bold centered 3D gift tray icon representing {run_obj['display_title']}",
            "required_exact_script": run_obj["required_exact_script"],
            "raw_idea": run_obj["raw_idea"],
            "chat_samples_are_mock": True,
            "chat_samples": run_obj["chat_samples"],
        }

        try:
            # Stage 1: Agent 1 (Revision inherits parent CulturalBrief, else Hybrid Rule-Base / Dynamic VLM)
            parent_brief = run_obj.get("parent_cultural_brief")
            if run_obj.get("parent_run_id") and isinstance(parent_brief, dict):
                self._append_event(
                    run_obj,
                    "agent1",
                    f"Agent 1 继承上一版（{run_obj['parent_run_id']}）的文化企划与红线规则，注入人工修改意见（v{run_obj.get('revision_number', 2)} 精修）...",
                )
                brief = copy.deepcopy(parent_brief)
                brief["task_id"] = run_id
                brief["raw_idea"] = f"{brief.get('raw_idea', '')} | 【用户精修意见】：{run_obj.get('human_revision_feedback', '')}"
            else:
                matched_preset = _match_preset_region(
                    run_obj["raw_idea"], run_obj.get("region_hint", ""), run_obj["region_code"]
                )
                if matched_preset:
                    self._append_event(run_obj, "agent1", f"Agent 1 命中内置高敏大区 `{matched_preset}`，正在执行确定性硬规则查表...")
                    task_dict["region_code"] = matched_preset
                    agent1 = CulturalPlannerAgent(self.rules)
                    brief = agent1.run(task_dict)
                elif mode == "live_ark":
                    self._append_event(run_obj, "agent1", "Agent 1 正在自动识别需求中的目标国家/地区并动态考据当地文化意象、配色与红线禁忌...")
                    env_a1 = load_ark_env()
                    vlm_a1 = call_ark_vlm_json(
                        env=env_a1,
                        system_prompt=AGENT1_DYNAMIC_CULTURAL_PROMPT,
                        user_prompt=json.dumps(
                            {
                                "region_hint": run_obj.get("region_hint", ""),
                                "display_title": run_obj["display_title"],
                                "gift_tier": run_obj["gift_tier"],
                                "raw_idea": run_obj["raw_idea"],
                            },
                            ensure_ascii=False,
                            indent=2,
                        ),
                        max_tokens=1400,
                        temperature=0.2,
                        thinking_mode="disabled",
                    )
                    p = vlm_a1["parsed"]
                    rc_slug = re.sub(r"[^A-Za-z0-9_]+", "_", str(p.get("region_code") or "GLOBAL_CUSTOM")).strip("_").upper() or "GLOBAL_CUSTOM"
                    brief = {
                        "agent_type": "dynamic_vlm_cultural_planner",
                        "task_id": run_id,
                        "region_code": rc_slug,
                        "region_name": str(p.get("region_name") or run_obj.get("region_hint") or rc_slug),
                        "country_or_locale": str(p.get("country_or_locale") or rc_slug),
                        "resource_tier": str(p.get("resource_tier") or "high_resource"),
                        "strict_single_mesh": False,
                        "strict_min_interior_holes": 0,
                        "gift_tier": run_obj["gift_tier"],
                        "render_mode": run_obj["render_mode"],
                        "festival": str(p.get("festival") or p.get("region_name") or run_obj["festival"]),
                        "raw_idea": run_obj["raw_idea"],
                        "expected_subject": str(p.get("expected_subject") or run_obj["raw_idea"]),
                        "panel_icon_subject": str(p.get("panel_icon_subject") or f"a bold 3D icon for {run_obj['display_title']}"),
                        "required_exact_script": run_obj["required_exact_script"],
                        "motif_whitelist": list(p.get("motif_whitelist") or []),
                        "forbidden_motifs": list(p.get("forbidden_motifs") or []),
                        "safe_substitution_map": dict(p.get("safe_substitution_map") or {}),
                        "color_palette": dict(p.get("color_palette") or {"primary": "#1E3A5F", "secondary": "#B8860B", "accent": "#F6D365", "description": "在地文化配色"}),
                        "vfx_preset": str(p.get("vfx_preset") or "golden_stardust"),
                    }
                else:
                    self._append_event(run_obj, "agent1", "Agent 1 正在根据自由文本动态构建本地测试 CulturalBrief...")
                    brief = _build_offline_dynamic_brief(
                        task_id=run_id,
                        raw_idea=run_obj["raw_idea"],
                        region_hint=run_obj.get("region_hint", ""),
                        gift_tier=run_obj["gift_tier"],
                        render_mode=run_obj["render_mode"],
                        display_title=run_obj["display_title"],
                        required_exact_script=run_obj["required_exact_script"],
                    )

            with self.lock:
                run_obj["region_code"] = brief["region_code"]
                run_obj["festival"] = brief["festival"]
                run_obj["cultural_brief"] = brief
                if brief["region_code"] not in self._state["region_breakers"]:
                    self._state["region_breakers"][brief["region_code"]] = {
                        "region_code": brief["region_code"],
                        "region_name": brief["region_name"],
                        "resource_tier": brief["resource_tier"],
                        "state": "CLOSED",
                        "note": "动态识别新增大区 · 正常通电运行",
                        "updated_at_utc": _utc_now(),
                    }
                self._save_state_unlocked()
            self._append_event(
                run_obj,
                "agent1",
                f"Agent 1 ({brief['agent_type']}) 完成：识别地区 `{brief['country_or_locale']}` (`{brief['region_code']}`)，路由至 `{brief['render_mode']}`，注入 {len(brief['motif_whitelist'])} 项当地特征意象与 {len(brief['forbidden_motifs'])} 条禁忌红线。",
                level="ok",
            )

            if mode == "offline_mock_test":
                self._run_offline_mock(run_obj, brief, raw_dir, alpha_dir, icons_dir, t0)
                return

            if mode == "breaker_drill":
                self._run_breaker_drill(run_obj, brief, raw_dir, alpha_dir, icons_dir, t0)
                return

            # Live Volcano Ark Real Execution
            env = load_ark_env()
            agent2 = AssetGeneratorAgent(env, self.rules)
            agent3 = QualityGateAgent(env, self.rules)
            breaker_hub = CircuitBreakerHub(max_retries=3, phash_threshold=0.92, timeout_sec=300.0)
            agent4 = VFXPackagerAgent(env, self.rules)

            history_reports: list[dict[str, Any]] = []
            repair_feedback: dict[str, Any] | None = None
            ref_img_path: Path | None = None
            override_hint: str | None = None
            if run_obj.get("parent_run_id"):
                fb_txt = str(run_obj.get("human_revision_feedback") or "").strip()
                prev_rc = run_obj.get("prev_render_command") or {}
                repair_feedback = {
                    "error_code": "HUMAN_REVISION_REQUEST",
                    "previous_image_prompt": prev_rc.get("image_prompt", ""),
                    "human_revision_feedback": fb_txt,
                    "repair_instruction": (
                        f"用户基于上一版图提出定向精修意见：{fb_txt}。"
                        "请严格保留上一版整体优秀构图、当地文化特征与顶部 28% 纯黑夜空，精准落实用户要求的元素与材质质感修改，"
                        "并继续严格遵守红线禁忌（如修改意见中出现违禁词，须按红线状态机脱敏替换）。"
                    ),
                }
                if run_obj.get("use_prev_as_reference") and run_obj.get("prev_raw_path_str"):
                    cand_ref = Path(run_obj["prev_raw_path_str"])
                    if cand_ref.exists():
                        ref_img_path = cand_ref
                        override_hint = (
                            "Use the attached previous-version 2K render as the visual layout and composition anchor. "
                            "Keep the camera angle, main stage alignment, authentic local culture, and completely empty "
                            "pitch-black #000000 upper 28% night sky, while precisely executing the user's requested "
                            f"element and material upgrades: {fb_txt}"
                        )
            prev_phash: str | None = None
            breaker_result: dict[str, Any] = {"state": "CLOSED", "tripped": False, "trip_rule": "NONE"}
            final_bundle: dict[str, Any] | None = None

            for attempt_idx in range(1, 4):
                if attempt_idx > 1:
                    pre_chk = breaker_hub.check_pre_attempt_budget(
                        brief["region_code"], round(time.time() - t0, 2), est_next_round_sec=95.0
                    )
                    if pre_chk["tripped"]:
                        breaker_result = pre_chk
                        self._append_event(run_obj, "breaker", f"事前预算熔断触发：{pre_chk['trip_rule']}", level="error")
                        break

                raw_path = raw_dir / f"{run_id}_try{attempt_idx}.png"
                cand_alpha = alpha_dir / f"_cand_{run_id}_try{attempt_idx}.png"

                ref_note = "（已挂载上一版 2K 原图作图生图参考垫图）" if ref_img_path else ""
                self._append_event(run_obj, "agent2", f"[第 {attempt_idx} 轮] Agent 2 正在扫描红线、落实修改意见并调用 Seedream 5.5 出图{ref_note}...")
                gen_out = agent2.run(
                    brief=brief,
                    attempt_index=attempt_idx,
                    raw_out_path=raw_path,
                    repair_feedback=repair_feedback,
                    reference_image_path=ref_img_path,
                    prompt_override_hint=override_hint,
                )
                rc = gen_out["render_command"]
                if rc.get("compliance_status") == "INTERCEPTED_AND_REWRITTEN":
                    self._append_event(
                        run_obj,
                        "agent2",
                        f"⚠️ 红线拦截并脱敏改写：命中 {'; '.join(rc.get('violation_intercepted') or [])} -> 改写为「{rc.get('sanitized_subject_zh')}」",
                        level="warn",
                    )
                else:
                    self._append_event(run_obj, "agent2", f"[第 {attempt_idx} 轮] Seedream 2K 原图生成完成（耗时 {gen_out['generation_meta']['elapsed_sec']}s）。", level="ok")

                self._append_event(run_obj, "agent3", f"[第 {attempt_idx} 轮] Agent 3 正在执行 VLM 双审 + 盲审 OCR + 像素级 PK 安全区校验...")
                q_report = agent3.run(
                    brief=brief,
                    raw_path=raw_path,
                    candidate_alpha_path=cand_alpha,
                    attempt_index=attempt_idx,
                    prev_phash=prev_phash,
                )
                prev_phash = q_report["phash_hex"]
                history_reports.append(q_report)

                elapsed_now = round(time.time() - t0, 2)
                breaker_result = breaker_hub.evaluate(
                    region_code=brief["region_code"],
                    attempt_index=attempt_idx,
                    elapsed_sec=elapsed_now,
                    history_reports=history_reports,
                )

                att_record = {
                    "attempt_index": attempt_idx,
                    "render_command": rc,
                    "generation_meta": {
                        **gen_out["generation_meta"],
                        "raw_url": _to_media_url(gen_out["generation_meta"]["local_path"]),
                    },
                    "quality_report": q_report,
                    "breaker_eval": breaker_result,
                }
                with self.lock:
                    run_obj["attempts"].append(att_record)
                    run_obj["circuit_breaker"] = breaker_result
                    self._save_state_unlocked()

                if q_report["decision"] == "PASS":
                    self._append_event(
                        run_obj,
                        "agent3",
                        f"[第 {attempt_idx} 轮] Agent 3 双审 PASS（PK 人脸遮挡 {q_report['safe_zone_audit'].get('pk_face_opaque_intrusion', 0.0)*100:.1f}%）。",
                        level="ok",
                    )
                    self._append_event(run_obj, "agent4", "Agent 4 正在执行顶部 C1 余弦软羽化 & 生成独立 48×48px 托盘图标...")
                    final_alpha = alpha_dir / f"{run_id}_alpha.png"
                    shutil.copyfile(cand_alpha, final_alpha)
                    cand_alpha.unlink(missing_ok=True)
                    final_bundle = agent4.run(
                        brief=brief,
                        raw_path=raw_path,
                        alpha_path=final_alpha,
                        quality_report=q_report,
                        delivery_status="PASSED_PRODUCTION",
                        probe_layer_decomp=False,
                        layers_dir=None,
                        render_command=rc,
                        asset_generator=agent2,
                        icons_dir=icons_dir,
                    )
                    break

                cand_alpha.unlink(missing_ok=True)
                self._append_event(
                    run_obj,
                    "breaker",
                    f"[第 {attempt_idx} 轮] 质检未通过 ({q_report['error_code']}) -> 断路器裁决：{breaker_result['state']} ({breaker_result['trip_rule']})",
                    level="warn",
                )
                if breaker_result["tripped"]:
                    break

                repair_feedback = {
                    "error_code": q_report["error_code"],
                    "error_fingerprint": q_report["error_fingerprint"],
                    "repair_instruction": q_report["repair_instruction"],
                    "safe_zone_audit": q_report["safe_zone_audit"],
                }

            # Circuit breaker tripped -> no automatic delivery: human queue + data-gap record
            if final_bundle is None and breaker_result.get("tripped"):
                self._append_event(run_obj, "handoff", f"⚡ 断路器熔断（{breaker_result['trip_rule']}）-> 这一单不自动交付，转人工处理，并记录这个地区缺什么数据", level="error")
                final_bundle = build_human_handoff_bundle(run_id, brief)
                self._register_dlq_and_gap(run_obj, brief, breaker_result)

            self._finalize_run(run_obj, final_bundle, t0)

        except FatalArkBillingOrAuthError as exc:
            self._append_event(run_obj, "failed", f"火山方舟鉴权/余额异常（不可重试）：{exc}", level="error")
            with self.lock:
                run_obj["status"] = "failed"
                run_obj["error_message"] = str(exc)
                run_obj["total_elapsed_sec"] = round(time.time() - t0, 2)
                self._save_state_unlocked()
        except Exception as exc:
            self._append_event(run_obj, "failed", f"管线运行异常：{exc}", level="error")
            with self.lock:
                run_obj["status"] = "failed"
                run_obj["error_message"] = str(exc)
                run_obj["total_elapsed_sec"] = round(time.time() - t0, 2)
                self._save_state_unlocked()

    def _run_offline_mock(
        self,
        run_obj: dict[str, Any],
        brief: dict[str, Any],
        raw_dir: Path,
        alpha_dir: Path,
        icons_dir: Path,
        t0: float,
    ) -> None:
        """Fast deterministic offline run for unit tests & Canary tests without external API calls."""
        run_id = run_obj["run_id"]
        raw_path = raw_dir / f"{run_id}_try1.png"
        alpha_path = alpha_dir / f"{run_id}_alpha.png"
        raw_icon = raw_dir / f"{run_id}_panel_icon_raw.png"
        alpha_icon = icons_dir / f"{run_id}_panel_icon_alpha.png"
        icon_48 = icons_dir / f"{run_id}_panel_icon_48.png"

        _make_synthetic_png(raw_path, (30, 90, 120))
        _make_synthetic_icon(raw_icon, (246, 200, 75))

        sz_cfg = self.rules["global_baseline"]["safe_zone_9x16"]
        if brief["render_mode"] == "unified_micro_scene":
            matte = apply_top_feather_gradient(raw_path, alpha_path, out_size=(1080, 1024), top_clear_ratio=sz_cfg["top_clear_ratio"], top_feather_ratio=sz_cfg["top_feather_ratio"])
            sz = evaluate_pk_micro_scene_safe_zone(alpha_path, gift_tier=brief["gift_tier"], rules_baseline=self.rules["global_baseline"])
        else:
            matte = extract_clean_alpha_png(raw_path, alpha_path)
            sz = {"is_within_safe_zone": True, "fail_reason": "NONE", "pk_face_opaque_intrusion": 0.0, "upper_48_opaque_intrusion": 0.0, "viewport_anchor": self.rules["global_baseline"]["tier_anchors"]["Micro"]}

        icon_matte = extract_clean_alpha_png(raw_icon, alpha_icon)
        icon_audit = evaluate_panel_icon_readability(alpha_icon, out_48_path=icon_48)

        rc = {
            "task_id": run_id,
            "attempt_index": 1,
            "render_mode": brief["render_mode"],
            "compliance_status": "PASS",
            "violation_intercepted": [],
            "sanitized_subject_zh": run_obj["display_title"],
            "sanitized_subject_en": run_obj["display_title"],
            "image_prompt": f"[OFFLINE_MOCK_TEST] {run_obj['raw_idea']}",
            "material_specs": ["Opaque glazed ceramic", "24K brushed gold"],
            "color_hex": ["#1E3A5F", "#F6D365", "#0F766E"],
            "self_audit_flags": {"religion_redline_checked": True, "pk_top_sky_reserved": True},
        }
        qr = {
            "task_id": run_id,
            "attempt_index": 1,
            "decision": "PASS",
            "error_code": "NONE",
            "error_fingerprint": "NONE",
            "root_cause_category": "NONE",
            "vlm_audit": {"geometry_integrity_score": 5, "commercial_3d_quality_score": 5, "readability_48px_score": 5, "cultural_accurate": True, "style_compliant": True, "cultural_redline_clean": True, "detected_defects": [], "vlm_decision": "PASS"},
            "safe_zone_audit": sz,
            "matte_info": matte,
            "major_parts_count": 1,
            "phash_hex": "0000000000000000",
            "phash_similarity_prev": 0.0,
            "repair_instruction": "",
        }
        raw_rel = _safe_rel(raw_path, self.runs_dir)
        alpha_rel = _safe_rel(alpha_path, self.runs_dir)
        raw_icon_rel = _safe_rel(raw_icon, self.runs_dir)
        alpha_icon_rel = _safe_rel(alpha_icon, self.runs_dir)
        icon_48_rel = _safe_rel(icon_48, self.runs_dir)
        with self.lock:
            run_obj["attempts"].append(
                {
                    "attempt_index": 1,
                    "render_command": rc,
                    "generation_meta": {"local_path": raw_rel, "raw_url": _to_media_url(raw_rel), "elapsed_sec": 0.05},
                    "quality_report": qr,
                    "breaker_eval": {"state": "CLOSED", "tripped": False, "trip_rule": "NONE"},
                }
            )
            self._save_state_unlocked()

        final_bundle = {
            "task_id": run_id,
            "render_mode": brief["render_mode"],
            "delivery_status": "PASSED_PRODUCTION",
            "raw_image_path": raw_rel,
            "alpha_image_path": alpha_rel,
            "matte_info": matte,
            "panel_icon_bundle": {
                "raw_icon_path": raw_icon_rel,
                "alpha_icon_path": alpha_icon_rel,
                "icon_48_path": icon_48_rel,
                "matte_info": icon_matte,
                "readability_audit": icon_audit,
            },
            "viewport_9x16_anchor": sz["viewport_anchor"],
            "vfx_runtime": {"preset": brief.get("vfx_preset", "golden_stardust")},
        }
        self._finalize_run(run_obj, final_bundle, t0)

    def _run_breaker_drill(
        self,
        run_obj: dict[str, Any],
        brief: dict[str, Any],
        raw_dir: Path,
        alpha_dir: Path,
        icons_dir: Path,
        t0: float,
    ) -> None:
        """
        Deterministic Fault-Injection Drill exercising the REAL CircuitBreakerHub:
        2 consecutive ERR_CULTURAL_INACCURATE failures -> RULE_2_DUPLICATE_ERROR_FINGERPRINT OPEN
        -> L1 Fallback -> L2 Human DLQ -> L3 Data Gap Manifest -> Region set to OPEN.
        """
        run_id = run_obj["run_id"]
        breaker_hub = CircuitBreakerHub(max_retries=3, phash_threshold=0.92, timeout_sec=300.0)
        history_reports: list[dict[str, Any]] = []
        breaker_result: dict[str, Any] = {"state": "CLOSED", "tripped": False, "trip_rule": "NONE"}

        for attempt_idx in (1, 2):
            self._append_event(run_obj, "agent2", f"[熔断演练 Try {attempt_idx}] Agent 2 生成低资源候选图（故障注入演练）...")
            raw_p = raw_dir / f"{run_id}_try{attempt_idx}.png"
            # Reuse authentic Run 4 failed image if BTN_HIMALAYA so reviewer sees real failure visuals
            run4_src = existing_file(RUN4_ARCHIVE_DIR / f"case_c_btn_circuit_breaker_try{attempt_idx}.png")
            if run4_src is not None:
                Image.open(run4_src).convert("RGB").save(raw_p)
            else:
                _make_synthetic_png(raw_p, (120, 40, 40))

            qr = {
                "task_id": run_id,
                "attempt_index": attempt_idx,
                "decision": "FAIL",
                "error_code": "ERR_CULTURAL_INACCURATE",
                "error_fingerprint": f"ERR_CULTURAL_INACCURATE:{brief['region_code']}",
                "root_cause_category": "CAT_CULTURAL_OR_TOPOLOGY_FAILURE",
                "vlm_audit": {
                    "geometry_integrity_score": 4,
                    "commercial_3d_quality_score": 4,
                    "readability_48px_score": 4,
                    "cultural_accurate": False,
                    "style_compliant": True,
                    "cultural_redline_clean": True,
                    "detected_defects": [
                        f"[故障注入演练 Try {attempt_idx}] 低资源文化符号/宗喀语铭文核验未通过（缺失标准法器或笔画畸变）"
                    ],
                    "vlm_decision": "FAIL",
                    "vlm_error_code": "ERR_CULTURAL_INACCURATE",
                },
                "safe_zone_audit": {"is_within_safe_zone": True, "fail_reason": "NONE", "pk_face_opaque_intrusion": 0.0, "upper_48_opaque_intrusion": 0.0, "viewport_anchor": self.rules["global_baseline"]["tier_anchors"]["High"]},
                "major_parts_count": 1,
                "phash_hex": "a1b2c3d4e5f60708",
                "phash_similarity_prev": 0.0 if attempt_idx == 1 else 0.88,
                "repair_instruction": "低资源文化符号校验失败，请修正缺失法器与文字笔画。",
            }
            history_reports.append(qr)
            breaker_result = breaker_hub.evaluate(
                region_code=brief["region_code"],
                attempt_index=attempt_idx,
                elapsed_sec=round(time.time() - t0, 2) + attempt_idx * 45.0,
                history_reports=history_reports,
            )
            rel_raw = _safe_rel(raw_p, self.runs_dir)
            with self.lock:
                run_obj["attempts"].append(
                    {
                        "attempt_index": attempt_idx,
                        "render_command": {
                            "task_id": run_id,
                            "attempt_index": attempt_idx,
                            "render_mode": brief["render_mode"],
                            "compliance_status": "PASS",
                            "violation_intercepted": [],
                            "sanitized_subject_zh": run_obj["display_title"],
                            "image_prompt": f"[BREAKER_DRILL Try {attempt_idx}] {run_obj['raw_idea']}",
                        },
                        "generation_meta": {"local_path": rel_raw, "raw_url": _to_media_url(rel_raw), "elapsed_sec": 0.1},
                        "quality_report": qr,
                        "breaker_eval": breaker_result,
                    }
                )
                run_obj["circuit_breaker"] = breaker_result
                self._save_state_unlocked()

            self._append_event(
                run_obj,
                "breaker",
                f"[Try {attempt_idx}] 质检 FAIL (`ERR_CULTURAL_INACCURATE`) -> 断路器状态：`{breaker_result['state']}`（{breaker_result['trip_rule']}）",
                level="error" if breaker_result["tripped"] else "warn",
            )
            if breaker_result["tripped"]:
                break

        # Breaker tripped -> human handoff + data-gap record (no automatic delivery)
        self._append_event(run_obj, "handoff", "⚡ 断路器熔断 -> 这一单转人工处理，已记录这个地区缺什么数据", level="error")
        final_bundle = build_human_handoff_bundle(run_id, brief)
        self._register_dlq_and_gap(run_obj, brief, breaker_result)
        self._finalize_run(run_obj, final_bundle, t0)

    def _register_dlq_and_gap(
        self,
        run_obj: dict[str, Any],
        brief: dict[str, Any],
        breaker_result: dict[str, Any],
    ) -> None:
        run_id = run_obj["run_id"]
        dlq_id = f"DLQ-{run_id.upper()}"
        gap_id = f"GAP-{brief['region_code']}-{run_id[-6:].upper()}"
        last_q = run_obj["attempts"][-1]["quality_report"]

        dlq_item = {
            "dlq_id": dlq_id,
            "run_id": run_id,
            "source": run_obj["source"],
            "timestamp_utc": _utc_now(),
            "region_code": brief["region_code"],
            "display_title": run_obj["display_title"],
            "raw_idea": brief["raw_idea"],
            "trip_rule": breaker_result["trip_rule"],
            "trip_reason": breaker_result["reason"],
            "failed_attempts": len(run_obj["attempts"]),
            "last_error_fingerprint": last_q["error_fingerprint"],
            "last_root_cause_category": last_q.get("root_cause_category"),
            "failed_image_urls": [a["generation_meta"]["raw_url"] for a in run_obj["attempts"]],
            "delivery_status": HUMAN_HANDOFF_STATUS,
            "assigned_action": "人工 3D 设计师接手这一单",
            "status": "PENDING_HUMAN",
            "human_notes": "",
            "replacement_alpha_url": None,
            "updated_at_utc": _utc_now(),
        }
        gap_item = {
            "gap_id": gap_id,
            "run_id": run_id,
            "source": run_obj["source"],
            "region_code": brief["region_code"],
            "country_or_locale": brief["country_or_locale"],
            "failure_root_cause": last_q["error_code"],
            "missing_visual_concepts": derive_missing_visual_concepts(brief, run_obj["attempts"]),
            "curation_target_count": 200,
            "re_enable_policy": "HALF-OPEN 金丝雀单样本试跑过审后自动恢复 CLOSED",
            "lora_status": "GAP_LOGGED",
            "updated_at_utc": _utc_now(),
        }
        with self.lock:
            self._state["dlq"].insert(0, dlq_item)
            self._state["data_gaps"].insert(0, gap_item)
            self._state["region_breakers"][brief["region_code"]] = {
                "region_code": brief["region_code"],
                "region_name": brief["region_name"],
                "resource_tier": brief["resource_tier"],
                "state": "OPEN",
                "note": f"已由 {run_id} 触发 {breaker_result['trip_rule']} 熔断，等待人工处置与补数据复通",
                "updated_at_utc": _utc_now(),
            }
            run_obj["dlq_id"] = dlq_id
            run_obj["gap_id"] = gap_id
            self._save_state_unlocked()

    def _finalize_run(self, run_obj: dict[str, Any], final_bundle: dict[str, Any] | None, t0: float) -> None:
        if final_bundle is not None:
            ib = final_bundle.get("panel_icon_bundle") or {}
            final_bundle["raw_url"] = _to_media_url(final_bundle.get("raw_image_path"))
            final_bundle["alpha_url"] = _to_media_url(final_bundle.get("alpha_image_path"))
            final_bundle["panel_icon_url"] = _to_media_url(ib.get("alpha_icon_path"))
            final_bundle["panel_icon_48_url"] = _to_media_url(ib.get("icon_48_path"))

        with self.lock:
            run_obj["final_bundle"] = final_bundle
            run_obj["status"] = "completed"
            run_obj["total_elapsed_sec"] = round(time.time() - t0, 2)

            # If this was a HALF-OPEN Canary run, transition region breaker automatically
            if run_obj.get("is_canary"):
                rc = run_obj["region_code"]
                passed = final_bundle is not None and final_bundle.get("delivery_status") == "PASSED_PRODUCTION"
                if passed:
                    self._state["region_breakers"][rc]["state"] = "CLOSED"
                    self._state["region_breakers"][rc]["note"] = f"HALF-OPEN 金丝雀试跑 ({run_obj['run_id']}) 已过审，大区恢复全量自动生产！"
                    self._state["region_breakers"][rc]["updated_at_utc"] = _utc_now()
                    for g in self._state["data_gaps"]:
                        if g["region_code"] == rc and g["lora_status"] in ("GAP_LOGGED", "DATA_CURATED"):
                            g["lora_status"] = "CANARY_PASSED"
                            g["updated_at_utc"] = _utc_now()
                else:
                    self._state["region_breakers"][rc]["state"] = "OPEN"
                    self._state["region_breakers"][rc]["note"] = f"HALF-OPEN 金丝雀试跑 ({run_obj['run_id']}) 未通过，退回 OPEN 熔断保护。"
                    self._state["region_breakers"][rc]["updated_at_utc"] = _utc_now()

            self._save_state_unlocked()

        status_str = final_bundle.get("delivery_status") if final_bundle else "NO_BUNDLE"
        self._append_event(run_obj, "done", f"全流程结束：{status_str}（总耗时 {run_obj['total_elapsed_sec']}s）", level="ok" if status_str == "PASSED_PRODUCTION" else "warn")

    def handle_dlq_action(
        self,
        dlq_id: str,
        action: str,
        human_notes: str = "",
        replacement_png_b64: str | None = None,
    ) -> dict[str, Any]:
        status_map = {
            "assign_designer": "DESIGNER_ASSIGNED",
            "resolve_approved": "RESOLVED_APPROVED",
            "reject_archived": "REJECTED_ARCHIVED",
        }
        if action not in status_map:
            raise ValueError(f"Unsupported DLQ action: {action}")

        with self.lock:
            target = next((x for x in self._state["dlq"] if x["dlq_id"] == dlq_id), None)
            if target is None:
                raise KeyError(f"DLQ item not found: {dlq_id}")

            if replacement_png_b64:
                b64_clean = replacement_png_b64.split(",", 1)[-1]
                out_dir = self.runs_dir / "manual_overrides"
                out_dir.mkdir(parents=True, exist_ok=True)
                out_file = out_dir / f"{dlq_id}_manual.png"
                out_file.write_bytes(base64.b64decode(b64_clean))
                rel_p = _safe_rel(out_file, self.runs_dir)
                target["replacement_alpha_url"] = _to_media_url(rel_p)

            target["status"] = status_map[action]
            target["human_notes"] = human_notes.strip() or target.get("human_notes", "")
            target["updated_at_utc"] = _utc_now()
            self._save_state_unlocked()
            return copy.deepcopy(target)

    def mark_gap_curated(self, gap_id: str) -> dict[str, Any]:
        with self.lock:
            target = next((g for g in self._state["data_gaps"] if g["gap_id"] == gap_id), None)
            if target is None:
                raise KeyError(f"Data gap not found: {gap_id}")
            target["lora_status"] = "DATA_CURATED"
            target["updated_at_utc"] = _utc_now()
            self._save_state_unlocked()
            return copy.deepcopy(target)

    def submit_revision(
        self,
        parent_run_id: str,
        revision_feedback: str,
        use_prev_as_reference: bool = True,
        execution_mode: str | None = None,
        synchronous: bool = False,
    ) -> dict[str, Any]:
        parent = self.get_run(parent_run_id)
        if parent is None:
            raise KeyError(f"Parent run not found: {parent_run_id}")
        fb_txt = str(revision_feedback or "").strip()
        if not fb_txt:
            raise ValueError("修改意见不能为空，请描述你希望调整的元素或质感。")

        rev_num = int(parent.get("revision_number") or 1) + 1
        base_title = re.sub(r"\s*\(v\d+\s*精修\)\s*$", "", str(parent.get("display_title") or "未命名礼物")).strip()
        display_title = f"{base_title} (v{rev_num} 精修)"

        p_fb = parent.get("final_bundle") or {}
        p_raw_rel = p_fb.get("raw_image_path")
        prev_raw_abs: Path | None = None
        if p_raw_rel:
            cand1 = PART2_DIR / p_raw_rel
            cand2 = self.runs_dir / p_raw_rel.replace("assets/platform_runs/", "", 1)
            prev_raw_abs = existing_file(cand1) or existing_file(cand2)

        parent_raw_url = p_fb.get("alpha_url") or p_fb.get("raw_url")
        p_attempts = parent.get("attempts") or []
        prev_rc = p_attempts[-1].get("render_command") if p_attempts else {}

        mode = execution_mode or ("offline_mock_test" if parent.get("execution_mode") == "offline_mock_test" else "live_ark")
        run_id = f"rev_{datetime.now().strftime('%H%M%S')}_{uuid.uuid4().hex[:6]}"

        run_record: dict[str, Any] = {
            "run_id": run_id,
            "task_id": run_id,
            "source": "platform_revision",
            "execution_mode": mode,
            "is_canary": False,
            "parent_run_id": parent_run_id,
            "parent_raw_url": parent_raw_url,
            "parent_cultural_brief": copy.deepcopy(parent.get("cultural_brief")),
            "prev_raw_path_str": str(prev_raw_abs) if prev_raw_abs else None,
            "prev_render_command": copy.deepcopy(prev_rc),
            "revision_number": rev_num,
            "human_revision_feedback": fb_txt,
            "use_prev_as_reference": bool(use_prev_as_reference),
            "status": "running",
            "stage": "queued",
            "display_title": display_title,
            "region_code": parent.get("region_code", "AUTO"),
            "region_hint": parent.get("region_hint", ""),
            "festival": parent.get("festival", ""),
            "gift_tier": parent.get("gift_tier", "High"),
            "gift_coins": parent.get("gift_coins", 8888),
            "render_mode": parent.get("render_mode", "unified_micro_scene"),
            "raw_idea": f"{parent.get('raw_idea', '')} | 【v{rev_num} 人工精修意见】：{fb_txt}",
            "required_exact_script": parent.get("required_exact_script", ""),
            "total_elapsed_sec": 0.0,
            "created_at_utc": _utc_now(),
            "cultural_brief": None,
            "attempts": [],
            "circuit_breaker": {"state": "CLOSED", "tripped": False, "trip_rule": "NONE"},
            "final_bundle": None,
            "dlq_id": None,
            "gap_id": None,
            "error_message": None,
            "chat_samples_are_mock": True,
            "chat_samples": copy.deepcopy(parent.get("chat_samples") or []),
            "events": [
                {
                    "ts": _utc_now(),
                    "node": "queued",
                    "level": "info",
                    "msg": f"已创建 v{rev_num} 精修迭代任务（基于 {parent_run_id}，图生图参考垫图={'开启' if use_prev_as_reference else '关闭'}）：{fb_txt}",
                }
            ],
        }

        with self.lock:
            self._state["runs"].append(run_record)
            self._save_state_unlocked()

        if synchronous:
            self._execute_run(run_record)
            return self.get_run(run_id) or run_record

        t = threading.Thread(target=self._execute_run, args=(run_record,), daemon=True)
        t.start()
        return copy.deepcopy(run_record)

    def trigger_canary_run(
        self,
        region_code: str,
        execution_mode: str = "live_ark",
        synchronous: bool = False,
    ) -> dict[str, Any]:
        with self.lock:
            if region_code not in self._state["region_breakers"] and region_code not in self.rules["regions"]:
                raise ValueError(f"Unsupported region_code: {region_code}")
            if region_code not in self._state["region_breakers"]:
                cfg = self.rules["regions"][region_code]
                self._state["region_breakers"][region_code] = {
                    "region_code": region_code,
                    "region_name": cfg["region_name"],
                    "resource_tier": cfg["resource_tier"],
                    "state": "HALF_OPEN",
                    "note": "",
                    "updated_at_utc": _utc_now(),
                }
            self._state["region_breakers"][region_code]["state"] = "HALF_OPEN"
            self._state["region_breakers"][region_code]["note"] = "正在执行 HALF-OPEN 金丝雀 1 单试跑验证..."
            self._state["region_breakers"][region_code]["updated_at_utc"] = _utc_now()
            self._save_state_unlocked()

        if region_code in self.rules["regions"]:
            region_name = self.rules["regions"][region_code]["region_name"]
        else:
            region_name = self._state["region_breakers"][region_code]["region_name"]
        # Canary = re-run the order that tripped the breaker in this region (after data was补齐)
        with self.lock:
            last_dlq = next((d for d in self._state["dlq"] if d.get("region_code") == region_code and d.get("raw_idea")), None)
        canary_idea = (last_dlq or {}).get("raw_idea") or f"{region_name} 代表性节日礼物，单一对称发光 3D 主体悬浮于微场景舞台"

        return self.submit_run(
            {
                "region_code": region_code,
                "region_hint": region_name,
                "festival": f"{region_name} · 金丝雀复通验证",
                "gift_tier": "High",
                "gift_coins": 8888,
                "display_title": f"{region_code} 金丝雀复通单",
                "raw_idea": f"试跑 1 单（补齐数据后复测熔断单）：{canary_idea}",
                "execution_mode": execution_mode,
                "is_canary": True,
            },
            synchronous=synchronous,
        )
