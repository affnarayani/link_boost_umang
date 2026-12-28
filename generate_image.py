"""Generate a LinkedIn hero image via the Bing image generation API.

AI-based image generation is no longer used. The image is requested from
``https://bing-works.onrender.com/generate``. When Bing rejects a prompt for
content policy (HTTP 400), the prompt is rewritten with Gemini 3.5 flash lite.
Every rejected prompt is kept in a temporary in-memory array and fed back to
Gemini on each rewrite so it learns which prompts fail policy.

Prompt length is strictly capped at 1800 characters (300-char buffer below the
1500-char instruction given to Gemini). The limit check runs until the prompt
fits, with no retry cap on the length pass.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional
from urllib.parse import urlencode

from common import config
from common.browser import read_json, write_json
from common.gemini import generate_text


IMAGE_API_URL = "https://bing-works.onrender.com/generate"
IMAGE_API_TIMEOUT = 180

MAX_PROMPT_CHARS = 1800
GEMINI_CHAR_TARGET = 1500
MAX_POLICY_RETRIES = 5


def load_env(path: str = ".env") -> None:
    """Load ``KEY=value`` pairs from a dotenv file (never overwrites existing vars)."""
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip())


def count_chars(text: str) -> int:
    """Strict character count used to enforce the 1800-character prompt limit."""
    return len(text)


def enforce_char_limit(prompt: str) -> str:
    """Rewrite via Gemini until the prompt is strictly under 1800 characters.

    No retry cap: keeps asking Gemini until the limit is satisfied. Gemini is
    instructed to aim for ~1500 characters but never exceed 1800, leaving a
    300-character buffer.
    """
    while count_chars(prompt) > MAX_PROMPT_CHARS:
        instruction = (
            "Rewrite the following prompt so its total length is STRICTLY under "
            f"{MAX_PROMPT_CHARS} characters. Aim for about {GEMINI_CHAR_TARGET} "
            "characters but never exceed 1800. Preserve the meaning and intent. "
            "Output ONLY the rewritten prompt, no markdown, no quotes, no explanation.\n\n"
            f"Prompt: {prompt}"
        )
        rewritten = generate_text(instruction, temperature=0.0).strip()
        if not rewritten or count_chars(rewritten) >= count_chars(prompt):
            prompt = prompt[: MAX_PROMPT_CHARS - 1]
        else:
            prompt = rewritten
    return prompt


def build_policy_rewrite_instruction(prompt: str, failed_prompts: list) -> str:
    """Instruction asking Gemini to make the prompt Bing-image policy compliant."""
    reference = ""
    if failed_prompts:
        reference = (
            "These prompts were already tried and did NOT work (rejected by Bing "
            "image generation content policy). Keep them in mind and do not repeat "
            "them:\n"
            + "\n".join(f"- {p}" for p in failed_prompts)
            + "\n\n"
        )
    return (
        reference
        + "Rewrite the following prompt so it complies with Bing image generation "
        "content policy. Make it safe and acceptable for Bing Images. Output ONLY "
        "the rewritten prompt, no markdown, no quotes, no explanation.\n\n"
        f"Prompt: {prompt}"
    )


def call_image_api(prompt: str, aspect: str, api_key: str):
    """Call the Bing image generation API. Return ``(status_code, body_text)``."""
    params = {"prompt": prompt, "aspect": aspect, "x_api_key": api_key}
    url = IMAGE_API_URL + "?" + urlencode(params)
    req = urllib.request.Request(url)
    try:
        with urllib.request.urlopen(req, timeout=IMAGE_API_TIMEOUT) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", errors="replace")
    except urllib.error.URLError as exc:
        return None, f"URL error: {exc}"


def download_images(image_urls, image_dir: Path) -> Optional[Path]:
    """Download image URLs into ``image_dir``; return the first saved path."""
    image_dir.mkdir(parents=True, exist_ok=True)
    saved: Optional[Path] = None
    for index, item in enumerate(image_urls):
        url = item.get("url") if isinstance(item, dict) else str(item)
        if not url:
            continue
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = resp.read()
            out_name = "image.png" if index == 0 else f"image_{index}.png"
            out_path = image_dir / out_name
            out_path.write_bytes(data)
            if saved is None:
                saved = out_path
        except Exception as exc:
            print(f"[WARNING] Could not download image {url}: {exc}", flush=True)
    return saved


def generate_image(prompt: str, aspect: str = "square") -> dict:
    """Generate an image via the Bing API with Gemini prompt-rewrite retries."""
    load_env()
    api_key = os.getenv("API_KEY")
    if not api_key:
        print("API_KEY not found in .env", flush=True)
        return {"status": "error", "error": "API_KEY not found"}

    prompt = enforce_char_limit(prompt)
    failed_prompts: list = []

    last_status = None
    last_body = ""
    for attempt in range(1, MAX_POLICY_RETRIES + 1):
        status, body = call_image_api(prompt, aspect, api_key)
        last_status = status
        last_body = body
        print(f"[IMAGE] attempt {attempt}/{MAX_POLICY_RETRIES} status={status}", flush=True)
        print(body, flush=True)

        if status == 200:
            try:
                payload = json.loads(body)
            except ValueError:
                payload = {"raw": body}
            return {"status": "ok", "status_code": status, "payload": payload}

        if status == 400 and ("policy" in body.lower() or "rejected" in body.lower()):
            failed_prompts.append(prompt)
            prompt = generate_text(
                build_policy_rewrite_instruction(prompt, failed_prompts),
                temperature=0.0,
            ).strip()
            prompt = enforce_char_limit(prompt)
            continue

        failed_prompts.append(prompt)
        prompt = generate_text(
            build_policy_rewrite_instruction(prompt, failed_prompts),
            temperature=0.0,
        ).strip()
        prompt = enforce_char_limit(prompt)

    return {"status": "error", "status_code": last_status, "body": last_body}


def run() -> None:
    print("[START] Image generation started", flush=True)

    if not config.TOPICS_FILE.exists():
        print(f"[INFO] '{config.TOPICS_FILE.name}' not found. Exiting.", flush=True)
        sys.exit(0)

    topics = read_json(config.TOPICS_FILE, default=[]) or []
    last_processed_item = None
    for item in topics:
        if isinstance(item, dict) and "content_generated" in item:
            last_processed_item = item
    if last_processed_item is None:
        print("[INFO] No processed entry found.", flush=True)
        sys.exit(0)

    content_generated = last_processed_item.get("content_generated") is True
    image_generated = last_processed_item.get("image_generated") is True
    if not content_generated or image_generated:
        print(
            f"[INFO] Image generation not required "
            f"(content_generated={content_generated}, image_generated={image_generated}).",
            flush=True,
        )
        sys.exit(0)

    topic = last_processed_item.get("topic", "")
    post_data = read_json(config.POST_FILE, default={}) or {}
    post_title = post_data.get("title", topic)
    post_keywords = post_data.get("keywords", []) or []

    prompt = (
        f"Create a LinkedIn hero image for a post titled '{post_title}'. "
        f"Keywords: {', '.join(post_keywords)}. Ratio 1:1, engaging and professional."
    )
    prompt = " ".join(prompt.split())

    result = generate_image(prompt, aspect="square")

    if result["status"] != "ok":
        print(f"[ERROR] Image generation failed: {result.get('body')}", flush=True)
        sys.exit(1)

    payload = result["payload"]
    images = payload.get("images") or []
    saved = download_images(images, config.IMAGE_DIR)
    if saved is None:
        print("[ERROR] No images could be downloaded.", flush=True)
        sys.exit(1)
    print(f"[OK] Image saved to {saved}", flush=True)

    for item in topics:
        if item.get("topic") == topic:
            item["image_generated"] = True
            break
    write_json(config.TOPICS_FILE, topics)
    print(f"[OK] Marked '{topic}' image_generated=True", flush=True)
    print("[DONE] Image generation finished", flush=True)


if __name__ == "__main__":
    run()
