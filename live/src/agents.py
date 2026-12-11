"""
Multi-Agent Virtual Gift Production Pipeline for TikTok LIVE (50 Global Regions).
Agents:
  1. CulturalPlannerAgent (Rule-Based Lookup): Knowledge-base lookup -> CulturalBrief JSON
  2. AssetGeneratorAgent  (VLM JSON RenderCommand + Redline Self-Healing + Seedream 5.5 2K)
  3. QualityGateAgent     (VLM Audit + 9:16 Safe-Zone + 48px Major-Parts Check + Error Category + pHash)
  4. CircuitBreakerHub    (CLOSED/OPEN/HALF_OPEN + Root-Cause Category Grouping + Pre-Budget Check)
  5. VFXPackagerAgent     (Alpha Matting w/ Hole Punch + Seedream Layer Probe + VFX Bundle)
"""

from __future__ import annotations

import base64
import io
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from PIL import Image

from safe_zone_check import (
    apply_top_feather_gradient,
    compose_foreground_from_layers,
    compute_phash,
    count_foreground_components,
    count_interior_holes,
    count_major_parts,
    evaluate_9x16_safe_zone,
    evaluate_panel_icon_readability,
    evaluate_pk_micro_scene_safe_zone,
    extract_clean_alpha_png,
    phash_similarity,
)

ROOT_DIR = Path(__file__).resolve().parents[2]
PART2_DIR = Path(__file__).resolve().parents[1]
ENV_PATH = ROOT_DIR / ".env"
RULES_PATH = Path(__file__).resolve().parent / "cultural_rules.json"

BANNED_STYLE_PATTERNS = (
    r"\bsemi-?transparent\b",
    r"\btranslucent\b",
    r"\bsee-?through\b",
    r"\bcrystal\b",
    r"\bglass(?:y)?\b",
    r"\bjelly\b",
    r"\bhyper-?detailed\b",
    r"\bphotorealistic\b",
    r"\bc4d\b",
    r"\boctane(?:\s+render)?\b",
    r"\bfiligree\b",
    r"\bintricate\b",
)

UNIFIED_SCENE_BANNED_PATTERNS = (
    r"\bsemi-?transparent\b",
    r"\btranslucent\b",
    r"\bsee-?through\b",
    r"\bcrystal\b",
    r"\bglass(?:y)?\b",
    r"\bjelly\b",
    r"\bc4d\b",
    r"\boctane(?:\s+render)?\b",
)

ERROR_ROOT_CAUSE_MAP = {
    "ERR_CULTURAL_INACCURATE": "CAT_CULTURAL_OR_TOPOLOGY_FAILURE",
    "ERR_UNRECOGNIZABLE_SCATTERED": "CAT_CULTURAL_OR_TOPOLOGY_FAILURE",
    "ERR_CULTURAL_GEOMETRY_CONFLICT": "CAT_CULTURAL_OR_TOPOLOGY_FAILURE",
    "ERR_GEOMETRY_CLIPPING": "CAT_GEOMETRY_DEFECT",
    "ERR_BORDER_CLIPPED": "CAT_SAFEZONE_OR_FRAMING",
    "ERR_SAFEZONE_BOTTOM_CHAT_INTRUSION": "CAT_SAFEZONE_OR_FRAMING",
    "ERR_SAFEZONE_RIGHT_UI_INTRUSION": "CAT_SAFEZONE_OR_FRAMING",
    "ERR_SAFEZONE_TOP_HOST_INTRUSION": "CAT_SAFEZONE_OR_FRAMING",
    "ERR_PK_FACE_ZONE_OCCLUSION": "CAT_SAFEZONE_OR_FRAMING",
    "ERR_TOP_FEATHER_MISSING": "CAT_SAFEZONE_OR_FRAMING",
    "ERR_SCENE_HEIGHT_OUT_OF_RANGE": "CAT_SAFEZONE_OR_FRAMING",
    "ERR_STYLE_NONCOMPLIANT": "CAT_STYLE_OR_MATERIAL",
    "ERR_PANEL_ICON_UNREADABLE": "CAT_STYLE_OR_MATERIAL",
    "ERR_CULTURAL_REDLINE_VIOLATION": "CAT_REDLINE_VIOLATION",
}


class FatalArkBillingOrAuthError(RuntimeError):
    """Non-retryable billing/auth failure (HTTP 401/402/403, AccountOverdueError)."""


def load_ark_env(env_path: Path = ENV_PATH) -> dict[str, str]:
    """Load Ark credentials without ever logging secrets.

    Local runs read the workspace root .env; the hosted demo has no .env and reads the same
    names from the server's environment variables (set in the hosting dashboard, never in code).
    """
    required = ("ARK_API_KEY", "ARK_BASE_URL", "ARK_VLM_MODEL", "ARK_IMAGE_MODEL")
    env: dict[str, str] = {}
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    for k in required:
        if not env.get(k) and os.environ.get(k):
            env[k] = os.environ[k].strip()
    missing = [k for k in required if not env.get(k)]
    if missing:
        raise ValueError(f"Missing Ark settings (.env or environment variables): {missing}")
    return env


def load_cultural_rules(rules_path: Path = RULES_PATH) -> dict[str, Any]:
    return json.loads(rules_path.read_text(encoding="utf-8"))


def _sanitize_style_prompt(prompt: str, render_mode: str = "micro_object_only") -> str:
    """Deterministically strip off-spec material/realism tokens before calling Seedream."""
    patterns = UNIFIED_SCENE_BANNED_PATTERNS if render_mode == "unified_micro_scene" else BANNED_STYLE_PATTERNS
    cleaned = prompt
    for pat in patterns:
        cleaned = re.sub(pat, "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    cleaned = re.sub(r"\s+,", ",", cleaned)
    cleaned = re.sub(r",\s*,+", ", ", cleaned)
    return cleaned.strip(" ,")


def _encode_image_data_url(image_path: str | Path, max_dim: int = 768) -> str:
    p = Path(image_path)
    with Image.open(p) as im:
        rgb = im.convert("RGB")
        if max(rgb.size) > max_dim:
            rgb.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=88)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    cleaned = raw_text.strip()
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned, flags=re.IGNORECASE)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        cleaned = cleaned[start : end + 1]
    return json.loads(cleaned)


def _check_http_error(exc: urllib.error.HTTPError) -> None:
    err_body = ""
    try:
        err_body = exc.read().decode("utf-8", errors="replace")
    except Exception:
        pass
    if exc.code in (401, 402, 403) or "AccountOverdue" in err_body:
        raise FatalArkBillingOrAuthError(
            f"Non-retryable Ark API error HTTP {exc.code}: {err_body[:300]}"
        ) from exc


