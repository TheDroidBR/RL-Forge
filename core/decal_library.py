"""
External Custom Decal Library for RL Forge (100% outside Rocket League's folder).

All imported decals, AlphaConsole packs (.zip / folder / .json + .png), thumbnails,
and saved source copies live strictly under `%APPDATA%/RLForge/custom_decals/`
(via `core.utils.get_data_dir()`). Zero non-UPK files are ever written into
`CookedPCConsole/` or `TAGame/`, keeping Rocket League completely clean for EAC.
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import time
import uuid
import zipfile
from pathlib import Path

from PIL import Image

from core.utils import get_data_dir

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}

BODY_ID_TO_TEMPLATE: dict[int, str] = {
    -1: "universal",
    0: "universal",
    23: "octane",
    4284: "fennec",
    403: "dominus",
}

TEMPLATE_TOKENS: dict[str, tuple[str, ...]] = {
    "universal": ("universal", "autouni", "global"),
    "octane": ("octane",),
    "fennec": ("fennec", "grain"),
    "dominus": ("dominus", "musclecar"),
}

_EXCLUDE_IMAGE_HINTS = ("thumb", "preview", "icon", "banner", "logo", "trimsheet", "kanji", "emblem", "chassis", "normal", "_n.", "specular", "_s.", "curv", "windshield", "window", "rim", "wheel")
_MASK_IMAGE_HINTS = ("mask", "_rgb", "bodymask", "skin_mask")
_LOGO_IMAGE_HINTS = ("logo", "trimsheet", "trim_sheet", "kanji", "emblem", "hoodlogo", "hood_logo", "hood", "crest", "badge")


def get_library_root() -> Path:
    root = get_data_dir() / "custom_decals"
    root.mkdir(parents=True, exist_ok=True)
    return root


def get_library_items_dir() -> Path:
    d = get_library_root() / "items"
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_applied_assets_dir() -> Path:
    """Storage for persisted copies referenced by active_swaps.json (outside RL folder)."""
    d = get_library_root() / "applied"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _index_path() -> Path:
    return get_library_root() / "library.json"


def _load_index() -> list[dict]:
    p = _index_path()
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_index(items: list[dict]) -> None:
    p = _index_path()
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)


def _slugify(text: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_-]+", "_", (text or "decal").strip()).strip("_").lower()
    return s[:40] or "decal"


def _detect_template_from_text(text: str) -> str | None:
    t = (text or "").lower()
    for tid, toks in TEMPLATE_TOKENS.items():
        if any(tok in t for tok in toks):
            if tid == "octane" and "zsr" in t:
                continue
            if tid == "dominus" and re.search(r"\bgt\b|_gt", t):
                continue
            return tid
    return None


def _is_mask_filename(name: str) -> bool:
    nl = name.lower()
    return any(h in nl for h in _MASK_IMAGE_HINTS)


def _is_logo_filename(name: str) -> bool:
    nl = name.lower()
    return any(h in nl for h in _LOGO_IMAGE_HINTS) and not _is_mask_filename(name)


def _is_excluded_filename(name: str) -> bool:
    nl = name.lower()
    return any(h in nl for h in _EXCLUDE_IMAGE_HINTS)


def _resolve_case_insensitive(base: Path, rel_name: str) -> Path | None:
    if not rel_name:
        return None
    cand = (base / rel_name).resolve()
    try:
        cand.relative_to(base.resolve())
    except ValueError:
        return None
    if cand.exists() and cand.is_file():
        return cand
    target_l = Path(rel_name).name.lower()
    for f in base.rglob("*"):
        if f.is_file() and f.name.lower() == target_l:
            return f
    return None


def _make_square_thumb(
    src_img: Path,
    dest_png: Path,
    size: int = 256,
    logo_img: Path | None = None,
) -> None:
    img = Image.open(src_img).convert("RGBA")
    w, h = img.size
    side = min(w, h)
    left = (w - side) // 2
    top = (h - side) // 2
    sq = img.crop((left, top, left + side, top + side)).resize((size, size), Image.Resampling.LANCZOS)
    if logo_img is not None and logo_img.exists():
        max_side = int(size * 0.58)
        with Image.open(logo_img) as lraw:
            logo_im = lraw.convert("RGBA")
            logo_im.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
            lw, lh = logo_im.size
            sq.alpha_composite(logo_im, ((size - lw) // 2, (size - lh) // 2))
    sq.save(dest_png, format="PNG")


def _save_normalized_png(src: Path, dest: Path) -> None:
    if src.suffix.lower() == ".png":
        shutil.copy2(src, dest)
    else:
        Image.open(src).convert("RGBA").save(dest, format="PNG")


def _parse_alphaconsole_json_entries(json_path: Path) -> list[dict]:
    """
    Parse common AlphaConsole DecalTextures JSON formats:
      - `{ "MyDecal": { "BodyID": 23, "Params": { "Diffuse": "...", "Mask": "..." } } }`
      - `{ "name": "...", "body_index": 23, "decal_texture": "...", "mask_texture": "..." }`
      - `{ "BodyID": 23, "SkinID": ..., "Diffuse": "...", ... }`
      - `[ { ... }, ... ]`
    Returns a list of normalized candidate dicts.
    """
    try:
        raw = json.loads(json_path.read_text(encoding="utf-8-sig"))
    except Exception:
        return []

    base_dir = json_path.parent
    raw_entries: list[tuple[str, dict]] = []
    if isinstance(raw, list):
        for i, item in enumerate(raw):
            if isinstance(item, dict):
                nm = str(item.get("name") or item.get("Name") or f"{json_path.stem}_{i + 1}")
                raw_entries.append((nm, item))
    elif isinstance(raw, dict):
        # Single decal object vs map of `{ "Decal Name": { ... } }`
        lower_keys = {k.lower() for k in raw.keys()}
        if any(k in lower_keys for k in ("bodyid", "body_index", "skinid", "diffuse", "decal_texture", "diffuse_texture", "params", "textures", "options")):
            nm = str(raw.get("name") or raw.get("Name") or json_path.stem)
            raw_entries.append((nm, raw))
        else:
            for k, v in raw.items():
                if isinstance(v, dict):
                    raw_entries.append((str(v.get("name") or v.get("Name") or k), v))

    parsed: list[dict] = []
    for name, obj in raw_entries:
        lower = {k.lower(): v for k, v in obj.items()}
        params = lower.get("params") if isinstance(lower.get("params"), dict) else {}
        plower = {k.lower(): v for k, v in params.items()}
        textures = lower.get("textures") if isinstance(lower.get("textures"), dict) else {}
        tlower = {k.lower(): v for k, v in textures.items()}
        options = lower.get("options") if isinstance(lower.get("options"), dict) else {}
        olower = {k.lower(): v for k, v in options.items()}

        # Detect car template from BodyID / body_index / Universal flag / Body name / entry name
        tid: str | None = None
        for key in ("bodyid", "body_index", "body_id"):
            val = lower.get(key)
            if val is not None:
                try:
                    tid = BODY_ID_TO_TEMPLATE.get(int(val))
                except (TypeError, ValueError):
                    pass
                if tid:
                    break
        if not tid and (lower.get("universal") is True or olower.get("universal") is True):
            tid = "universal"
        if not tid:
            tid = _detect_template_from_text(
                f"{lower.get('body', '')} {name} {json_path.stem} {base_dir.name}"
            )

        # Locate diffuse / skin / mask / TrimSheet logo texture paths
        def _pick_tex(dict_list: list[dict], keys: tuple[str, ...]) -> Path | None:
            for d in dict_list:
                for k in keys:
                    val = d.get(k)
                    if isinstance(val, str) and val.strip():
                        p = _resolve_case_insensitive(base_dir, val.strip())
                        if p:
                            return p
            return None

        diffuse_p = _pick_tex(
            [tlower, plower, lower],
            ("1_diffuse_skin", "diffuse", "decal_texture", "diffuse_texture", "skin", "bodydiffuse", "texture"),
        )
        mask_p = _pick_tex(
            [tlower, plower, lower],
            ("2_diffuse_skin_mask", "mask", "mask_texture", "bodymask", "skinmask", "skin_mask"),
        )
        logo_p = _pick_tex(
            [tlower, plower, lower],
            (
                "trimsheet", "trim_sheet", "logo", "1_logo", "decal_logo", "decallogo",
                "hoodlogo", "hood_logo", "universallogo", "universal_logo",
                "autologo", "auto_logo", "emblem", "icon_logo", "skin_logo",
                "team_logo", "teamlogo", "logo_texture", "trimsheet_texture",
            ),
        )
        thumb_p = _pick_tex(
            [lower, tlower, plower],
            ("thumbnail", "thumb", "icon", "preview"),
        )
        if diffuse_p is not None:
            parsed.append({
                "name": name.strip() or json_path.stem,
                "template_id": tid,
                "diffuse_path": diffuse_p,
                "mask_path": mask_p,
                "logo_path": logo_p,
                "thumb_path": thumb_p,
                "meta_raw": obj,
            })
    return parsed


def _discover_candidates_in_dir(root_dir: Path, fallback_name: str, fallback_template: str | None) -> list[dict]:
    """Find AlphaConsole JSON packs or raw diffuse/mask PNGs inside an extracted directory."""
    candidates: list[dict] = []
    used_diffuse: set[Path] = set()

    # 1. Try all JSON descriptors first (AlphaConsole standard)
    for jp in sorted(root_dir.rglob("*.json")):
        for entry in _parse_alphaconsole_json_entries(jp):
            if entry["diffuse_path"].resolve() in used_diffuse:
                continue
            used_diffuse.add(entry["diffuse_path"].resolve())
            if not entry["template_id"]:
                entry["template_id"] = fallback_template or _detect_template_from_text(fallback_name) or "octane"
            candidates.append(entry)

    if candidates:
        return candidates

    # 2. Fallback: heuristically pick diffuse + optional mask PNGs in folder
    imgs = [p for p in sorted(root_dir.rglob("*")) if p.is_file() and p.suffix.lower() in IMAGE_EXTS]
    if not imgs:
        return []

    masks = [p for p in imgs if _is_mask_filename(p.name)]
    logos = [p for p in imgs if _is_logo_filename(p.name)]
    thumbs = [p for p in imgs if "thumb" in p.name.lower() or "preview" in p.name.lower() or "icon" in p.name.lower()]
    diffs = [p for p in imgs if not _is_mask_filename(p.name) and not _is_logo_filename(p.name) and not _is_excluded_filename(p.name)]
    if not diffs:
        diffs = [p for p in imgs if not _is_mask_filename(p.name) and not _is_logo_filename(p.name)] or imgs

    # Prefer largest image file as primary diffuse
    diffs.sort(key=lambda p: p.stat().st_size, reverse=True)
    main_diff = diffs[0]
    best_mask = masks[0] if masks else None
    best_logo = next((p for p in logos if p.resolve() != main_diff.resolve()), None)
    best_thumb = thumbs[0] if thumbs else None
    tid = (
        fallback_template
        or _detect_template_from_text(f"{main_diff.stem} {main_diff.parent.name} {fallback_name}")
        or "octane"
    )
    nm = fallback_name if fallback_name and fallback_name.lower() not in ("assets", "textures", "images") else main_diff.stem
    return [{
        "name": nm,
        "template_id": tid,
        "diffuse_path": main_diff,
        "mask_path": best_mask,
        "logo_path": best_logo,
        "thumb_path": best_thumb,
        "meta_raw": None,
    }]


def _safe_extract_zip(zip_path: Path, dest_dir: Path) -> None:
    """Safely extract a zip archive while blocking path traversal (Zip Slip)."""
    dest_root = dest_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            if member.is_dir():
                continue
            ext = Path(member.filename).suffix.lower()
            if ext not in IMAGE_EXTS and ext != ".json":
                continue
            out_path = (dest_root / member.filename).resolve()
            try:
                out_path.relative_to(dest_root)
            except ValueError:
                continue
            out_path.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(member, "r") as src, open(out_path, "wb") as dst:
                shutil.copyfileobj(src, dst)


def _store_entry(
    *,
    name: str,
    template_id: str,
    diffuse_src: Path,
    mask_src: Path | None,
    logo_src: Path | None = None,
    thumb_src: Path | None,
    finish_preset: str,
    source_type: str,
    meta_raw: dict | None = None,
) -> dict:
    tid = template_id if template_id in TEMPLATE_TOKENS else "octane"
    decal_id = f"{_slugify(name)}_{uuid.uuid4().hex[:6]}"
    item_dir = get_library_items_dir() / decal_id
    item_dir.mkdir(parents=True, exist_ok=True)

    diff_dest = item_dir / "diffuse.png"
    _save_normalized_png(diffuse_src, diff_dest)

    has_mask = False
    if mask_src is not None and mask_src.exists():
        _save_normalized_png(mask_src, item_dir / "mask.png")
        has_mask = True

    has_logo = False
    if logo_src is not None and logo_src.exists():
        _save_normalized_png(logo_src, item_dir / "logo.png")
        has_logo = True

    thumb_dest = item_dir / "thumb.png"
    if thumb_src is not None and thumb_src.exists():
        _make_square_thumb(thumb_src, thumb_dest, 256)
    else:
        _make_square_thumb(
            diff_dest,
            thumb_dest,
            256,
            logo_img=(item_dir / "logo.png") if has_logo else None,
        )

    if meta_raw is not None:
        (item_dir / "meta.json").write_text(json.dumps(meta_raw, indent=2, ensure_ascii=False), encoding="utf-8")

    with Image.open(diff_dest) as im:
        width, height = im.size

    entry = {
        "id": decal_id,
        "name": (name or diffuse_src.stem).strip()[:80],
        "template_id": tid,
        "finish_preset": "custom" if has_mask else (finish_preset if finish_preset in ("matte", "metallic") else "matte"),
        "has_mask": has_mask,
        "has_logo": has_logo,
        "has_thumb": True,
        "width": width,
        "height": height,
        "diffuse_path": str(diff_dest),
        "mask_path": str(item_dir / "mask.png") if has_mask else None,
        "logo_path": str(item_dir / "logo.png") if has_logo else None,
        "thumb_path": str(thumb_dest),
        "source_type": source_type,
        "created_at": time.time(),
    }
    return entry


def import_to_library(
    source_path: str | Path,
    *,
    name: str | None = None,
    template_id: str | None = None,
    mask_path: str | Path | None = None,
    logo_path: str | Path | None = None,
    thumb_path: str | Path | None = None,
    finish_preset: str = "matte",
) -> list[dict]:
    """
    Import a single image, an AlphaConsole `.zip` pack, or a folder into the external
    RL Forge library (`%APPDATA%/RLForge/custom_decals/items/`). Never touches RL folder.
    Returns the list of newly imported library entries.
    """
    src = Path(source_path)
    if not src.exists():
        raise FileNotFoundError(f"Source not found: {src}")

    forced_tid = template_id if (template_id and template_id in TEMPLATE_TOKENS) else None
    stored: list[dict] = []

    if src.is_file() and src.suffix.lower() in IMAGE_EXTS:
        tid = forced_tid or _detect_template_from_text(src.stem) or "octane"
        stored.append(_store_entry(
            name=name or src.stem,
            template_id=tid,
            diffuse_src=src,
            mask_src=Path(mask_path) if mask_path else None,
            logo_src=Path(logo_path) if logo_path else None,
            thumb_src=Path(thumb_path) if thumb_path else None,
            finish_preset=finish_preset,
            source_type="image",
        ))
    elif src.is_file() and src.suffix.lower() == ".zip":
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            _safe_extract_zip(src, td_p)
            cands = _discover_candidates_in_dir(td_p, name or src.stem, forced_tid)
            if not cands:
                raise ValueError("No supported decal textures (.png/.jpg/.json) found inside ZIP archive.")
            for c in cands:
                stored.append(_store_entry(
                    name=name if (name and len(cands) == 1) else c["name"],
                    template_id=forced_tid or c["template_id"] or "octane",
                    diffuse_src=c["diffuse_path"],
                    mask_src=c["mask_path"],
                    logo_src=Path(logo_path) if logo_path else c.get("logo_path"),
                    thumb_src=c["thumb_path"],
                    finish_preset=finish_preset,
                    source_type="alphaconsole_zip",
                    meta_raw=c.get("meta_raw"),
                ))
    elif src.is_dir():
        cands = _discover_candidates_in_dir(src, name or src.name, forced_tid)
        if not cands:
            raise ValueError("No supported decal textures (.png/.jpg/.json) found inside folder.")
        for c in cands:
            stored.append(_store_entry(
                name=name if (name and len(cands) == 1) else c["name"],
                template_id=forced_tid or c["template_id"] or "octane",
                diffuse_src=c["diffuse_path"],
                mask_src=c["mask_path"],
                logo_src=Path(logo_path) if logo_path else c.get("logo_path"),
                thumb_src=c["thumb_path"],
                finish_preset=finish_preset,
                source_type="alphaconsole_folder",
                meta_raw=c.get("meta_raw"),
            ))
    else:
        raise ValueError(f"Unsupported decal import format: {src.suffix or src.name}")

    items = _load_index()
    items.extend(stored)
    _save_index(items)
    return stored


def list_library_decals(template_id: str | None = None) -> list[dict]:
    items = _load_index()
    kept: list[dict] = []
    valid: list[dict] = []
    dirty = False
    for it in items:
        dp = Path(it.get("diffuse_path", ""))
        if not dp.exists():
            dirty = True
            continue
        item_dir = dp.parent
        logo_file = item_dir / "logo.png"
        orig_file = item_dir / "diffuse_orig.png"
        if not it.get("has_logo") and logo_file.exists() and not orig_file.exists():
            it["has_logo"] = True
            it["logo_path"] = str(logo_file)
            thumb_file = item_dir / "thumb.png"
            try:
                _make_square_thumb(dp, thumb_file, 256, logo_img=logo_file)
                it["has_thumb"] = True
                it["thumb_path"] = str(thumb_file)
            except Exception:
                pass
            dirty = True
        kept.append(it)
        if template_id and template_id != "all" and it.get("template_id") != template_id:
            continue
        valid.append(it)
    if dirty:
        _save_index(kept)
    # Newest first
    valid.sort(key=lambda x: x.get("created_at", 0), reverse=True)
    return valid


def get_library_decal(decal_id: str) -> dict | None:
    for it in _load_index():
        if it.get("id") == decal_id:
            return it
    return None


def get_library_asset_path(decal_id: str, kind: str = "thumb") -> Path | None:
    if not decal_id or any(ch in decal_id for ch in ("/", "\\", "..")):
        return None
    item_dir = (get_library_items_dir() / decal_id).resolve()
    try:
        item_dir.relative_to(get_library_items_dir().resolve())
    except ValueError:
        return None
    fn = {"thumb": "thumb.png", "diffuse": "diffuse.png", "mask": "mask.png", "logo": "logo.png"}.get(kind)
    if not fn:
        return None
    p = item_dir / fn
    return p if p.exists() else None


def delete_library_decal(decal_id: str) -> bool:
    items = _load_index()
    remaining = [it for it in items if it.get("id") != decal_id]
    if len(remaining) == len(items):
        return False
    _save_index(remaining)
    item_dir = (get_library_items_dir() / decal_id).resolve()
    try:
        item_dir.relative_to(get_library_items_dir().resolve())
        if item_dir.exists():
            shutil.rmtree(item_dir, ignore_errors=True)
    except ValueError:
        pass
    return True
