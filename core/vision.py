"""Strict validation & OpenAI content parsing for multimodal vision image attachments."""

import base64
import binascii
import re

ALLOWED_IMAGE_MIMES = frozenset({"image/png", "image/jpeg", "image/webp", "image/gif"})
MAX_IMAGES_PER_TURN = 4
MAX_IMAGE_BYTES = 4 * 1024 * 1024  # 4 MB decoded

_DATA_URL_RE = re.compile(r"^data:([^;,]+);base64,(.*)$", re.DOTALL | re.IGNORECASE)
_WHITESPACE_RE = re.compile(r"\s+")


def _sanitize_name(raw_name: object) -> str:
    if not isinstance(raw_name, str):
        return "image"
    name = raw_name.strip()
    if not name:
        return "image"
    # Strip path separators/control characters for clean display & history notes.
    name = name.replace("\\", "/").split("/")[-1]
    name = "".join(ch for ch in name if ch.isprintable())
    return (name or "image")[:120]


def normalize_images(raw: list[dict] | None) -> list[dict]:
    """Validate and normalize image attachments for LLM vision adapters.

    Each returned item has shape: {"mime_type": str, "data": str, "name": str}
    where `data` is raw base64 (without `data:` prefix).
    """
    if not raw:
        return []
    if not isinstance(raw, list):
        raise ValueError("images must be a list")
    if len(raw) > MAX_IMAGES_PER_TURN:
        raise ValueError(f"Too many images: maximum {MAX_IMAGES_PER_TURN} per turn")

    out: list[dict] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"Image at index {idx} must be an object")

        raw_data = item.get("data")
        if not isinstance(raw_data, str) or not raw_data.strip():
            raise ValueError(f"Image at index {idx} is missing base64 data")

        mime_type = str(item.get("mime_type") or "").strip().lower()
        b64_payload = raw_data.strip()

        m = _DATA_URL_RE.match(b64_payload)
        if m:
            inferred_mime = m.group(1).strip().lower()
            b64_payload = m.group(2)
            if not mime_type:
                mime_type = inferred_mime

        if mime_type not in ALLOWED_IMAGE_MIMES:
            allowed = ", ".join(sorted(ALLOWED_IMAGE_MIMES))
            raise ValueError(f"Unsupported image MIME type '{mime_type}'; allowed: {allowed}")

        clean_b64 = _WHITESPACE_RE.sub("", b64_payload)
        try:
            decoded = base64.b64decode(clean_b64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError(f"Invalid base64 image data at index {idx}") from exc

        if len(decoded) == 0:
            raise ValueError(f"Empty image data at index {idx}")
        if len(decoded) > MAX_IMAGE_BYTES:
            max_mb = MAX_IMAGE_BYTES // (1024 * 1024)
            raise ValueError(f"Image at index {idx} exceeds {max_mb} MB limit")

        out.append(
            {
                "mime_type": mime_type,
                "data": clean_b64,
                "name": _sanitize_name(item.get("name")),
            }
        )
    return out


def extract_openai_content_and_images(content: object) -> tuple[str, list[dict]]:
    """Parse OpenAI message `content` (string or multi-part array) into (text, images).

    Security: only `data:<mime>;base64,...` URLs are allowed for `image_url` parts to
    prevent SSRF via `http://`, `https://`, or `file://` URLs.
    """
    if content is None:
        return "", []
    if isinstance(content, str):
        return content, []
    if not isinstance(content, list):
        raise ValueError("Message content must be a string or a list of content parts")

    texts: list[str] = []
    raw_images: list[dict] = []

    for part in content:
        if not isinstance(part, dict):
            raise ValueError("Each content part must be an object")
        part_type = part.get("type")
        if part_type == "text":
            texts.append(str(part.get("text") or ""))
        elif part_type == "image_url":
            image_url_obj = part.get("image_url")
            url = image_url_obj.get("url") if isinstance(image_url_obj, dict) else image_url_obj
            if not isinstance(url, str) or not url.strip():
                raise ValueError("image_url part is missing url")
            url = url.strip()
            if not _DATA_URL_RE.match(url):
                raise ValueError("Only base64 data: URLs are supported for image_url")
            raw_images.append({"data": url, "name": f"image_{len(raw_images) + 1}"})
        else:
            raise ValueError(f"Unsupported content part type: {part_type}")

    images = normalize_images(raw_images)
    return "\n".join(t for t in texts if t), images