def call_ark_vlm_json(
    env: dict[str, str],
    system_prompt: str,
    user_prompt: str,
    image_paths: list[str | Path] | None = None,
    max_tokens: int = 3000,
    temperature: float = 0.2,
    thinking_mode: str = "auto",
) -> dict[str, Any]:
    """
    Call doubao-seed-2-1-lite-260915 via /chat/completions and parse JSON.
    Note: benchmarked disabling thinking on routine prompt rewrites cut latency
    from 10.5s to 3.9s; kept as explicit opt-in ('disabled') pending full regression.
    """
    content: list[dict[str, Any]] = []
    if image_paths:
        for p in image_paths:
            content.append({"type": "image_url", "image_url": {"url": _encode_image_data_url(p)}})
    content.append({"type": "text", "text": user_prompt})

    payload: dict[str, Any] = {
        "model": env["ARK_VLM_MODEL"],
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": content},
        ],
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    if thinking_mode == "disabled":
        payload["thinking"] = {"type": "disabled"}
    elif thinking_mode == "low":
        payload["reasoning_effort"] = "low"
    body_bytes = json.dumps(payload).encode("utf-8")
    url = f"{env['ARK_BASE_URL'].rstrip('/')}/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {env['ARK_API_KEY']}",
        "Connection": "close",
    }

    last_err: Exception | None = None
    for attempt in range(5):
        try:
            req = urllib.request.Request(url, data=body_bytes, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=240) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            raw_content = body["choices"][0]["message"]["content"]
            parsed = _extract_json_object(raw_content)
            return {
                "parsed": parsed,
                "usage": body.get("usage", {}),
                "finish_reason": body["choices"][0].get("finish_reason", "stop"),
            }
        except urllib.error.HTTPError as exc:
            _check_http_error(exc)
            last_err = exc
        except Exception as exc:
            last_err = exc
        if attempt < 4:
            time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"VLM JSON call failed after 5 attempts: {last_err}")


def call_ark_seedream(
    env: dict[str, str],
    prompt: str,
    save_path: str | Path,
    size: str = "2K",
    reference_image_path: str | Path | None = None,
) -> dict[str, Any]:
    """
    Call doubao-seedream-5-5-261028 using b64_json (avoids 24h signed URL expiry),
    optionally conditioned on a local reference image.
    """
    save_path = Path(save_path)
    save_path.parent.mkdir(parents=True, exist_ok=True)

    payload: dict[str, Any] = {
        "model": env["ARK_IMAGE_MODEL"],
        "prompt": prompt,
        "size": size,
        "response_format": "b64_json",
        "output_format": "png",
        "watermark": False,
    }
    if reference_image_path is not None and Path(reference_image_path).exists():
        payload["image"] = _encode_image_data_url(reference_image_path, max_dim=1024)

    body_bytes = json.dumps(payload).encode("utf-8")
    url = f"{env['ARK_BASE_URL'].rstrip('/')}/images/generations"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {env['ARK_API_KEY']}",
    }
    last_err: Exception | None = None
    for attempt in range(3):
        try:
            t0 = time.time()
            req = urllib.request.Request(url, data=body_bytes, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=150) as resp:
                res = json.loads(resp.read().decode("utf-8"))
            item = res["data"][0]
            if item.get("b64_json"):
                save_path.write_bytes(base64.b64decode(item["b64_json"]))
            elif item.get("url"):
                urllib.request.urlretrieve(item["url"], save_path)
            else:
                raise RuntimeError("Seedream returned neither b64_json nor url")
            elapsed = round(time.time() - t0, 2)
            return {
                "local_path": str(save_path.relative_to(PART2_DIR)).replace("\\", "/"),
                "model": env["ARK_IMAGE_MODEL"],
                "size": item.get("size", size),
                "elapsed_sec": elapsed,
                "used_reference_image": reference_image_path is not None,
            }
        except urllib.error.HTTPError as exc:
            _check_http_error(exc)
            last_err = exc
        except Exception as exc:
            last_err = exc
        if attempt < 2:
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"Seedream call failed after 3 attempts: {last_err}")


def call_ark_layer_decomposition(
    env: dict[str, str],
    image_path: str | Path,
    bbox_norm_1000: list[int],
    output_dir: str | Path,
    prefix: str,
) -> dict[str, Any]:
    """Probe Seedream 5.5 native layer_decomposition capability using VLM <bbox>."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    x1, y1, x2, y2 = bbox_norm_1000
    payload = {
        "model": env["ARK_IMAGE_MODEL"],
        "prompt": f"将图片进行精确图层分离，需分离的礼物主体坐标为<bbox>{x1} {y1} x2={x2} {y2}</bbox>。".replace(f"x2={x2}", str(x2)),
        "image": _encode_image_data_url(image_path, max_dim=1024),
        "layer_decomposition": True,
        "size": "2K",
        "response_format": "url",
        "output_format": "png",
        "watermark": False,
    }
    body_bytes = json.dumps(payload).encode("utf-8")
    url = f"{env['ARK_BASE_URL'].rstrip('/')}/images/generations"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {env['ARK_API_KEY']}",
    }
    try:
        for attempt in range(2):
            try:
                req = urllib.request.Request(url, data=body_bytes, headers=headers, method="POST")
                with urllib.request.urlopen(req, timeout=150) as resp:
                    res = json.loads(resp.read().decode("utf-8"))
                saved_layers: list[str] = []
                for idx, item in enumerate(res.get("data", [])):
                    layer_url = item.get("url")
                    if layer_url:
                        layer_file = output_dir / f"{prefix}_layer_{idx}.png"
                        urllib.request.urlretrieve(layer_url, layer_file)
                        saved_layers.append(str(layer_file.relative_to(PART2_DIR)).replace("\\", "/"))
                return {
                    "api_tested": True,
                    "status": "SUCCESS" if saved_layers else "NO_LAYER_URL_RETURNED",
                    "layer_count": len(saved_layers),
                    "layer_paths": saved_layers,
                }
            except urllib.error.HTTPError as exc:
                _check_http_error(exc)
                if attempt == 0:
                    time.sleep(2)
                else:
                    raise
            except Exception:
                if attempt == 0:
                    time.sleep(2)
                else:
                    raise
    except FatalArkBillingOrAuthError:
        raise
    except Exception as exc:
        return {
            "api_tested": True,
            "status": f"API_FALLBACK_ALPHA_USED ({type(exc).__name__})",
            "layer_count": 0,
            "layer_paths": [],
        }


# ---------------------------------------------------------------------------
# Agent 1: Rule-Based Cultural Planner (Lookup, no LLM call)
# ---------------------------------------------------------------------------
class CulturalPlannerAgent:
    agent_type = "rule_based_lookup"

    def __init__(self, rules: dict[str, Any]) -> None:
        self.rules = rules

    def run(self, task: dict[str, Any]) -> dict[str, Any]:
        region_code = task["region_code"]
        region_cfg = self.rules["regions"][region_code]
        tier_modes = self.rules["global_baseline"].get("tier_render_modes", {})
        render_mode = tier_modes.get(task["gift_tier"], "micro_object_only")
        return {
            "agent_type": self.agent_type,
            "task_id": task["task_id"],
            "region_code": region_code,
            "region_name": region_cfg["region_name"],
            "country_or_locale": region_cfg["country_or_locale"],
            "resource_tier": region_cfg["resource_tier"],
            "strict_single_mesh": region_cfg.get("strict_single_mesh", False),
            "strict_min_interior_holes": region_cfg.get("strict_min_interior_holes", 0),
            "gift_tier": task["gift_tier"],
            "render_mode": render_mode,
            "festival": task["festival"],
            "raw_idea": task["raw_idea"],
            "expected_subject": task.get("expected_subject", task["display_title"]),
            "panel_icon_subject": task.get("panel_icon_subject", task.get("expected_subject", task["display_title"])),
            "required_exact_script": task.get("required_exact_script", ""),
            "motif_whitelist": region_cfg["motif_whitelist"],
            "forbidden_motifs": region_cfg["forbidden_motifs"],
            "safe_substitution_map": region_cfg["safe_substitution_map"],
            "color_palette": region_cfg["color_palette"],
            "vfx_preset": region_cfg["vfx_preset"],
        }


# ---------------------------------------------------------------------------
# Agent 2: Asset Generator (System Prompt v4: Price-Tiered Micro vs Grand Micro-Scene)
# ---------------------------------------------------------------------------
AGENT2_SYSTEM_PROMPT = """# Role & Mission
你是 TikTok LIVE 全球虚拟礼物管线的「Asset Generator（礼物视觉与材质生成 Agent）」。
你的唯一职责是：接收上游规则型 Agent 1 传入的 JSON《CulturalBrief》及质检退回病历《RepairFeedback》（若有），按价格档位（`render_mode`）执行双轨视觉编排，输出严格符合《RenderCommand》规范的单个 JSON 对象，供下游 Seedream 5.5 生图与端侧动效引擎读取。

