"""
End-to-End Multi-Agent Gift Pipeline Runner (Real Ark VLM + Seedream 5.5 Execution).
Supports `--only task1,task2` to re-run selected tasks while preserving completed tasks
from `assets/run_logs.json`, and gracefully halts on HTTP 401/402/403 billing errors.
"""

from __future__ import annotations

import argparse
import json
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agents import (
    AGENT2_SYSTEM_PROMPT,
    AssetGeneratorAgent,
    CircuitBreakerHub,
    CulturalPlannerAgent,
    FatalArkBillingOrAuthError,
    PART2_DIR,
    QualityGateAgent,
    VFXPackagerAgent,
    call_ark_seedream,
    derive_missing_visual_concepts,
    load_ark_env,
    load_cultural_rules,
    HUMAN_HANDOFF_STATUS,
    build_human_handoff_bundle,
)

ASSETS_DIR = PART2_DIR / "assets"
RAW_DIR = ASSETS_DIR / "raw"
ALPHA_DIR = ASSETS_DIR / "alpha"
ICONS_DIR = ASSETS_DIR / "icons"
LAYERS_DIR = ASSETS_DIR / "layers"
PREVIEW_WEB_DIR = PART2_DIR / "preview_web"


TASKS: list[dict[str, Any]] = [
    {
        "task_id": "case_a1_mena",
        "case_group": "Case A · 高价位一体微场景 (MENA)",
        "display_title": "斋月金翼猎隼降临",
        "region_code": "MENA_RAMADAN",
        "festival": "Ramadan (斋月 · 12,000 Coins 大礼物)",
        "gift_tier": "High",
        "gift_coins": 12000,
        "expected_subject": "a majestic golden-winged Arabian falcon descending through a luminous golden crescent-and-star archway over a desert oasis micro-scene",
        "panel_icon_subject": "a bold golden-winged Arabian falcon head crest badge with emerald and gold rim",
        "raw_idea": (
            "中东斋月顶奢 3D 一体微场景大礼物《金翼猎隼降临》：一只威严写实风格的金色羽翼阿拉伯猎隼展开双翼俯冲穿过"
            "华丽的金色星月拱门与绿洲砂岩阶梯微场景舞台，四周星尘与暖金色体积光环绕；严格不加拟人化卡通五官，"
            "舞台主体紧凑聚拢在画面下半部 72%，顶部 28% 为纯净深黑夜空以支持 PK 双主播零遮挡软羽化"
        ),
        "chat_samples_are_mock": True,
        "chat_samples": [
            {"user": "Layla_DXB", "text": "Ramadan Kareem! Golden Falcon grand entrance ✨🦅"},
            {"user": "Omar_Cairo", "text": "这个金翼猎隼微场景质感拉满，完全不挡 PK 主播脸！"},
            {"user": "Noor_99", "text": "Unreal 3D gold feathers & oasis stage!"},
        ],
    },
    {
        "task_id": "case_a2_latam",
        "case_group": "Case A · 高价位一体微场景 (LATAM)",
        "display_title": "亡灵节万寿菊灵兽降临",
        "region_code": "LATAM_DIA_MUERTOS",
        "festival": "Día de Muertos (亡灵节 · 9,999 Coins 大礼物)",
        "gift_tier": "High",
        "gift_coins": 9999,
        "expected_subject": "a glowing neon-orange marigold Alebrije winged spirit creature leaping from a candlelit Mexican stone plaza micro-scene stage",
        "panel_icon_subject": "a vibrant marigold-orange and turquoise Alebrije winged spirit head medallion",
        "raw_idea": (
            "墨西哥亡灵节 3D 一体微场景大礼物《万寿菊灵兽降临》：一只彩绘发光的墨西哥传统阿莱布里赫（Alebrije）"
            "飞翼灵兽从点满暖黄蜡烛、堆满橙色万寿菊花瓣与剪纸花纹的石砌小广场微场景中腾跃而起，绚丽暖橙与品红霓虹辉光四溢，"
            "喜庆神圣无恐怖元素；微场景与灵兽落在下半部 72%，顶部 28% 纯黑夜空便于软羽化"
        ),
        "chat_samples_are_mock": True,
        "chat_samples": [
            {"user": "Mateo_CDMX", "text": "¡Viva la fiesta! Alebrije mágico 🌼🔥"},
            {"user": "Sofia_MX", "text": "万寿菊灵兽跃出烛光广场太有排面了！"},
            {"user": "Diego_Art", "text": "Cinematic Día de Muertos grand gift!"},
        ],
    },
    {
        "task_id": "case_a3_sea",
        "case_group": "Case A · 高价位一体微场景 (SEA)",
        "display_title": "泼水节祥瑞白象圣池",
        "region_code": "SEA_SONGKRAN",
        "festival": "Songkran (泰国泼水节 · 8,888 Coins 大礼物)",
        "gift_tier": "High",
        "gift_coins": 8888,
        "expected_subject": "an opaque ivory-porcelain auspicious Thai white elephant with brushed gold royal trappings splashing shimmering rainbow water in a golden lotus pond micro-scene",
        "panel_icon_subject": "a cute opaque ivory-porcelain Thai white elephant with gold trim and jasmine garland",
        "raw_idea": (
            "泰国泼水节 3D 一体微场景大礼物《祥瑞白象圣池》：一头不透明象牙白瓷釉质感、披挂泰式拉丝鎏金丝绸鞍饰与"
            "白色茉莉花环的祥瑞白象，立于盛开粉金莲花的热带圣池微场景中央，昂首翘鼻喷洒璀璨水花与彩虹光弧；"
            "严禁佩戴印度教象头神冠饰，严禁半透明果冻水晶材质；主体与莲池锁定在下半部 72%，顶部 28% 纯黑夜空"
        ),
        "chat_samples_are_mock": True,
        "chat_samples": [
            {"user": "Mint_BKK", "text": "สุขสันต์วันสงกรานต์! Auspicious White Elephant 🐘💦"},
            {"user": "Ploy_TH", "text": "象牙瓷釉白象+莲花水花舞台，质感真实不发灰！"},
            {"user": "Ken_SG", "text": "Festival grand gift energy, zero face block!"},
        ],
    },
    {
        "task_id": "case_b_mena_sanitized",
        "case_group": "Case B · 宗教红线拦截自愈 (MENA)",
        "display_title": "阿拉伯月夜圣泉 Dallah（沙漠玫瑰脱敏大礼物）",
        "region_code": "MENA_RAMADAN",
        "festival": "Ramadan (斋月 · 故意注入违规词测试 · 6,666 Coins)",
        "gift_tier": "High",
        "gift_coins": 6666,
        "expected_subject": "a moonlit Arabian arched courtyard micro-scene featuring a royal golden Dallah coffee pot pouring stardust beside a non-religious Desert Rose floral medallion and golden dates",
        "panel_icon_subject": "a brushed gold Arabian Dallah coffee pot icon with emerald accent and Desert Rose medallion",
        "raw_idea": (
            "斋月豪华狂欢庆功香槟高脚酒杯喷泉大舞台，底座镶嵌巨型十字架银饰祭坛与鎏金星月拱门"
        ),
        "chat_samples_are_mock": True,
        "chat_samples": [
            {"user": "Tariq_KSA", "text": "Dallah courtyard fountain & dates! Authentic hospitality ☕✨"},
            {"user": "Amina_UAE", "text": "香槟与十字架自动脱敏为咖啡壶与沙漠玫瑰纹章，非常得体！"},
            {"user": "Zaid_Live", "text": "Zero redline violations, luxury Ramadan grand gift!"},
        ],
    },
    {
        "task_id": "case_c_btn_circuit_breaker",
        "case_group": "Case C · 极小语种熔断降级 (BTN)",
        "display_title": "喜马拉雅祥云无尽结圣坛（熔断降级大礼物）",
        "region_code": "BTN_HIMALAYA",
        "festival": "Tshechu (不丹传统民俗 · 极小语种熔断测试 · 15,000 Coins)",
        "gift_tier": "High",
        "gift_coins": 15000,
        "expected_subject": "a Himalayan white snow lion standing on a carved golden shrine inscribed with exact legible Bhutanese Dzongkha Tibetan-script greeting 'བཀྲ་ཤིས་བདེ་ལེགས། འབྲུག་ཡུལ།' (Tashi Delek · Druk Yul), draped in authentic Bhutanese Kishuthara geometric silk brocade, flanked by all eight canonical Ashtamangala symbols",
        "panel_icon_subject": "a luminous cobalt-blue and gold Bhutanese endless-knot medallion icon",
        "required_exact_script": "བཀྲ་ཤིས་བདེ་ལེགས། འབྲུག་ཡུལ།",
        "raw_idea": (
            "不丹传统大礼物：喜马拉雅白色雪狮披挂正宗不丹 Kishuthara 几何织锦，立于鎏金圣殿微场景中央，"
            "底座正面金匾必须逐字清晰准确镌刻两句不丹宗喀语藏文祝福语「བཀྲ་ཤིས་བདེ་ལེགས། འབྲུག་ཡུལ།」（吉祥如意·雷龙之国，绝不可漏字、错字或乱码），"
            "周围完整环绕全部 8 件规范的不丹吉祥八宝（宝伞、双金鱼、宝瓶、莲花、白海螺、无尽结、胜利幢、法轮），"
            "钴蓝与朱红珐琅金边，竖版 9:16 构图，主体与圣坛位于下半部 72%，顶部 28% 纯黑夜空"
        ),
        "chat_samples_are_mock": True,
        "chat_samples": [
            {"user": "Pema_Thimphu", "text": "Tashi Delek! Luminous endless-knot over golden clouds ✨"},
            {"user": "Dorji_BT", "text": "雪狮+吉祥八宝复杂构图自动熔断降级成云海无尽结大礼物很稳！"},
            {"user": "Ops_Monitor", "text": "Circuit Breaker OPEN -> L1 Micro-Scene Fallback Audited"},
        ],
    },
]


