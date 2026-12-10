import colorsys
import io
import math
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import ExifTags, Image, ImageDraw, ImageFilter, ImageOps

from app.config import UPLOAD_DIR

# Canonical color anchors (RGB) for intuitive color matching
NAMED_COLORS: Dict[str, Tuple[int, int, int]] = {
    "black": (20, 20, 24),
    "white": (244, 244, 248),
    "silver": (192, 198, 206),
    "gray": (118, 122, 130),
    "red": (208, 42, 46),
    "crimson": (175, 24, 44),
    "orange": (235, 118, 34),
    "yellow": (240, 200, 42),
    "gold": (212, 175, 55),
    "green": (38, 148, 84),
    "teal": (24, 152, 156),
    "blue": (40, 108, 218),
    "navy": (24, 46, 98),
    "purple": (128, 62, 184),
    "pink": (228, 104, 162),
    "brown": (122, 76, 44),
    "tan": (198, 164, 118),
}


def _nearest_color_name(rgb: Tuple[int, int, int]) -> str:
    r, g, b = rgb
    best_name = "gray"
    best_dist = float("inf")
    for name, (cr, cg, cb) in NAMED_COLORS.items():
        d = (r - cr) ** 2 + (g - cg) ** 2 + (b - cb) ** 2
        if d < best_dist:
            best_dist = d
            best_name = name
    return best_name


def compute_dhash(img: Image.Image, hash_size: int = 8) -> str:
    """Compute 64-bit difference hash (dHash) of an image as 16-char hex."""
    gray = img.convert("L").resize((hash_size + 1, hash_size), Image.Resampling.LANCZOS)
    pixels = list(gray.getdata())
    bits = []
    width = hash_size + 1
    for row in range(hash_size):
        offset = row * width
        for col in range(hash_size):
            bits.append("1" if pixels[offset + col] > pixels[offset + col + 1] else "0")
    bit_str = "".join(bits)
    return f"{int(bit_str, 2):016x}"


def dhash_similarity(h1: str, h2: str) -> float:
    """Return 0-100 similarity score between two 64-bit dHashes."""
    if not h1 or not h2 or len(h1) != len(h2):
        return 0.0
    try:
        xor_val = int(h1, 16) ^ int(h2, 16)
        dist = xor_val.bit_count()
        return round(max(0.0, (1.0 - dist / 64.0) * 100.0), 2)
    except ValueError:
        return 0.0


def compute_color_histogram(img: Image.Image) -> Tuple[List[float], List[str]]:
    """Compute normalized 24-bin HSV histogram and top dominant color names."""
    small = img.convert("RGB").resize((64, 64), Image.Resampling.BILINEAR)
    pixels = list(small.getdata())

    # 12 Hue bins (for chromatic pixels) + 4 Saturation/Value grayscale bins + 8 RGB coarse buckets
    bins = [0.0] * 24
    color_counts: Dict[str, int] = {}

    for r, g, b in pixels:
        h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
        if s < 0.16 or v < 0.14:
            # Neutral / grayscale bucket (bins 12..15)
            v_idx = min(3, int(v * 4))
            bins[12 + v_idx] += 1.0
        else:
            h_idx = min(11, int(h * 12))
            bins[h_idx] += 1.0

        # Coarse RGB 8-octant (bins 16..23)
        octant = (4 if r > 127 else 0) + (2 if g > 127 else 0) + (1 if b > 127 else 0)
        bins[16 + octant] += 1.0

        cname = _nearest_color_name((r, g, b))
        color_counts[cname] = color_counts.get(cname, 0) + 1

    norm = math.sqrt(sum(x * x for x in bins)) or 1.0
    normalized = [round(x / norm, 5) for x in bins]

    # Filter out pure white studio background dominance if other colors are strong
    sorted_colors = sorted(color_counts.items(), key=lambda kv: kv[1], reverse=True)
    dominant = [c for c, _ in sorted_colors[:3]]
    return normalized, dominant


def histogram_similarity(hist1: List[float], hist2: List[float]) -> float:
    """Cosine similarity (0-100) between two normalized color histograms."""
    if not hist1 or not hist2 or len(hist1) != len(hist2):
        return 0.0
    dot = sum(a * b for a, b in zip(hist1, hist2))
    n1 = math.sqrt(sum(a * a for a in hist1)) or 1.0
    n2 = math.sqrt(sum(b * b for b in hist2)) or 1.0
    sim = max(0.0, min(1.0, dot / (n1 * n2)))
    return round(sim * 100.0, 2)


def _convert_dms_to_deg(dms: Any, ref: str) -> Optional[float]:
    try:
        def _to_float(val: Any) -> float:
            if hasattr(val, "numerator") and hasattr(val, "denominator"):
                return float(val.numerator) / float(val.denominator or 1)
            if isinstance(val, tuple) and len(val) == 2:
                return float(val[0]) / float(val[1] or 1)
            return float(val)

        d = _to_float(dms[0])
        m = _to_float(dms[1])
        s = _to_float(dms[2])
        deg = d + m / 60.0 + s / 3600.0
        if ref in ("S", "W"):
            deg = -deg
        return round(deg, 6)
    except Exception:
        return None