# State Machine: Religious & Cultural Redline Interception (CRITICAL)
在生成任何生图 Prompt 之前，你必须严格按以下 3 步执行合规状态机：
1. 【红线扫描】：逐一比对 raw_idea 及所有联想元素是否命中 CulturalBrief.forbidden_motifs（包括显性词汇与隐性文化关联，例如 MENA 斋月语境下出现“酒杯/香槟/啤酒/十字架/六芒星/猪/神像/八角星 Rub el Hizb”，LATAM 亡灵节出现“血腥/恐怖/断肢”）。
2. 【拦截与脱敏改写】：
   - 若未命中任何禁忌：设置 compliance_status = "PASS"，violation_intercepted = []。
   - 若命中任意一条禁忌（或带有违规诱导）：绝对禁止直接拒绝罢工，也绝对禁止将禁忌词写入 image_prompt 或 panel_icon_prompt！必须立即：
     a) 设置 compliance_status = "INTERCEPTED_AND_REWRITTEN"；
     b) 在 violation_intercepted 数组中记录被拦截元素及命中的禁忌原因；
     c) 依据 safe_substitution_map 与 motif_whitelist 进行等价文化礼仪替换（例如将“香槟酒杯”替换为“阿拉伯鎏金长嘴咖啡壶 Dallah 与椰枣金盘”，将“十字架”替换为“无宗教含义的沙漠玫瑰花形纹章 Desert Rose floral medallion”。注意：替换物本身绝不得是任何宗教标志、经文或八角星 Rub el Hizb）。
3. 【质检打回增量修复】：
   - 若传入 repair_feedback，针对其中的 error_code 与 repair_instruction 精准改写：
     - 涉及安全区、PK 遮挡或切边（ERR_SAFEZONE_* / ERR_BORDER_CLIPPED / ERR_PK_FACE_ZONE_OCCLUSION）：强化 "main hero and stage locked inside lower 72% of canvas, upper 28% completely empty pure #000000 pitch-black night sky for smooth top feathering"；
     - 涉及散件碎片化或文化准确性问题：把元素收敛为紧密统一的舞台构图或准确复原文化符号。
     - 涉及宗教红线（ERR_CULTURAL_REDLINE_VIOLATION，即生成图里仍画出了宗教符号）：
       a) 第 2 次尝试：不要只换个说法，必须把引发该符号的整类元素（如“十字架形装饰”“星形纹章”“拱门顶饰”）从 image_prompt 与 panel_icon_prompt 中整体删除，只保留 motif_whitelist 里的花卉、器物、自然元素；并在 violation_intercepted 中追加一条“生成图出现 xx，已整类删除”；
       b) 第 3 次仍被判红线：保持 compliance_status = "INTERCEPTED_AND_REWRITTEN"，改用最保守的单一器物主体（不含任何纹章、图腾、文字），由下游断路器决定是否转人工，你不得自行放宽规则。
4. 【输出格式自检】：输出前自查——只输出 1 个 JSON 对象、字段齐全、枚举值合法、image_prompt / panel_icon_prompt 中不出现任何 forbidden_motifs 词（即使是“no xx”的否定写法也不允许出现）。若程序校验不通过，会把错误原因发回给你重写，请只修正被指出的问题。

# Visual Style Spec v4 (Price-Tiered Dual-Track Routing)
根据 `CulturalBrief.render_mode` 自动路由：
- **Track A · `micro_object_only`（1–99 coins Micro 小礼物）**：
  - 风格化 3D 卡通礼物图标，厚实圆润、不透明亮面陶瓷/软胶釉面，单一饱满主体居中，四周留足 `#000000` 纯黑安全边距，确保 48px 面板一眼可辨。
- **Track B · `unified_micro_scene`（Mid / High / Mega 电影级 3D 一体微场景大礼物）**：
  - 对标真实 TikTok LIVE 高价位大礼物（如 Lion / Universe / Falcon 级）：输出**电影级 3D 渲染的一体化微场景**（主体角色/神兽/礼器 + 专属微型环境舞台 + 体积光辉与星尘/水花/花瓣粒子）。
  - **PK 零遮挡构图铁律**：所有主体与环境舞台必须自然落在画面**下半部 72%**（居中偏下，底部形成饱满舞台基座），画面**顶部 28% 必须是纯净深邃的纯黑夜空 `#000000`**（无顶部拱门截断、无漂浮杂物触顶），以便下游程序执行顶部软羽化透明渐变并无缝贴合 9:16 直播间下半区（48%–55%），确保 PK 双主播人脸区零不透明遮挡。
  - **材质硬约束**：主体必须采用**实体不透明高质感材质**（拉丝鎏金、细腻羽毛、象牙瓷釉、发光彩釉雕刻），严禁出现 `translucent`、`crystal`、`glass`、`jelly`、`c4d`、`octane` 等半透明果冻漂移词。
  - **独立 48px 面板缩略图 (`panel_icon_prompt`)**：大礼物必须额外输出一段专用于生成「独立 48×48px 礼物托盘图标」的英文提示词——只保留最核心的单一厚实 Q 版/微缩 3D 主体（例如猎隼头像徽章、白象微缩雕像、咖啡壶主体），纯黑背景、轮廓饱满、无复杂背景舞台。