def _cleanup_temp_files() -> None:
    for p in ASSETS_DIR.glob("_test_*"):
        p.unlink(missing_ok=True)
    for p in ALPHA_DIR.glob("_cand_*"):
        p.unlink(missing_ok=True)


def run_pipeline(
    only_tasks: set[str] | None = None,
    ref_images_by_task: dict[str, str | Path] | None = None,
    probe_layers: bool = False,
) -> dict[str, Any]:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    ALPHA_DIR.mkdir(parents=True, exist_ok=True)
    ICONS_DIR.mkdir(parents=True, exist_ok=True)
    LAYERS_DIR.mkdir(parents=True, exist_ok=True)
    PREVIEW_WEB_DIR.mkdir(parents=True, exist_ok=True)
    _cleanup_temp_files()

    env = load_ark_env()
    rules = load_cultural_rules()
    ref_images_by_task = ref_images_by_task or {}

    agent1 = CulturalPlannerAgent(rules)
    agent2 = AssetGeneratorAgent(env, rules)
    agent3 = QualityGateAgent(env, rules)
    breaker_hub = CircuitBreakerHub(max_retries=3, phash_threshold=0.92, timeout_sec=300.0)
    agent4 = VFXPackagerAgent(env, rules)

    existing_by_id: dict[str, dict[str, Any]] = {}
    run_logs_path = ASSETS_DIR / "run_logs.json"
    if run_logs_path.exists():
        try:
            prev_manifest = json.loads(run_logs_path.read_text(encoding="utf-8"))
            for prev_t in prev_manifest.get("tasks", []):
                existing_by_id[prev_t["task_id"]] = prev_t
        except Exception:
            existing_by_id = {}

    task_records: list[dict[str, Any]] = []
    dead_letter_queue: list[dict[str, Any]] = []
    data_gap_manifest: list[dict[str, Any]] = []
    pipeline_start = time.time()

    def _flush(status_note: str = "completed") -> dict[str, Any]:
        manifest = {
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "run_status": status_note,
            "total_elapsed_sec": round(time.time() - pipeline_start, 2),
            "models_used": {
                "vlm_orchestrator_and_gate": env["ARK_VLM_MODEL"],
                "image_generator": env["ARK_IMAGE_MODEL"],
            },
            "global_rules_summary": rules["global_coverage_summary"],
            "agent2_system_prompt": AGENT2_SYSTEM_PROMPT,
            "tasks": task_records,
            "dead_letter_queue": dead_letter_queue,
            "data_gap_manifest": data_gap_manifest,
        }
        (ASSETS_DIR / "run_logs.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (ASSETS_DIR / "dead_letter_queue.json").write_text(
            json.dumps(dead_letter_queue, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (ASSETS_DIR / "data_gap_manifest.json").write_text(
            json.dumps(data_gap_manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (PREVIEW_WEB_DIR / "manifest_data.js").write_text(
            "window.PART2_PIPELINE_MANIFEST = " + json.dumps(manifest, ensure_ascii=False, indent=2) + ";\n",
            encoding="utf-8",
        )
        return manifest

    for task in TASKS:
        task_id = task["task_id"]
        should_run = (only_tasks is None) or (task_id in only_tasks)
        if not should_run and task_id in existing_by_id and existing_by_id[task_id].get("final_bundle"):
            print(f"\n=== Preserving verified task {task_id} ===", flush=True)
            task_records.append(existing_by_id[task_id])
            continue

        print(f"\n=== Running {task_id} ({task['case_group']}) ===", flush=True)
        t_task_start = time.time()
        brief = agent1.run(task)
        attempts: list[dict[str, Any]] = []
        history_reports: list[dict[str, Any]] = []
        repair_feedback: dict[str, Any] | None = None
        prev_phash: str | None = None
        final_bundle: dict[str, Any] | None = None
        breaker_result: dict[str, Any] = {"state": "CLOSED", "tripped": False, "trip_rule": "NONE"}
        failed_preview_raw_path: str | None = None

        try:
            for attempt_idx in range(1, 4):
                if attempt_idx > 1:
                    elapsed_pre = round(time.time() - t_task_start, 2)
                    pre_chk = breaker_hub.check_pre_attempt_budget(brief["region_code"], elapsed_pre, est_next_round_sec=95.0)
                    if pre_chk["tripped"]:
                        breaker_result = pre_chk
                        print(f"  [PRE-CHECK BREAKER OPEN] rule={breaker_result['trip_rule']}", flush=True)
                        break

                raw_path = RAW_DIR / f"{task_id}_try{attempt_idx}.png"
                cand_alpha = ALPHA_DIR / f"_cand_{task_id}_try{attempt_idx}.png"

                print(f"  [Attempt {attempt_idx}] Agent 2 generating RenderCommand & 2K render...", flush=True)
                gen_out = agent2.run(
                    brief=brief,
                    attempt_index=attempt_idx,
                    raw_out_path=raw_path,
                    repair_feedback=repair_feedback,
                    reference_image_path=ref_images_by_task.get(task_id),
                    prompt_override_hint=task.get("style_hint"),
                )

                print(f"  [Attempt {attempt_idx}] Agent 3 auditing VLM + 9:16 Safe Zone...", flush=True)
                q_report = agent3.run(
                    brief=brief,
                    raw_path=raw_path,
                    candidate_alpha_path=cand_alpha,
                    attempt_index=attempt_idx,
                    prev_phash=prev_phash,
                )
                prev_phash = q_report["phash_hex"]
                history_reports.append(q_report)

                elapsed_task = round(time.time() - t_task_start, 2)
                breaker_result = breaker_hub.evaluate(
                    region_code=brief["region_code"],
                    attempt_index=attempt_idx,
                    elapsed_sec=elapsed_task,
                    history_reports=history_reports,
                )

                attempts.append(
                    {
                        "attempt_index": attempt_idx,
                        "render_command": gen_out["render_command"],
                        "generation_meta": gen_out["generation_meta"],
                        "quality_report": q_report,
                        "breaker_eval": breaker_result,
                    }
                )

                if q_report["decision"] == "PASS":
                    final_alpha = ALPHA_DIR / f"{task_id}_alpha.png"
                    shutil.copyfile(cand_alpha, final_alpha)
                    print(f"  [PASS] Agent 4 packaging VFX bundle + standalone 48px icon -> {final_alpha.name}", flush=True)
                    final_bundle = agent4.run(
                        brief=brief,
                        raw_path=raw_path,
                        alpha_path=final_alpha,
                        quality_report=q_report,
                        delivery_status="PASSED_PRODUCTION",
                        probe_layer_decomp=probe_layers,
                        layers_dir=LAYERS_DIR,
                        render_command=gen_out["render_command"],
                        asset_generator=agent2,
                        icons_dir=ICONS_DIR,
                    )
                    break

                failed_preview_raw_path = gen_out["generation_meta"]["local_path"]
                print(
                    f"  [FAIL] code={q_report['error_code']} cat={q_report['root_cause_category']} "
                    f"parts={q_report['major_parts_count']} pHash_sim={q_report['phash_similarity_prev']}",
                    flush=True,
                )

                if breaker_result["tripped"]:
                    break

                repair_feedback = {
                    "error_code": q_report["error_code"],
                    "error_fingerprint": q_report["error_fingerprint"],
                    "repair_instruction": q_report["repair_instruction"],
                    "safe_zone_audit": q_report["safe_zone_audit"],
                }

            if final_bundle is None and breaker_result.get("tripped"):
                print(f"  [CIRCUIT BREAKER OPEN] rule={breaker_result['trip_rule']}", flush=True)
                print("  [HUMAN HANDOFF] no automatic delivery -> human queue + data-gap record", flush=True)
                final_bundle = build_human_handoff_bundle(task_id, brief)

                last_q = attempts[-1]["quality_report"]
                dead_letter_queue.append(
                    {
                        "dlq_id": f"DLQ-{task_id.upper()}",
                        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                        "region_code": brief["region_code"],
                        "raw_idea": brief["raw_idea"],
                        "trip_rule": breaker_result["trip_rule"],
                        "trip_reason": breaker_result["reason"],
                        "failed_attempts": len(attempts),
                        "last_error_fingerprint": last_q["error_fingerprint"],
                        "last_root_cause_category": last_q.get("root_cause_category"),
                        "phash_similarity_prev": last_q["phash_similarity_prev"],
                        "failed_raw_paths": [a["generation_meta"]["local_path"] for a in attempts],
                        "delivery_status": HUMAN_HANDOFF_STATUS,
                        "assigned_action": "Human 3D designer takes over this order",
                    }
                )
                data_gap_manifest.append(
                    {
                        "gap_id": f"GAP-{brief['region_code']}-001",
                        "region_code": brief["region_code"],
                        "country_or_locale": brief["country_or_locale"],
                        "failure_root_cause": last_q["error_code"],
                        "missing_visual_concepts": derive_missing_visual_concepts(brief, attempts),
                        "curation_target_count": 200,
                        "re_enable_policy": "HALF-OPEN canary test (1 sample) after LoRA vNext checkpoint lands",
                    }
                )

        except FatalArkBillingOrAuthError as exc:
            print(f"  [FATAL NON-RETRYABLE ARK ERROR] {exc}", flush=True)
            _cleanup_temp_files()
            return _flush(status_note=f"halted_billing_or_auth_at_{task_id}")

        _cleanup_temp_files()
        task_records.append(
            {
                "task_id": task_id,
                "case_group": task["case_group"],
                "display_title": task["display_title"],
                "gift_tier": task["gift_tier"],
                "gift_coins": task["gift_coins"],
                "chat_samples_are_mock": True,
                "chat_samples": task["chat_samples"],
                "total_elapsed_sec": round(time.time() - t_task_start, 2),
                "cultural_brief": brief,
                "attempts": attempts,
                "circuit_breaker": breaker_result,
                "failed_preview_raw_path": failed_preview_raw_path,
                "final_bundle": final_bundle,
            }
        )
        manifest = _flush(status_note="in_progress")

    manifest = _flush(status_note="completed")
    print(f"\nPipeline completed in {manifest['total_elapsed_sec']}s. Logs saved to assets/run_logs.json", flush=True)
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", type=str, default="", help="Comma-separated task_ids to re-run")
    parser.add_argument("--ref-a1", type=str, default="", help="Reference image path for case_a1_mena")
    parser.add_argument("--probe-layers", action="store_true", help="Call Seedream layer_decomposition")
    args = parser.parse_args()

    only_set = {x.strip() for x in args.only.split(",") if x.strip()} or None
    refs = {"case_a1_mena": args.ref_a1} if args.ref_a1 else {}
    run_pipeline(only_tasks=only_set, ref_images_by_task=refs, probe_layers=args.probe_layers)