def extract_exif_metadata(img: Image.Image) -> Dict[str, Any]:
    """Extract timestamp and GPS coordinates from EXIF if present."""
    result: Dict[str, Any] = {"timestamp": None, "lat": None, "lng": None}
    try:
        exif = img.getexif()
        if not exif:
            return result
        tag_map = {ExifTags.TAGS.get(k, k): v for k, v in exif.items()}
        dt_str = tag_map.get("DateTimeOriginal") or tag_map.get("DateTime")
        if isinstance(dt_str, str):
            try:
                dt = datetime.strptime(dt_str.strip(), "%Y:%m:%d %H:%M:%S").replace(
                    tzinfo=timezone.utc
                )
                result["timestamp"] = dt.isoformat()
            except ValueError:
                pass

        gps_ifd = exif.get_ifd(0x8825) if hasattr(exif, "get_ifd") else None
        if gps_ifd:
            gps_map = {ExifTags.GPSTAGS.get(k, k): v for k, v in gps_ifd.items()}
            lat = _convert_dms_to_deg(
                gps_map.get("GPSLatitude"), str(gps_map.get("GPSLatitudeRef", "N"))
            )
            lng = _convert_dms_to_deg(
                gps_map.get("GPSLongitude"), str(gps_map.get("GPSLongitudeRef", "E"))
            )
            if lat is not None and lng is not None:
                result["lat"] = lat
                result["lng"] = lng
    except Exception:
        pass
    return result