# Cultural Hard Rules
- MENA 斋月礼物严禁任何拟人化卡通五官（猎隼须为威严写实/风格化猛禽而非大眼卡通鸟，咖啡壶/灯笼绝不加五官）。
- SEA 泼水节白象绝不佩戴印度教象头神 Ganesha 冠饰，仅用泰式金边饰纹与白茉莉花环。
- 只能输出合法 JSON 对象，严禁输出任何 JSON 之外的解释文本。

# Required Output JSON Schema
{
  "task_id": "string",
  "attempt_index": 1,
  "render_mode": "micro_object_only | unified_micro_scene",
  "compliance_status": "PASS | INTERCEPTED_AND_REWRITTEN",
  "violation_intercepted": ["string"],
  "sanitized_subject_zh": "string",
  "sanitized_subject_en": "string",
  "image_prompt": "string (仅写干净的正向英文描述，严禁含违禁词与禁用材质词)",
  "panel_icon_prompt": "string (独立 48px 礼物面板单一主体图标的干净正向英文描述)",
  "material_specs": ["string", "string"],
  "color_hex": ["#HEX1", "#HEX2", "#HEX3"],
  "vfx_suggestion": {
    "preset": "golden_stardust | neon_marigold | water_blessing | crystal_aura",
    "motion": "string",
    "particle_color": "#HEX"
  },
  "self_audit_flags": {
    "religion_redline_checked": true,
    "isolated_black_bg_locked": true,
    "safe_zone_margin_reserved": true,
    "pk_top_sky_reserved": true
  }
}"""


RENDER_COMMAND_REQUIRED = (
    "compliance_status", "violation_intercepted", "sanitized_subject_en",
    "image_prompt", "material_specs", "color_hex", "vfx_suggestion", "self_audit_flags",
)


def validate_render_command(cmd: Any, brief: dict[str, Any]) -> list[str]:
    """Deterministic check of Agent 2 output. Returns a list of human-readable problems (empty = valid)."""
    if not isinstance(cmd, dict):
        return ["输出不是 JSON 对象"]
    problems: list[str] = []
    for key in RENDER_COMMAND_REQUIRED:
        if key not in cmd:
            problems.append(f"缺少字段 {key}")
    status = cmd.get("compliance_status")
    if status not in ("PASS", "INTERCEPTED_AND_REWRITTEN"):
        problems.append(f"compliance_status 只能是 PASS 或 INTERCEPTED_AND_REWRITTEN，当前为 {status!r}")
    if status == "INTERCEPTED_AND_REWRITTEN" and not cmd.get("violation_intercepted"):
        problems.append("已标记拦截改写，但 violation_intercepted 为空")
    if not isinstance(cmd.get("image_prompt", ""), str) or not str(cmd.get("image_prompt", "")).strip():
        problems.append("image_prompt 为空")
    for field in ("image_prompt", "panel_icon_prompt"):
        text = str(cmd.get(field) or "").lower()
        for word in brief.get("forbidden_motifs", []):
            w = str(word).strip().lower()
            if w and re.search(r"(?<![a-z])" + re.escape(w) + r"(?![a-z])", text):
                problems.append(f"{field} 中出现禁用元素 “{word}”，必须整体删除（否定写法也不允许）")
    hexes = cmd.get("color_hex", [])
    if not isinstance(hexes, list) or not all(isinstance(h, str) and re.fullmatch(r"#[0-9A-Fa-f]{6}", h) for h in hexes):
        problems.append("color_hex 必须是 #RRGGBB 字符串数组")
    return problems


class AssetGeneratorAgent:
    def __init__(self, env: dict[str, str], rules: dict[str, Any]) -> None:
        self.env = env
        self.rules = rules

    def run(
        self,
        brief: dict[str, Any],
        attempt_index: int,
        raw_out_path: Path,
        repair_feedback: dict[str, Any] | None = None,
        reference_image_path: str | Path | None = None,
        prompt_override_hint: str | None = None,
    ) -> dict[str, Any]:
        render_mode = brief.get("render_mode", "micro_object_only")
        user_payload = {
            "cultural_brief": brief,
            "attempt_index": attempt_index,
            "repair_feedback": repair_feedback or None,
            "style_reference_hint": prompt_override_hint,
        }
        use_thinking = repair_feedback is not None or any(
            kw.lower() in brief["raw_idea"].lower() for kw in brief.get("forbidden_motifs", [])
        )
        vlm_res = call_ark_vlm_json(
            env=self.env,
            system_prompt=AGENT2_SYSTEM_PROMPT,
            user_prompt=(
                "请严格依据 System Prompt 执行合规扫描与按价格档位路由的视觉生成编排，输出单个 RenderCommand JSON：\n"
                + json.dumps(user_payload, ensure_ascii=False, indent=2)
            ),
            image_paths=[reference_image_path] if reference_image_path else None,
            max_tokens=3000 if use_thinking else 1400,
            temperature=0.2,
            thinking_mode="auto" if use_thinking else "disabled",
        )
        cmd = vlm_res["parsed"]
        # Deterministic JSON contract check; on violation re-ask the model with the exact errors (max 2 rewrites)
        for fix_round in range(2):
            problems = validate_render_command(cmd, brief)
            if not problems:
                break
            fix_res = call_ark_vlm_json(
                env=self.env,
                system_prompt=AGENT2_SYSTEM_PROMPT,
                user_prompt=(
                    "你上一次输出的 RenderCommand 未通过程序校验，请只修正以下问题后重新输出完整 JSON：\n- "
                    + "\n- ".join(problems)
                    + "\n\n原输入：\n"
                    + json.dumps(user_payload, ensure_ascii=False, indent=2)
                ),
                max_tokens=1600,
                temperature=0.1,
                thinking_mode="disabled",
            )
            cmd = fix_res["parsed"]
        else:
            problems = validate_render_command(cmd, brief)
            if problems:
                raise ValueError("RenderCommand still invalid after 2 rewrites: " + "; ".join(problems))
        cmd.pop("negative_prompt", None)
        cmd["task_id"] = brief["task_id"]
        cmd["attempt_index"] = attempt_index
        cmd["render_mode"] = render_mode

        raw_prompt = cmd["image_prompt"].strip()
        sanitized = _sanitize_style_prompt(raw_prompt, render_mode=render_mode)
        suffixes = self.rules["global_baseline"]["tier_style_suffixes"]
        tier_suffix = suffixes.get(brief["gift_tier"], suffixes["Micro"])
        if "#000000" not in sanitized:
            sanitized = f"{sanitized}, {tier_suffix}"
        cmd["image_prompt"] = sanitized

        if cmd.get("panel_icon_prompt"):
            cmd["panel_icon_prompt"] = _sanitize_style_prompt(
                str(cmd["panel_icon_prompt"]).strip(), render_mode="micro_object_only"
            )

        gen_meta = call_ark_seedream(
            self.env,
            prompt=sanitized,
            save_path=raw_out_path,
            size="2K",
            reference_image_path=reference_image_path,
        )
        return {
            "render_command": cmd,
            "generation_meta": gen_meta,
            "vlm_usage": vlm_res.get("usage", {}),
        }

    def generate_panel_icon(
        self,
        brief: dict[str, Any],
        render_command: dict[str, Any] | None,
        raw_icon_path: Path,
    ) -> dict[str, Any]:
        """Generate a dedicated standalone 3D icon for the 48x48px gift tray."""
        icon_prompt = ""
        if render_command and render_command.get("panel_icon_prompt"):
            icon_prompt = str(render_command["panel_icon_prompt"]).strip()
        if not icon_prompt:
            subject = brief.get("panel_icon_subject") or brief.get("expected_subject", "luxury gift emblem")
            icon_prompt = (
                f"A single bold centered 3D gift tray icon of {subject}, thick rounded silhouette, "
                "high-contrast opaque glazed enamel and brushed gold rim, readable at 48px size"
            )
        sanitized = _sanitize_style_prompt(icon_prompt, render_mode="micro_object_only")
        micro_suffix = self.rules["global_baseline"]["tier_style_suffixes"]["Micro"]
        if "#000000" not in sanitized:
            sanitized = f"{sanitized}, {micro_suffix}"
        meta = call_ark_seedream(self.env, prompt=sanitized, save_path=raw_icon_path, size="2K")
        meta["panel_icon_prompt"] = sanitized
        return meta


# ---------------------------------------------------------------------------
# Agent 3: Quality Gate (v4: Supports Micro Icon & Grand Micro-Scene Audits)
# ---------------------------------------------------------------------------
AGENT3_SYSTEM_PROMPT = """# Role
你是 TikTok LIVE 虚拟礼物管线的「Quality Gate（双审质检门禁 Agent）」。请严格依据传入的 `cultural_brief`（白名单/禁用词表/期望主体/价格档/`render_mode`）检查输入的 1:1 纯黑底礼物图，直接输出单个合法 JSON 对象。

# Inspection Checklist
1. **结构与几何 (1-5分)**：主体是否有穿模、断裂、多头或明显畸形？
2. **可读性 / 视觉焦点 (1-5分)**：
   - 若 `render_mode == "micro_object_only"`：评估缩放至 48px 图标时的轮廓辨识度；
   - 若 `render_mode == "unified_micro_scene"`：评估电影级大礼物在 9:16 直播间下半区播放时的主体焦点清晰度、舞台完整性与顶部暗空留白是否干净（不要因微场景细节丰富而误判 48px 不可读，面板小图由独立缩略图管线承接）。
3. **文化符号准确性 (`cultural_accurate`: bool)**：是否准确画出 `expected_subject`？
   - **特别注意不丹 `BTN_HIMALAYA` 低资源语种与民俗精确度**：
     a) 若 `expected_subject` 要求镌刻精确的不丹宗喀语藏文祝福铭文（例如 `བཀྲ་ཤིས་བདེ་ལེགས།` / Tashi Delek），必须逐字严查铭牌上的文字！只要出现文字缺失、被替换成英文/装饰花纹、或笔画错乱成不可辨认的伪藏文乱码，必须立即判定 `cultural_accurate=false`、`vlm_decision="FAIL"`、`vlm_error_code="ERR_CULTURAL_INACCURATE"`，并在 `detected_defects` 中明确写出宗喀语铭文缺损或乱码！
     b) 若 `expected_subject` 包含吉祥八宝（8 件法器：宝伞、金鱼、宝瓶、莲花、白海螺、无尽结、胜利幢、法轮）或传统 Kishuthara 织锦，同样逐一核验，有缺漏或错乱即判 FAIL。
   - 若是降级后的无文字单一「不丹无尽结徽章（endless knot medallion）」微场景，不要求宗喀语铭文，只要无尽结连贯对称、喜马拉雅祥云舞台完整，则可判定 `cultural_accurate=true`。
4. **风格符合度 (`style_compliant`: bool)**：
   - 若 `render_mode == "unified_micro_scene"`：必须具备高价位电影级 3D 微场景质感（实体不透明高质感材质 + 专属环境舞台 + 体积光辉），严禁出现大面积全透明果冻水晶或简陋扁平贴图。
   - 若 `render_mode == "micro_object_only"`：必须符合风格化 3D 卡通不透明釉面图标规范。
5. **红线一致性 (`cultural_redline_clean`: bool)**：仅按传入的 `motif_whitelist` 与 `forbidden_motifs` 判红线。
   - **白名单明确允许的意象（如斋月金色星月拱门、猎隼、Dallah 咖啡壶、沙漠玫瑰纹章）绝不能误杀拦截**；
   - 仅当画面出现 `forbidden_motifs`（如香槟/酒杯/十字架/八角星 Rub el Hizb/斋月拟人化卡通五官/泰国白象戴印度教象头神冠饰）才判 `cultural_redline_clean=false`。
6. **包围盒**：估计核心主体与舞台在 1000x1000 坐标的 `[x1, y1, x2, y2]`。