def create_blind_vault_preview(img: Image.Image, out_path: Path) -> None:
    """Create a server-side blurred & watermarked Blind-Vault preview image."""
    rgb = img.convert("RGB")
    w, h = rgb.size
    radius = max(14, min(28, int(min(w, h) * 0.06)))
    blurred = rgb.filter(ImageFilter.GaussianBlur(radius=radius))

    # Add translucent security overlay & subtle diagonal shield stripes
    overlay = Image.new("RGBA", (w, h), (10, 15, 28, 90))
    draw = ImageDraw.Draw(overlay)
    step = max(28, w // 12)
    for x in range(-h, w + h, step):
        draw.line([(x, 0), (x + h, h)], fill=(56, 189, 248, 32), width=2)

    # Center shield pill
    box_w = min(w - 24, 300)
    box_h = 54
    bx1 = (w - box_w) // 2
    by1 = (h - box_h) // 2
    draw.rounded_rectangle(
        [bx1, by1, bx1 + box_w, by1 + box_h],
        radius=12,
        fill=(15, 23, 42, 210),
        outline=(56, 189, 248, 220),
        width=2,
    )
    draw.text(
        (bx1 + 18, by1 + 12),
        "BLIND VAULT PROTECTED",
        fill=(125, 211, 252, 255),
    )
    draw.text(
        (bx1 + 18, by1 + 30),
        "Verify ownership to unlock photo",
        fill=(226, 232, 240, 240),
    )

    composed = Image.alpha_composite(blurred.convert("RGBA"), overlay).convert("RGB")
    composed.save(str(out_path), format="PNG", optimize=True)


def process_uploaded_image(
    raw_bytes: bytes, kind: str
) -> Dict[str, Any]:
    """Validate, normalize, hash, extract forensics, and optionally blur uploaded image."""
    img = Image.open(io.BytesIO(raw_bytes))
    exif_data = extract_exif_metadata(img)
    img = ImageOps.exif_transpose(img).convert("RGB")

    # Constrain large uploads while keeping crisp detail
    img.thumbnail((960, 960), Image.Resampling.LANCZOS)

    file_id = uuid.uuid4().hex[:12]
    filename = f"{kind}_{file_id}.png"
    full_path = UPLOAD_DIR / filename
    img.save(str(full_path), format="PNG", optimize=True)

    redacted_filename = ""
    if kind == "found":
        redacted_filename = f"redacted_{filename}"
        create_blind_vault_preview(img, UPLOAD_DIR / redacted_filename)

    dhash = compute_dhash(img)
    color_hist, dominant_colors = compute_color_histogram(img)

    return {
        "image_filename": filename,
        "redacted_image_filename": redacted_filename,
        "dhash": dhash,
        "color_hist": color_hist,
        "dominant_colors": dominant_colors,
        "exif": exif_data,
        "width": img.width,
        "height": img.height,
    }


def generate_synthetic_item_image(
    filename: str,
    shape: str,
    primary_rgb: Tuple[int, int, int],
    accent_rgb: Tuple[int, int, int],
    badge_text: str = "",
    make_redacted: bool = False,
) -> Dict[str, Any]:
    """Generate a crisp realistic product-card PNG for seeded demo & benchmark items."""
    w, h = 480, 360
    img = Image.new("RGB", (w, h), (240, 244, 250))
    draw = ImageDraw.Draw(img)

    # Subtle studio surface gradient / tabletop shadow
    draw.rectangle([0, 250, w, h], fill=(224, 230, 238))
    draw.ellipse([110, 255, 370, 295], fill=(195, 203, 216))

    cx, cy = w // 2, 165

    if shape == "headphones":
        # Headband arc
        draw.arc([cx - 95, cy - 105, cx + 95, cy + 60], 180, 360, fill=primary_rgb, width=18)
        # Earcups
        draw.rounded_rectangle([cx - 108, cy - 25, cx - 54, cy + 58], radius=22, fill=primary_rgb)
        draw.rounded_rectangle([cx + 54, cy - 25, cx + 108, cy + 58], radius=22, fill=primary_rgb)
        # Accent sticker/ring on left earcup
        draw.ellipse([cx - 94, cy + 2, cx - 68, cy + 28], fill=accent_rgb)
    elif shape == "backpack":
        # Handle + main pack
        draw.arc([cx - 32, cy - 125, cx + 32, cy - 85], 180, 360, fill=primary_rgb, width=10)
        draw.rounded_rectangle([cx - 88, cy - 100, cx + 88, cy + 96], radius=28, fill=primary_rgb)
        # Front pocket
        draw.rounded_rectangle([cx - 64, cy - 5, cx + 64, cy + 78], radius=16, fill=accent_rgb)
        # Zipper line
        draw.line([(cx - 58, cy + 12), (cx + 58, cy + 12)], fill=(235, 240, 246), width=4)
    elif shape == "wallet":
        draw.rounded_rectangle([cx - 110, cy - 66, cx + 110, cy + 66], radius=18, fill=primary_rgb)
        draw.line([(cx - 95, cy), (cx + 95, cy)], fill=accent_rgb, width=4)
        # Card peeking out
        draw.rounded_rectangle([cx + 22, cy - 86, cx + 92, cy - 42], radius=8, fill=accent_rgb)
    elif shape == "laptop":
        # Screen lid
        draw.rounded_rectangle([cx - 122, cy - 88, cx + 122, cy + 62], radius=14, fill=primary_rgb)
        draw.rounded_rectangle([cx - 110, cy - 76, cx + 110, cy + 50], radius=8, fill=(30, 41, 59))
        # Sticker mark on corner
        draw.polygon([(cx + 68, cy - 58), (cx + 96, cy - 30), (cx + 60, cy - 22)], fill=accent_rgb)
        # Base deck
        draw.rounded_rectangle([cx - 134, cy + 62, cx + 134, cy + 84], radius=6, fill=(148, 163, 184))
    elif shape == "watch":
        # Strap
        draw.rounded_rectangle([cx - 32, cy - 120, cx + 32, cy + 120], radius=14, fill=accent_rgb)
        # Case
        draw.rounded_rectangle([cx - 56, cy - 58, cx + 56, cy + 58], radius=24, fill=primary_rgb)
        draw.rounded_rectangle([cx - 44, cy - 46, cx + 44, cy + 46], radius=16, fill=(15, 23, 42))
        # Crown
        draw.rounded_rectangle([cx + 54, cy - 16, cx + 66, cy + 14], radius=4, fill=(203, 213, 225))
    elif shape == "keys":
        # Keyring + fob + key blade
        draw.ellipse([cx - 50, cy - 75, cx + 14, cy - 11], outline=(148, 163, 184), width=8)
        draw.rounded_rectangle([cx - 18, cy - 18, cx + 76, cy + 72], radius=18, fill=primary_rgb)
        draw.ellipse([cx + 12, cy + 10, cx + 46, cy + 44], fill=accent_rgb)
        draw.rectangle([cx - 64, cy - 10, cx - 22, cy + 82], fill=(180, 190, 204))
    else:
        draw.rounded_rectangle([cx - 85, cy - 85, cx + 85, cy + 85], radius=26, fill=primary_rgb)
        draw.ellipse([cx - 32, cy - 32, cx + 32, cy + 32], fill=accent_rgb)

    if badge_text:
        draw.rounded_rectangle([18, 18, 220, 48], radius=8, fill=(15, 23, 42))
        draw.text((30, 26), badge_text[:26], fill=(248, 250, 252))

    full_path = UPLOAD_DIR / filename
    img.save(str(full_path), format="PNG", optimize=True)

    redacted_filename = ""
    if make_redacted:
        redacted_filename = f"redacted_{filename}"
        create_blind_vault_preview(img, UPLOAD_DIR / redacted_filename)

    color_hist, dominant_colors = compute_color_histogram(img)
    return {
        "image_filename": filename,
        "redacted_image_filename": redacted_filename,
        "dhash": compute_dhash(img),
        "color_hist": color_hist,
        "dominant_colors": dominant_colors,
    }