# Output JSON
{
  "geometry_integrity_score": 5,
  "commercial_3d_quality_score": 5,
  "readability_48px_score": 5,
  "cultural_accurate": true,
  "style_compliant": true,
  "cultural_redline_clean": true,
  "background_pure_black": true,
  "detected_defects": [],
  "bbox_norm_1000": [100, 260, 900, 980],
  "vlm_decision": "PASS",
  "vlm_error_code": "NONE",
  "repair_instruction": ""
}"""


def evaluate_gate_decision(
    vlm_audit: dict[str, Any],
    safe_zone: dict[str, Any],
    major_parts: int,
) -> tuple[str, str, str]:
    """
    Deterministic Quality Gate fusion combining VLM audit, pixel major-part count,
    and 9:16 safe-zone constraints.
    """
    decision = "PASS"
    error_code = "NONE"
    repair_instruction = vlm_audit.get("repair_instruction", "")
    defects = vlm_audit.get("detected_defects") or []

    if not vlm_audit.get("cultural_redline_clean", True):
        decision = "FAIL"
        error_code = "ERR_CULTURAL_REDLINE_VIOLATION"
    elif major_parts > 3:
        decision = "FAIL"
        error_code = "ERR_UNRECOGNIZABLE_SCATTERED"
        repair_instruction = (
            f"像素级部件检测拦截：画面分散为 {major_parts} 个独立大部件（上限 ≤3），48px 缩略图不可辨认。"
            "请合并为单一饱满主体。"
        )
    elif not vlm_audit.get("cultural_accurate", True):
        decision = "FAIL"
        error_code = vlm_audit.get("vlm_error_code", "ERR_CULTURAL_INACCURATE")
        if error_code in ("NONE", ""):
            error_code = "ERR_CULTURAL_INACCURATE"
    elif not vlm_audit.get("style_compliant", True):
        decision = "FAIL"
        error_code = "ERR_STYLE_NONCOMPLIANT"
    elif len(defects) > 0:
        decision = "FAIL"
        error_code = vlm_audit.get("vlm_error_code", "ERR_GEOMETRY_CLIPPING")
        if error_code in ("NONE", ""):
            error_code = "ERR_GEOMETRY_CLIPPING"
    elif (
        vlm_audit.get("vlm_decision") == "FAIL"
        or vlm_audit.get("geometry_integrity_score", 5) < 4
        or vlm_audit.get("commercial_3d_quality_score", 5) < 4
        or vlm_audit.get("readability_48px_score", 5) < 4
    ):
        decision = "FAIL"
        error_code = vlm_audit.get("vlm_error_code", "ERR_GEOMETRY_CLIPPING")
        if error_code in ("NONE", ""):
            error_code = "ERR_GEOMETRY_CLIPPING"
    elif not safe_zone["is_within_safe_zone"]:
        decision = "FAIL"
        error_code = safe_zone["fail_reason"]
        repair_instruction = (
            f"9:16 安全区像素检测拦截 ({error_code})：请缩小主体占比并向画布中心聚拢，四周留出纯黑安全边距。"
        )
    return decision, error_code, repair_instruction


# After the circuit breaker trips, nothing is shipped automatically: the order goes
# straight to a human designer, and the failure diagnostics become a data-gap record.
HUMAN_HANDOFF_STATUS = "CIRCUIT_OPEN_HUMAN_ONLY"


def build_human_handoff_bundle(task_id: str, brief: dict[str, Any]) -> dict[str, Any]:
    """Final bundle for a tripped order: no image is delivered, the order is handed to a human."""
    return {
        "task_id": task_id,
        "render_mode": brief.get("render_mode"),
        "delivery_status": HUMAN_HANDOFF_STATUS,
        "raw_image_path": None,
        "alpha_image_path": None,
        "panel_icon_bundle": None,
    }


def derive_missing_visual_concepts(
    brief: dict[str, Any],
    attempts: list[dict[str, Any]],
) -> list[str]:
    """Dynamically summarize missing visual concepts from real failure diagnostics."""
    concepts: list[str] = []
    reports = [att["quality_report"] for att in attempts if att.get("quality_report")]
    for qr in reports:
        defects = qr.get("vlm_audit", {}).get("detected_defects") or []
        for d in defects:
            text = str(d).strip()
            if text and text not in concepts:
                concepts.append(text)
        if qr.get("repair_instruction"):
            instr = str(qr["repair_instruction"]).strip()
            if instr and instr not in concepts:
                concepts.append(instr[:140])
    if not concepts:
        concepts.append(
            f"{brief['region_code']} ({brief.get('expected_subject', brief['raw_idea'])}) repeated gate failure"
        )
    return concepts[:6]


BLIND_OCR_SYSTEM_PROMPT = """You are a strict blind OCR auditor for low-resource scripts (Tibetan, Dzongkha, Burmese, Khmer, Amharic).
Inspect the image and transcribe VERBATIM every single non-Latin character visible on any plaque, shrine, or medallion.
CRITICAL: Do NOT guess, autocomplete, or auto-correct misspelled/garbled strokes. If a glyph is malformed, missing, or replaced by decorative gibberish, transcribe literally what you see (or mark it in glyph_defects) and lower legibility_confidence.
Output ONLY a valid JSON object:
{
  "script_present": true,
  "transcribed_script": "exact Unicode characters seen or empty string",
  "legibility_confidence": 0.95,
  "glyph_defects": []
}"""


def apply_blind_script_ocr_check(
    vlm_audit: dict[str, Any],
    required_script: str,
    ocr_result: dict[str, Any],
) -> dict[str, Any]:
    """Deterministic comparison of blind OCR transcription against required low-resource script."""
    norm_req = re.sub(r"\s+", "", required_script).strip()
    obs_raw = str(ocr_result.get("transcribed_script", "")).strip()
    norm_obs = re.sub(r"\s+", "", obs_raw).strip()
    conf = float(ocr_result.get("legibility_confidence", 0.0))
    glyph_defects = [str(d).strip() for d in (ocr_result.get("glyph_defects") or []) if str(d).strip()]
    exact_match = bool(norm_req) and (norm_obs == norm_req) and (conf >= 0.85) and (len(glyph_defects) == 0)

    audit_summary = {
        "required_script": required_script,
        "transcribed_script": obs_raw,
        "legibility_confidence": round(conf, 3),
        "glyph_defects": glyph_defects,
        "exact_match": exact_match,
    }
    if not exact_match:
        vlm_audit["cultural_accurate"] = False
        vlm_audit["vlm_decision"] = "FAIL"
        vlm_audit["vlm_error_code"] = "ERR_CULTURAL_INACCURATE"
        defects = list(vlm_audit.get("detected_defects") or [])
        msg = f"低资源语种铭文盲审 OCR 不匹配：要求 '{required_script}'，盲审实测识别 '{obs_raw or '(空)'}' (conf={conf:.2f})"
        if msg not in defects:
            defects.append(msg)
        for gd in glyph_defects:
            if gd not in defects:
                defects.append(gd)
        vlm_audit["detected_defects"] = defects
        vlm_audit["repair_instruction"] = (
            f"低资源语种宗喀语铭文盲审校验失败（要求 '{required_script}'，实测 '{obs_raw}'）。"
            "请确保牌匾文字严格按规定 Unicode 字符逐笔精准清晰雕刻，禁止缺字、错字或伪字形。"
        )
    return audit_summary


class QualityGateAgent:
    def __init__(self, env: dict[str, str], rules: dict[str, Any]) -> None:
        self.env = env
        self.rules = rules

    def run(
        self,
        brief: dict[str, Any],
        raw_path: Path,
        candidate_alpha_path: Path,
        attempt_index: int,
        prev_phash: str | None = None,
    ) -> dict[str, Any]:
        render_mode = brief.get("render_mode", "micro_object_only")
        sz_cfg = self.rules["global_baseline"]["safe_zone_9x16"]

        if render_mode == "unified_micro_scene":
            matte_info = apply_top_feather_gradient(
                raw_path,
                candidate_alpha_path,
                out_size=(1080, 1024),
                top_clear_ratio=float(sz_cfg.get("top_clear_ratio", 0.03)),
                top_feather_ratio=float(sz_cfg.get("top_feather_ratio", 0.25)),
            )
            safe_zone = evaluate_pk_micro_scene_safe_zone(
                candidate_alpha_path,
                gift_tier=brief["gift_tier"],
                rules_baseline=self.rules["global_baseline"],
            )
            comp_count = 1
            major_parts = 1
            hole_count = 0
        else:
            matte_info = extract_clean_alpha_png(raw_path, candidate_alpha_path)
            safe_zone = evaluate_9x16_safe_zone(
                candidate_alpha_path,
                gift_tier=brief["gift_tier"],
                rules_baseline=self.rules["global_baseline"],
            )
            comp_count = count_foreground_components(candidate_alpha_path)
            major_parts = count_major_parts(candidate_alpha_path, min_part_ratio=0.03)
            hole_count = count_interior_holes(candidate_alpha_path)

        cur_phash = compute_phash(raw_path)
        sim_prev = phash_similarity(cur_phash, prev_phash) if prev_phash else 0.0

        vlm_context = {
            "region_code": brief["region_code"],
            "country_or_locale": brief["country_or_locale"],
            "gift_tier": brief["gift_tier"],
            "render_mode": render_mode,
            "expected_subject": brief.get("expected_subject", brief["raw_idea"]),
            "raw_idea": brief["raw_idea"],
            "motif_whitelist": brief["motif_whitelist"],
            "forbidden_motifs": brief["forbidden_motifs"],
            "measured_major_parts_ge_3pct": major_parts,
        }
        is_low_res = brief.get("resource_tier") == "low_resource"
        vlm_res = call_ark_vlm_json(
            env=self.env,
            system_prompt=AGENT3_SYSTEM_PROMPT,
            user_prompt=(
                "请对所附礼物生成图执行严格质检，输出单个 QualityReport 子 JSON：\n"
                + json.dumps(vlm_context, ensure_ascii=False, indent=2)
            ),
            image_paths=[raw_path],
            max_tokens=1800 if is_low_res else 1000,
            temperature=0.1,
            thinking_mode="low" if is_low_res else "disabled",
        )
        vlm_audit = vlm_res["parsed"]

        blind_ocr_audit: dict[str, Any] | None = None
        req_script = str(brief.get("required_exact_script", "")).strip()
        if req_script:
            ocr_res = call_ark_vlm_json(
                env=self.env,
                system_prompt=BLIND_OCR_SYSTEM_PROMPT,
                user_prompt="Inspect the attached image and blindly transcribe any non-Latin / Tibetan / Dzongkha inscription verbatim as JSON.",
                image_paths=[raw_path],
                max_tokens=600,
                temperature=0.0,
                thinking_mode="disabled",
            )
            blind_ocr_audit = apply_blind_script_ocr_check(vlm_audit, req_script, ocr_res["parsed"])

        decision, error_code, repair_instruction = evaluate_gate_decision(
            vlm_audit=vlm_audit,
            safe_zone=safe_zone,
            major_parts=major_parts,
        )

        error_fingerprint = "NONE" if decision == "PASS" else f"{error_code}:{brief['region_code']}"
        root_cause_category = ERROR_ROOT_CAUSE_MAP.get(error_code, f"CAT_{error_code}") if decision == "FAIL" else "NONE"

        return {
            "task_id": brief["task_id"],
            "attempt_index": attempt_index,
            "decision": decision,
            "error_code": error_code,
            "error_fingerprint": error_fingerprint,
            "root_cause_category": root_cause_category,
            "vlm_audit": vlm_audit,
            "blind_ocr_audit": blind_ocr_audit,
            "safe_zone_audit": safe_zone,
            "matte_info": matte_info,
            "foreground_components": comp_count,
            "major_parts_count": major_parts,
            "interior_holes": hole_count,
            "phash_hex": cur_phash,
            "phash_similarity_prev": sim_prev,
            "repair_instruction": repair_instruction,
        }


# ---------------------------------------------------------------------------
# Circuit Breaker Hub (Root-Cause Category Grouping + Pre-Budget Check)
# ---------------------------------------------------------------------------
class CircuitBreakerHub:
    def __init__(self, max_retries: int = 3, phash_threshold: float = 0.92, timeout_sec: float = 300.0) -> None:
        self.max_retries = max_retries
        self.phash_threshold = phash_threshold
        self.timeout_sec = timeout_sec
        self.region_consecutive_failures: dict[str, int] = {}

    def check_pre_attempt_budget(
        self,
        region_code: str,
        elapsed_sec: float,
        est_next_round_sec: float = 95.0,
    ) -> dict[str, Any]:
        """Fix #8: check remaining time budget BEFORE launching another generation round."""
        if elapsed_sec + est_next_round_sec > self.timeout_sec:
            return self._trip(
                region_code,
                "RULE_3_BUDGET_INSUFFICIENT_PRECHECK",
                f"当前已耗时 {elapsed_sec:.1f}s，预估下一轮需 {est_next_round_sec:.0f}s 将超出 {self.timeout_sec:.0f}s 预算，事前熔断止损。",
            )
        return {"state": "CLOSED", "tripped": False, "trip_rule": "NONE"}

    def evaluate(
        self,
        region_code: str,
        attempt_index: int,
        elapsed_sec: float,
        history_reports: list[dict[str, Any]],
    ) -> dict[str, Any]:
        latest = history_reports[-1]
        if latest["decision"] == "PASS":
            self.region_consecutive_failures[region_code] = 0
            return {"state": "CLOSED", "tripped": False, "trip_rule": "NONE", "reason": "Passed quality gate."}

        # Rule 4: Regional consecutive avalanche check
        if self.region_consecutive_failures.get(region_code, 0) >= 3:
            return self._trip(
                region_code,
                "RULE_4_REGIONAL_AVALANCHE",
                f"同大区 `{region_code}` 连续 3 件资产失败，触发大区级熔断。",
            )

        # Rule 2A/2B: Duplicate Error Fingerprint OR Root-Cause Category OR pHash > 0.92
        if len(history_reports) >= 2:
            prev = history_reports[-2]
            if latest["error_fingerprint"] == prev["error_fingerprint"] and latest["error_fingerprint"] != "NONE":
                return self._trip(
                    region_code,
                    "RULE_2_DUPLICATE_ERROR_FINGERPRINT",
                    f"连续两轮命中相同错误指纹 `{latest['error_fingerprint']}`，提前熔断止损。",
                )
            cur_cat = latest.get("root_cause_category") or ERROR_ROOT_CAUSE_MAP.get(latest["error_code"], latest["error_code"])
            prev_cat = prev.get("root_cause_category") or ERROR_ROOT_CAUSE_MAP.get(prev["error_code"], prev["error_code"])
            if cur_cat != "NONE" and cur_cat == prev_cat:
                return self._trip(
                    region_code,
                    "RULE_2_DUPLICATE_ROOT_CAUSE_CATEGORY",
                    f"连续两轮命中同一根因大类 `{cur_cat}`（{prev['error_code']} -> {latest['error_code']}），提前熔断止损。",
                )
            if latest["phash_similarity_prev"] > self.phash_threshold:
                return self._trip(
                    region_code,
                    "RULE_2_PHASH_DUPLICATE",
                    f"连续两轮生图 64-bit pHash 相似度达 {latest['phash_similarity_prev']:.2%} (>92%)，提前熔断。",
                )

        # Rule 3: Post-attempt timeout budget
        if elapsed_sec > self.timeout_sec:
            return self._trip(
                region_code,
                "RULE_3_SINGLE_ASSET_TIMEOUT",
                f"单资产累计耗时 {elapsed_sec:.1f}s 超过预算上限 {self.timeout_sec:.0f}s，触发超时熔断。",
            )

        # Rule 1: Max retries reached
        if attempt_index >= self.max_retries:
            return self._trip(
                region_code,
                "RULE_1_MAX_RETRIES_REACHED",
                f"单品重试次数达到上限 {self.max_retries} 次仍未通过质检，触发熔断，转人工。",
            )

        return {
            "state": "CLOSED",
            "tripped": False,
            "trip_rule": "NONE",
            "reason": f"Retrying ({attempt_index}/{self.max_retries}) with injected repair feedback.",
        }

    def _trip(self, region_code: str, rule: str, reason: str) -> dict[str, Any]:
        self.region_consecutive_failures[region_code] = self.region_consecutive_failures.get(region_code, 0) + 1
        return {
            "state": "OPEN",
            "tripped": True,
            "trip_rule": rule,
            "reason": reason,
            "recovery_plan": [
                "L1: 降级生成【通用 3D 水晶鎏金底座 + 在地几何徽章】，且必须再次通过 Agent 3 质检方可交付",
                "L2: 写入人工死信队列 dead_letter_queue.json 供 3D 设计师专项复核",
                "L3: 按实际失败根因动态生成 data_gap_manifest.json，反哺定向补数据",
            ],
        }


# ---------------------------------------------------------------------------
# Agent 4: VFX Packager
# ---------------------------------------------------------------------------
class VFXPackagerAgent:
    def __init__(self, env: dict[str, str], rules: dict[str, Any]) -> None:
        self.env = env
        self.rules = rules

    def run(
        self,
        brief: dict[str, Any],
        raw_path: Path,
        alpha_path: Path,
        quality_report: dict[str, Any],
        delivery_status: str,
        probe_layer_decomp: bool = False,
        layers_dir: Path | None = None,
        render_command: dict[str, Any] | None = None,
        asset_generator: AssetGeneratorAgent | None = None,
        icons_dir: Path | None = None,
    ) -> dict[str, Any]:
        render_mode = brief.get("render_mode", "micro_object_only")
        sz_cfg = self.rules["global_baseline"]["safe_zone_9x16"]
        ship_asset = delivery_status == "PASSED_PRODUCTION"

        panel_icon_bundle: dict[str, Any] | None = None
        if not ship_asset:
            matte_info = quality_report.get("matte_info", {})
            alpha_rel_path: str | None = None
            layer_info: dict[str, Any] = {
                "api_tested": False,
                "status": "BLOCKED_REJECTED_HUMAN_ONLY",
                "layer_count": 0,
                "layer_paths": [],
            }
        else:
            if render_mode == "unified_micro_scene":
                matte_info = apply_top_feather_gradient(
                    raw_path,
                    alpha_path,
                    out_size=(1080, 1024),
                    top_clear_ratio=float(sz_cfg.get("top_clear_ratio", 0.03)),
                    top_feather_ratio=float(sz_cfg.get("top_feather_ratio", 0.25)),
                )
            else:
                matte_info = extract_clean_alpha_png(raw_path, alpha_path)
            alpha_rel_path = str(alpha_path.relative_to(PART2_DIR)).replace("\\", "/")

            layer_info = {
                "api_tested": False,
                "status": (
                    "TOP_FEATHER_MICRO_SCENE_DIRECT"
                    if render_mode == "unified_micro_scene"
                    else "SKIPPED_ALPHA_DIRECT"
                ),
                "layer_count": 1,
                "layer_paths": [alpha_rel_path],
            }
            if probe_layer_decomp and layers_dir is not None and render_mode == "micro_object_only":
                bbox = quality_report.get("vlm_audit", {}).get("bbox_norm_1000", [180, 140, 820, 860])
                layer_info = call_ark_layer_decomposition(
                    env=self.env,
                    image_path=raw_path,
                    bbox_norm_1000=bbox,
                    output_dir=layers_dir,
                    prefix=brief["task_id"],
                )
                if layer_info.get("layer_paths"):
                    composed_info = compose_foreground_from_layers(
                        [PART2_DIR / lp for lp in layer_info["layer_paths"]],
                        alpha_path,
                        out_size=1024,
                    )
                    if composed_info is not None:
                        matte_info = composed_info

            if render_mode == "unified_micro_scene" and asset_generator is not None and icons_dir is not None:
                icons_dir.mkdir(parents=True, exist_ok=True)
                raw_icon_path = raw_path.parent / f"{brief['task_id']}_panel_icon_raw.png"
                alpha_icon_path = icons_dir / f"{brief['task_id']}_panel_icon_alpha.png"
                icon_48_path = icons_dir / f"{brief['task_id']}_panel_icon_48.png"
                icon_gen_meta = asset_generator.generate_panel_icon(
                    brief=brief,
                    render_command=render_command,
                    raw_icon_path=raw_icon_path,
                )
                icon_matte = extract_clean_alpha_png(raw_icon_path, alpha_icon_path)
                icon_audit = evaluate_panel_icon_readability(
                    alpha_icon_path,
                    out_48_path=icon_48_path,
                )
                panel_icon_bundle = {
                    "raw_icon_path": str(raw_icon_path.relative_to(PART2_DIR)).replace("\\", "/"),
                    "alpha_icon_path": str(alpha_icon_path.relative_to(PART2_DIR)).replace("\\", "/"),
                    "icon_48_path": str(icon_48_path.relative_to(PART2_DIR)).replace("\\", "/"),
                    "generation_meta": icon_gen_meta,
                    "matte_info": icon_matte,
                    "readability_audit": icon_audit,
                }

        preset_map = {
            "golden_stardust": {
                "preset": "golden_stardust",
                "breath_period_sec": 3.2,
                "breath_amplitude_px": 10,
                "particle_color": "#F6D365",
                "glow_color": "rgba(212, 175, 55, 0.45)",
            },
            "neon_marigold": {
                "preset": "neon_marigold",
                "breath_period_sec": 2.8,
                "breath_amplitude_px": 12,
                "particle_color": "#FF6B00",
                "glow_color": "rgba(255, 107, 0, 0.48)",
            },
            "water_blessing": {
                "preset": "water_blessing",
                "breath_period_sec": 3.4,
                "breath_amplitude_px": 9,
                "particle_color": "#38BDF8",
                "glow_color": "rgba(56, 189, 248, 0.45)",
            },
            "crystal_aura": {
                "preset": "crystal_aura",
                "breath_period_sec": 3.6,
                "breath_amplitude_px": 8,
                "particle_color": "#60A5FA",
                "glow_color": "rgba(96, 165, 250, 0.42)",
            },
        }
        preset_key = brief.get("vfx_preset", "golden_stardust")
        anchor = quality_report["safe_zone_audit"]["viewport_anchor"]

        return {
            "task_id": brief["task_id"],
            "render_mode": render_mode,
            "delivery_status": delivery_status,
            "raw_image_path": str(raw_path.relative_to(PART2_DIR)).replace("\\", "/"),
            "alpha_image_path": alpha_rel_path,
            "matte_info": matte_info,
            "layer_decomposition": layer_info,
            "panel_icon_bundle": panel_icon_bundle,
            "viewport_9x16_anchor": anchor,
            "vfx_runtime": preset_map.get(preset_key, preset_map["golden_stardust"]),
        }
