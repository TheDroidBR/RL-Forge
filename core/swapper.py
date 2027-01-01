"""
Swapper — high-level item swap/restore logic.
Uses upk.py for all binary operations.
"""

import os
import shutil
import csv
import json
import requests
from pathlib import Path
from core.utils import get_base_dir, get_data_dir
from core.i18n import t
from .upk import (
    decrypt_upk, encrypt_upk, patch_names,
    get_material_and_chassis_names, detect_names_from_file,
    get_wheel_and_mesh_names, detect_wheel_names_from_file
)

PRODUCTS_URL = "https://raw.githubusercontent.com/ShinyEmii/Toga-Files/refs/heads/master/products.csv"
AUTO_UPDATE_INTERVAL_SEC = 6 * 3600  # 6 hours

CONFIG_FILE  = get_data_dir() / "data" / "config.json"
CSV_FILE     = get_data_dir() / "data" / "products.csv"
BUNDLED_CSV_FILE = get_base_dir() / "data" / "products.csv"


# ─────────────────────────────────────────────────────────────────────────────
# Config
# ─────────────────────────────────────────────────────────────────────────────

def load_config() -> dict:
    if CONFIG_FILE.exists():
        with open(CONFIG_FILE, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    return {}

def save_config(cfg: dict) -> None:
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)


# ─────────────────────────────────────────────────────────────────────────────
# Products CSV
# ─────────────────────────────────────────────────────────────────────────────

def _count_csv_items(path: Path) -> int:
    if not path.exists():
        return 0
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            return sum(1 for row in reader if row.get("Name", "").strip())
    except Exception:
        return 0


def _validate_products_csv_bytes(raw: bytes) -> tuple[bool, int, str | None]:
    """Verify downloaded CSV is valid UTF-8, has required columns, and enough rows."""
    import io
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        return False, 0, f"Invalid UTF-8 CSV: {e}"
    reader = csv.DictReader(io.StringIO(text))
    fields = set(reader.fieldnames or [])
    if not {"ID", "Name", "Label", "Slot"}.issubset(fields):
        return False, 0, f"Missing required CSV columns: {sorted(fields)}"
    count = sum(1 for row in reader if row.get("Name", "").strip())
    if count < 1000:
        return False, count, f"Suspiciously small products.csv ({count} items)"
    return True, count, None


def fetch_products_csv(progress_cb=None, force: bool = True) -> dict:
    """
    Download the latest products.csv from Toga-Files safely and atomically.
    Uses ETag (If-None-Match) + SHA-256 + cooldown when force=False so startup
    auto-updates are fast, low-bandwidth, and never corrupt the local database.
    """
    import hashlib
    import time

    now = time.time()
    cfg = load_config()
    prev_count = _count_csv_items(CSV_FILE)
    last_check = float(cfg.get("products_last_check", 0) or 0)

    if not force and CSV_FILE.exists() and (now - last_check) < AUTO_UPDATE_INTERVAL_SEC:
        return {
            "updated": False,
            "skipped": True,
            "not_modified": False,
            "count": prev_count,
            "previous_count": prev_count,
            "added": 0,
        }

    if progress_cb:
        progress_cb("Baixando products.csv...")

    headers = {"User-Agent": "RL-Forge-Updater"}
    saved_etag = cfg.get("products_etag", "")
    if not force and saved_etag and CSV_FILE.exists():
        headers["If-None-Match"] = saved_etag

    try:
        resp = requests.get(PRODUCTS_URL, headers=headers, timeout=15 if not force else 20)
    except Exception as e:
        if force:
            raise
        return {
            "updated": False,
            "skipped": False,
            "offline": True,
            "error": str(e),
            "count": prev_count,
            "previous_count": prev_count,
            "added": 0,
        }

    if resp.status_code == 304:
        cfg["products_last_check"] = now
        save_config(cfg)
        return {
            "updated": False,
            "skipped": False,
            "not_modified": True,
            "count": prev_count,
            "previous_count": prev_count,
            "added": 0,
        }

    resp.raise_for_status()
    raw = resp.content

    valid, new_count, err = _validate_products_csv_bytes(raw)
    if not valid:
        raise ValueError(f"products.csv remoto inválido: {err}")

    new_sha = hashlib.sha256(raw).hexdigest()
    local_sha = ""
    if CSV_FILE.exists():
        try:
            local_sha = hashlib.sha256(CSV_FILE.read_bytes()).hexdigest()
        except Exception:
            local_sha = ""

    new_etag = resp.headers.get("ETag", "")
    if new_sha == local_sha:
        cfg["products_last_check"] = now
        if new_etag:
            cfg["products_etag"] = new_etag
        cfg["products_sha256"] = new_sha
        cfg["products_count"] = new_count
        save_config(cfg)
        return {
            "updated": False,
            "skipped": False,
            "not_modified": True,
            "count": new_count,
            "previous_count": prev_count,
            "added": 0,
        }

    CSV_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = CSV_FILE.with_suffix(".tmp_csv")
    try:
        with open(tmp_path, "wb") as f:
            f.write(raw)
        os.replace(tmp_path, CSV_FILE)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except Exception:
                pass

    cfg["products_last_check"] = now
    if new_etag:
        cfg["products_etag"] = new_etag
    cfg["products_sha256"] = new_sha
    cfg["products_count"] = new_count
    save_config(cfg)

    if progress_cb:
        progress_cb(f"products.csv atualizado com sucesso! ({new_count} itens)")

    return {
        "updated": True,
        "skipped": False,
        "not_modified": False,
        "count": new_count,
        "previous_count": prev_count,
        "added": max(0, new_count - prev_count),
    }


def load_products() -> list[dict]:
    """Load all products from the persistent CSV, falling back to the bundled CSV if missing."""
    csv_path = CSV_FILE
    if not csv_path.exists() and BUNDLED_CSV_FILE.exists():
        try:
            CSV_FILE.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(BUNDLED_CSV_FILE, CSV_FILE)
            csv_path = CSV_FILE
        except Exception:
            csv_path = BUNDLED_CSV_FILE
    if not csv_path.exists():
        return []
    with open(csv_path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        return [row for row in reader if row.get("Name", "").strip()]

def filter_products(products: list[dict], query: str = "", slot: str = "") -> list[dict]:
    """Filter products by search query and/or slot type, with multi-term fuzzy matching and paint color shorthand mappings."""
    result = products
    if slot and slot != "Todos":
        result = [p for p in result if p.get("Slot", "").strip().lower() == slot.lower()]
    if query:
        terms = [t.strip().lower() for t in query.split() if t.strip()]
        if terms:
            filtered = []
            for p in result:
                label_l = p.get("Label", "").lower()
                name_l = p.get("Name", "").lower()
                
                match = True
                for term in terms:
                    # Specialized shorthand mappings for paint colors
                    if term == "tw" and ("titanium white" in label_l or "tw" in label_l or "tw" in name_l):
                        continue
                    if term == "bs" and ("burnt sienna" in label_l or "bs" in label_l or "bs" in name_l):
                        continue
                    if term == "fg" and ("forest green" in label_l or "fg" in label_l or "fg" in name_l):
                        continue
                    if term == "sb" and ("sky blue" in label_l or "sb" in label_l or "sb" in name_l):
                        continue
                    if term == "bk" and ("black" in label_l or "bk" in label_l or "bk" in name_l):
                        continue
                    if term == "cr" and ("crimson" in label_l or "cr" in label_l or "cr" in name_l):
                        continue
                    if term == "cb" and ("cobalt" in label_l or "cb" in label_l or "cb" in name_l):
                        continue
                    if term == "sf" and ("saffron" in label_l or "sf" in label_l or "sf" in name_l):
                        continue
                    if term == "lm" and ("lime" in label_l or "lm" in label_l or "lm" in name_l):
                        continue
                    if term in label_l or term in name_l:
                        continue
                    match = False
                    break
                if match:
                    filtered.append(p)
            result = filtered
    return result

def get_slots(products: list[dict]) -> list[str]:
    """Return unique slot names."""
    slots = sorted({p.get("Slot", "").strip() for p in products if p.get("Slot", "").strip()})
    return ["Todos"] + slots


# ─────────────────────────────────────────────────────────────────────────────
# Paint color / variant helpers
# ─────────────────────────────────────────────────────────────────────────────

# RL paint color names and their display hex colors (UI only)
RL_PAINT_COLORS: dict[str, str] = {
    "Titanium White": "#f0f0f0",
    "Forest Green":   "#228b22",
    "Burnt Sienna":   "#8b4513",
    "Sky Blue":       "#87ceeb",
    "Black":          "#2a2a2a",
    "White":          "#f0f0f0",
    "Grey":           "#808080",
    "Gray":           "#808080",
    "Crimson":        "#dc143c",
    "Pink":           "#ff69b4",
    "Cobalt":         "#0047ab",
    "Saffron":        "#ffaa00",
    "Yellow":         "#ffd700",
    "Lime":           "#7cfc00",
    "Orange":         "#ff8c00",
    "Purple":         "#9b59b6",
    "Unpainted":      "#555577",
}

# Internal suffixes used by Rocket League for name-table painting
PAINT_INTERNAL_NAMES: dict[str, list[str]] = {
    "Titanium White": ["TW", "TitaniumWhite", "White"],
    "Black":          ["Black"],
    "Crimson":        ["Crimson"],
    "Cobalt":         ["Cobalt"],
    "Sky Blue":       ["SkyBlue"],
    "Burnt Sienna":   ["BurntSienna", "BS"],
    "Saffron":        ["Saffron"],
    "Lime":           ["Lime"],
    "Forest Green":   ["ForestGreen", "FG"],
    "Orange":         ["Orange"],
    "Purple":         ["Purple"],
    "Pink":           ["Pink"],
    "Gray":           ["Grey", "Gray"],
    "Grey":           ["Grey", "Gray"],
}

# Sorted longest-first so "Sky Blue" matches before "Blue"
_PAINT_SUFFIXES = sorted(RL_PAINT_COLORS.keys(), key=len, reverse=True)


def get_base_label(label: str) -> str:
    """Strip paint color suffix to get the canonical item name."""
    s = label.strip()
    for color in _PAINT_SUFFIXES:
        if s.lower().endswith(" " + color.lower()):
            return s[: -(len(color) + 1)].strip()
    return s


def get_item_color(label: str) -> str | None:
    """Return the paint color name of an item label, or None if unpainted."""
    s = label.strip()
    for color in _PAINT_SUFFIXES:
        if s.lower().endswith(" " + color.lower()):
            return color
    return None


def get_color_variants(products: list[dict], item: dict) -> list[dict]:
    """
    Return all painted variants of an item (same slot + same base label),
    sorted: unpainted first, then alphabetically by color.
    """
    base  = get_base_label(item.get("Label", ""))
    slot  = item.get("Slot", "").strip().lower()
    result = []
    for p in products:
        if p.get("Slot", "").strip().lower() != slot:
            continue
        if get_base_label(p.get("Label", "")) == base:
            result.append(p)
    # Unpainted first
    result.sort(key=lambda p: (get_item_color(p.get("Label", "")) is not None,
                                get_item_color(p.get("Label", "")) or ""))
    return result



# ─────────────────────────────────────────────────────────────────────────────
# Backup management
# ─────────────────────────────────────────────────────────────────────────────

def get_backup_dir(pkg_dir: str) -> Path:
    cfg = load_config()
    platform = cfg.get("active_platform", "epic")
    
    backup = cfg.get("backup_dir", "")
    if backup:
        return Path(backup) / platform.title()
        
    suffix = "_Epic" if platform == "epic" else "_Steam"
    return Path(pkg_dir).parent / f"_RL_Forge_Backups{suffix}"

def _get_manifest_path(pkg_dir: str) -> Path:
    return get_backup_dir(pkg_dir) / "active_swaps.json"


def _file_sha256(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _rgb_tuple_to_hex(rgb: tuple[float, float, float] | None) -> str | None:
    if rgb is None:
        return None
    r, g, b = [max(0, min(255, round(c * 255))) for c in rgb]
    return f"#{r:02x}{g:02x}{b:02x}"


def load_active_swaps(pkg_dir: str) -> dict[str, dict]:
    """Load persisted swap recipes stored alongside backups for the active platform."""
    mpath = _get_manifest_path(pkg_dir)
    if not mpath.exists():
        return {}
    try:
        with open(mpath, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_active_swaps(pkg_dir: str, swaps_map: dict[str, dict]) -> None:
    mpath = _get_manifest_path(pkg_dir)
    mpath.parent.mkdir(parents=True, exist_ok=True)
    tmp = mpath.with_suffix(".tmp_json")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(swaps_map, f, indent=2)
        os.replace(tmp, mpath)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except Exception:
                pass


def record_active_swap(
    pkg_dir: str,
    orig: dict,
    target: dict,
    rgb_color: tuple[float, float, float] | None = None,
    rgb_color_flame: tuple[float, float, float] | None = None,
    rgb_intensity: float = 1.0,
    neon_preset: str | None = None,
    neon_color: str | None = None,
    neon_color_2: str | None = None,
    infinium_black: bool = False,
    custom_decal: dict | None = None,
) -> None:
    """Persist swap recipe + applied file hash so swaps can be repaired after a game update."""
    import time
    orig_name = orig["Name"].strip()
    target_name = target["Name"].strip()
    orig_pkg = orig.get("Package", "").strip() or orig_name
    target_pkg = target.get("Package", "").strip() or target_name
    game_file = Path(pkg_dir) / f"{orig_pkg}_SF.upk"
    if not game_file.exists():
        return

    tex_file = Path(pkg_dir) / f"{orig_pkg}_T_SF.upk"
    swaps_map = load_active_swaps(pkg_dir)
    swaps_map[orig_pkg] = {
        "orig_name": orig_name,
        "target_name": target_name,
        "orig_package": orig_pkg,
        "target_package": target_pkg,
        "slot": target.get("Slot", "").strip() or orig.get("Slot", "").strip(),
        "hex_color": _rgb_tuple_to_hex(rgb_color),
        "hex_color_flame": _rgb_tuple_to_hex(rgb_color_flame),
        "rgb_intensity": float(rgb_intensity),
        "neon_preset": neon_preset if (neon_preset and neon_preset != "off") else None,
        "neon_color": neon_color if (neon_preset and neon_preset != "off") else None,
        "neon_color_2": neon_color_2 if (neon_preset and neon_preset != "off") else None,
        "infinium_black": bool(infinium_black),
        "custom_decal": custom_decal,
        "applied_sha256": _file_sha256(game_file),
        "applied_size": game_file.stat().st_size,
        "tex_applied_sha256": _file_sha256(tex_file) if tex_file.exists() else None,
        "applied_at": time.time(),
    }
    save_active_swaps(pkg_dir, swaps_map)


def list_backups(pkg_dir: str) -> list[dict]:
    """Return list of active swaps (files that have a backup), including update-repair status."""
    backup_dir = get_backup_dir(pkg_dir)
    if not backup_dir.exists():
        return []
    manifest = load_active_swaps(pkg_dir)
    products_by_name = {p["Name"]: p for p in load_products()} if manifest else {}
    result = []
    for upk in backup_dir.glob("*_SF.upk"):
        if upk.name.endswith("_T_SF.upk"):
            continue

        item_pkg = upk.stem.replace("_SF", "")
        game_file = Path(pkg_dir) / upk.name
        exists_in_game = game_file.exists()

        try:
            backup_size = upk.stat().st_size
            with open(upk, "rb") as f:
                f.read(10)
            is_readable = True
        except Exception:
            backup_size = 0
            is_readable = False

        recipe = manifest.get(item_pkg)
        has_recipe = recipe is not None
        needs_repair = False
        target_label = None
        orig_label = None
        if recipe:
            t_item = products_by_name.get(recipe.get("target_name", ""))
            o_item = products_by_name.get(recipe.get("orig_name", ""))
            if recipe.get("custom_decal"):
                tpl_lbl = str(recipe["custom_decal"].get("template_id", "")).title()
                target_label = f"Custom Decal ({tpl_lbl})" if tpl_lbl else "Custom Decal"
            else:
                target_label = (t_item.get("Label") if t_item else None) or recipe.get("target_name")
            orig_label = (o_item.get("Label") if o_item else None) or recipe.get("orig_name")
            if not exists_in_game:
                needs_repair = True
            else:
                try:
                    cur_sz = game_file.stat().st_size
                    expected_sz = recipe.get("applied_size")
                    expected_sha = recipe.get("applied_sha256")
                    if expected_sz is not None and cur_sz != expected_sz:
                        needs_repair = True
                    elif expected_sha and _file_sha256(game_file) != expected_sha:
                        needs_repair = True
                except Exception:
                    needs_repair = True

        result.append({
            "name":           item_pkg,
            "file":           upk.name,
            "backup_path":    str(upk),
            "exists_in_game": exists_in_game,
            "backup_size":    backup_size,
            "is_readable":    is_readable,
            "has_recipe":     has_recipe,
            "needs_repair":   needs_repair,
            "target_name":    recipe.get("target_name") if recipe else None,
            "target_label":   target_label,
            "orig_label":     orig_label,
        })
    return result


def repair_all_swaps(pkg_dir: str, only_outdated: bool = False, log_cb=None) -> dict:
    """
    Re-apply all recorded swaps after a Rocket League update resets CookedPCConsole files.
    When a file in CookedPCConsole no longer matches the recorded applied SHA-256 (i.e. was
    overwritten by an official game update), its backup is refreshed with the new original
    file BEFORE re-applying the swap so future restores always return the current game build.
    """
    writable, err_reason = check_folder_writable(pkg_dir)
    if not writable:
        if err_reason == "permission_denied":
            raise PermissionError(t("err_permission_denied", "Acesso negado ao gravar na pasta do jogo. Por favor, execute o RL Forge como Administrador!"))
        raise RuntimeError(f"Não foi possível acessar a pasta do Rocket League: {err_reason}")

    manifest = load_active_swaps(pkg_dir)
    if not manifest:
        return {
            "total": 0,
            "repaired": 0,
            "skipped": 0,
            "failed": 0,
            "errors": [],
        }

    products_by_name = {p["Name"]: p for p in load_products()}
    backup_dir = get_backup_dir(pkg_dir)
    repaired = skipped = failed = 0
    errors: list[str] = []

    def _hex_to_rgb(hx: str | None) -> tuple[float, float, float] | None:
        if not hx:
            return None
        h = hx.lstrip("#")
        if len(h) != 6:
            return None
        return (int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0)

    for pkg_key, recipe in list(manifest.items()):
        orig_name = recipe.get("orig_name", "")
        target_name = recipe.get("target_name", "")
        orig_pkg = recipe.get("orig_package", pkg_key)
        game_file = Path(pkg_dir) / f"{orig_pkg}_SF.upk"
        game_tex = Path(pkg_dir) / f"{orig_pkg}_T_SF.upk"
        backup_file = backup_dir / f"{orig_pkg}_SF.upk"
        backup_tex = backup_dir / f"{orig_pkg}_T_SF.upk"

        expected_sha = recipe.get("applied_sha256")
        file_changed = True
        if game_file.exists() and expected_sha:
            try:
                file_changed = _file_sha256(game_file) != expected_sha
            except Exception:
                file_changed = True

        if only_outdated and not file_changed:
            skipped += 1
            if log_cb:
                log_cb(f"⏭️ {orig_pkg}: já está aplicado, pulando.")
            continue

        orig_item = products_by_name.get(orig_name)
        target_item = products_by_name.get(target_name)
        custom_decal_cfg = recipe.get("custom_decal")
        if custom_decal_cfg:
            if not orig_item:
                failed += 1
                msg = f"{orig_pkg}: item não encontrado no products.csv ({orig_name})"
                errors.append(msg)
                if log_cb:
                    log_cb(f"❌ {msg}")
                continue
        elif not orig_item or not target_item:
            failed += 1
            msg = f"{orig_pkg}: item não encontrado no products.csv ({orig_name} -> {target_name})"
            errors.append(msg)
            if log_cb:
                log_cb(f"❌ {msg}")
            continue

        # Refresh backup with the newly updated official game file before re-applying
        if file_changed and game_file.exists() and game_file.stat().st_size > 10240:
            backup_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(game_file, backup_file)
            if log_cb:
                log_cb(f"🔄 Backup atualizado com a nova versão do jogo: {backup_file.name}")
            if game_tex.exists() and game_tex.stat().st_size > 256:
                tex_sha = recipe.get("tex_applied_sha256")
                if not tex_sha or _file_sha256(game_tex) != tex_sha:
                    shutil.copy2(game_tex, backup_tex)

        # Also refresh target backup if target itself was previously backed up and updated by the game
        target_pkg = recipe.get("target_package", target_name)
        if target_pkg.lower() not in manifest:
            target_bkp = backup_dir / f"{target_pkg}_SF.upk"
            target_game = Path(pkg_dir) / f"{target_pkg}_SF.upk"
            if target_bkp.exists() and target_game.exists() and target_game.stat().st_size > 10240:
                if _file_sha256(target_game) != _file_sha256(target_bkp):
                    shutil.copy2(target_game, target_bkp)

        if custom_decal_cfg:
            if log_cb:
                log_cb(f"🔧 Reparando Custom Decal: {orig_item.get('Label', orig_name)}")
            try:
                from core.decal_injector import apply_custom_decal_swap
                apply_custom_decal_swap(
                    orig_item,
                    template_id=custom_decal_cfg.get("template_id", "octane"),
                    diffuse_image_path=custom_decal_cfg["diffuse_path"],
                    pkg_dir=pkg_dir,
                    mask_image_path=custom_decal_cfg.get("mask_path"),
                    logo_image_path=custom_decal_cfg.get("logo_path"),
                    finish_preset=custom_decal_cfg.get("finish_preset", "matte"),
                    thumb_mode=custom_decal_cfg.get("thumb_mode", "auto"),
                    thumb_image_path=custom_decal_cfg.get("thumb_path"),
                    resolution=int(custom_decal_cfg.get("resolution", 2048)),
                    log_cb=log_cb,
                )
                repaired += 1
            except Exception as e:
                failed += 1
                msg = f"{orig_pkg}: {e}"
                errors.append(msg)
                if log_cb:
                    log_cb(f"❌ Falha ao reparar custom decal {orig_pkg}: {e}")
            continue

        if log_cb:
            log_cb(f"🔧 Reparando: {orig_item.get('Label', orig_name)} → {target_item.get('Label', target_name)}")

        try:
            swap(
                orig_item,
                target_item,
                pkg_dir,
                log_cb=log_cb,
                rgb_color=_hex_to_rgb(recipe.get("hex_color")),
                rgb_color_flame=_hex_to_rgb(recipe.get("hex_color_flame")),
                rgb_intensity=float(recipe.get("rgb_intensity", 1.0)),
                neon_preset=recipe.get("neon_preset"),
                neon_color=recipe.get("neon_color"),
                neon_color_2=recipe.get("neon_color_2"),
                infinium_black=bool(recipe.get("infinium_black", False)),
            )
            repaired += 1
        except Exception as e:
            failed += 1
            msg = f"{orig_pkg}: {e}"
            errors.append(msg)
            if log_cb:
                log_cb(f"❌ Falha ao reparar {orig_pkg}: {e}")

    return {
        "total": len(manifest),
        "repaired": repaired,
        "skipped": skipped,
        "failed": failed,
        "errors": errors,
    }

def restore_item(item_name: str, pkg_dir: str, log_cb=None) -> None:
    """Restore a single item from backup."""
    backup_dir = get_backup_dir(pkg_dir)
    backup_file = backup_dir / f"{item_name}_SF.upk"
    if not backup_file.exists():
        raise FileNotFoundError(f"Backup não encontrado: {backup_file}")
    dest = Path(pkg_dir) / f"{item_name}_SF.upk"
    shutil.copy2(backup_file, dest)
    backup_file.unlink()
    if log_cb:
        log_cb(t("log_restored", "✅ Restored: {name}").format(name=item_name))

    # Also restore corresponding texture file if it exists
    backup_tex = backup_dir / f"{item_name}_T_SF.upk"
    if backup_tex.exists():
        dest_tex = Path(pkg_dir) / f"{item_name}_T_SF.upk"
        if backup_tex.stat().st_size <= 256:
            # Placeholder created because original item didn't have _T_SF originally
            dest_tex.unlink(missing_ok=True)
            backup_tex.unlink(missing_ok=True)
        else:
            shutil.copy2(backup_tex, dest_tex)
            backup_tex.unlink()
        if log_cb:
            log_cb(t("log_restored_textures", "🎨 Restored textures for: {name}").format(name=item_name))

    # Remove entry from active_swaps manifest
    swaps_map = load_active_swaps(pkg_dir)
    if item_name in swaps_map:
        swaps_map.pop(item_name, None)
        save_active_swaps(pkg_dir, swaps_map)

def restore_all(pkg_dir: str, log_cb=None) -> None:
    """Restore all backed-up items."""
    backups = list_backups(pkg_dir)
    if not backups:
        if log_cb:
            log_cb(t("log_no_backups", "ℹ️ No backups found."))
        return
    for b in backups:
        restore_item(b["name"], pkg_dir, log_cb)

def prettify_filename(filename: str) -> str:
    """Convert a raw upk filename into a friendly, readable Portuguese name."""
    import re
    # Strip suffixes like _SF or _T, and also extension .upk
    name = filename.replace("_SF", "").replace("_T", "")
    if name.lower().endswith(".upk"):
        name = name[:-4]
    
    # Prefix mapping to friendly Portuguese slot names
    prefix_map = {
        "antenna": "Antena",
        "decal": "Decalque",
        "goalexplosion": "Explosão de Gol",
        "wheels": "Rodas",
        "wheel": "Rodas",
        "topper": "Topper",
        "body": "Carro",
        "trail": "Rastro",
        "engineaudio": "Áudio de Motor",
        "boost": "Boost",
    }
    
    parts = name.split("_")
    if not parts:
        return name
        
    prefix = parts[0].lower()
    
    # Check if there are other parts. If not, just title case the name.
    if len(parts) == 1:
        rest = re.sub(r'(?<!^)(?=[A-Z])', ' ', parts[0])
        return rest.title()
        
    # Translate or capitalize the prefix dynamically as fallback
    slot_name = prefix_map.get(prefix, prefix.capitalize())
    
    rest = " ".join(parts[1:])
    # Prettify camelCase (e.g. AlphaReward -> Alpha Reward)
    rest = re.sub(r'(?<!^)(?=[A-Z])', ' ', rest)
    rest = rest.replace("_", " ").strip()
    return f"{slot_name}: {rest}"


# ─────────────────────────────────────────────────────────────────────────────
# Core swap
# ─────────────────────────────────────────────────────────────────────────────

def check_folder_writable(pkg_dir: str | Path) -> tuple[bool, str | None]:
    """Test if Rocket League's CookedPCConsole and backup directory are writable (non-UAC blocked)."""
    p = Path(pkg_dir)
    if not p.exists():
        return False, "folder_not_found"

    # Test writing directly into the CookedPCConsole folder
    test_file = p / f".rl_forge_wtest_{os.getpid()}.tmp"
    try:
        with open(test_file, "wb") as f:
            f.write(b"ok")
        test_file.unlink(missing_ok=True)
    except PermissionError:
        return False, "permission_denied"
    except Exception as e:
        return False, str(e)

    # Test writing in the backup directory
    b_dir = get_backup_dir(str(p))
    try:
        b_dir.mkdir(parents=True, exist_ok=True)
        b_test = b_dir / f".rl_forge_wtest_{os.getpid()}.tmp"
        with open(b_test, "wb") as f:
            f.write(b"ok")
        b_test.unlink(missing_ok=True)
    except PermissionError:
        return False, "permission_denied"
    except Exception as e:
        return False, str(e)

    return True, None


def _execute_single_upk_swap(
    orig_name: str,
    target_name: str,
    orig_package: str,
    target_package: str,
    orig_aes: str | None,
    target_aes: str | None,
    pkg_dir: str,
    log_cb=None,
    rgb_color: tuple[float, float, float] | None = None,
    rgb_color_flame: tuple[float, float, float] | None = None,
    rgb_intensity: float = 1.0,
    is_boost: bool = False,
    equipped_is_painted: bool = False,
    is_body: bool = False,
    is_wheels: bool = False,
    is_decal: bool = False,
    slot: str | None = None,
    neon_preset: str | None = None,
    neon_color: str | None = None,
    neon_color_2: str | None = None,
    infinium_black: bool = False,
) -> None:
    """
    Delega a execução de swap para o motor especializado através do SwapEngineDispatcher.
    Garante isolamento modular absoluto entre cada tipo de item.
    """
    from core.engines import SwapEngineDispatcher

    if not slot:
        if is_wheels:
            slot = "wheels"
        elif is_body:
            slot = "body"
        elif is_boost:
            slot = "rocket boost"
        elif is_decal:
            slot = "decal"

    SwapEngineDispatcher.dispatch(
        slot=slot,
        orig_name=orig_name,
        target_name=target_name,
        orig_package=orig_package,
        target_package=target_package,
        orig_aes=orig_aes,
        target_aes=target_aes,
        pkg_dir=pkg_dir,
        log_cb=log_cb,
        rgb_color=rgb_color,
        rgb_color_flame=rgb_color_flame,
        rgb_intensity=rgb_intensity,
        equipped_is_painted=equipped_is_painted,
        is_boost=is_boost,
        is_body=is_body,
        is_wheels=is_wheels,
        is_decal=is_decal,
        neon_preset=neon_preset,
        neon_color=neon_color,
        neon_color_2=neon_color_2,
        infinium_black=infinium_black,
    )


def swap(
    orig: dict,
    target: dict,
    pkg_dir: str,
    log_cb=None,
    rgb_color: tuple[float, float, float] | None = None,
    rgb_color_flame: tuple[float, float, float] | None = None,
    rgb_intensity: float = 1.0,
    neon_preset: str | None = None,
    neon_color: str | None = None,
    neon_color_2: str | None = None,
    infinium_black: bool = False,
) -> None:
    """
    Swap target package to look like orig (locally, client-side only).
    """
    orig_name   = orig["Name"].strip()
    target_name = target["Name"].strip()
    orig_package = orig.get("Package", "").strip() or orig_name
    target_package = target.get("Package", "").strip() or target_name
    orig_aes    = orig.get("AES", "").strip() or None
    target_aes  = target.get("AES", "").strip() or None

    target_slot = target.get("Slot", "").strip().lower()
    is_body = target_slot == "body"
    is_boost = target_slot == "rocket boost"
    is_wheels = target_slot == "wheels"
    is_decal = target_slot == "decal"
    is_paintable = is_body or is_boost or is_wheels

    eff_neon_preset = (neon_preset or "").strip().lower() if is_body else ""
    if not eff_neon_preset or eff_neon_preset == "off":
        eff_neon_preset = None
        eff_neon_color = None
        eff_neon_color_2 = None
    else:
        eff_neon_color = neon_color
        eff_neon_color_2 = neon_color_2

    eff_infinium_black = (
        bool(infinium_black)
        and is_wheels
        and target_package.lower() == "wheel_infinitymirror"
    )

    # Chassis de carros (Body), Rocket Boosts e Rodas (Wheels) suportam injeção de cor estável
    if eff_infinium_black:
        rgb_color = None
        rgb_color_flame = None
    elif not is_paintable:
        if rgb_color is not None or rgb_color_flame is not None:
            if log_cb:
                log_cb(t("log_paint_ignored", "[info] Paint ignored: only bodies, rocket boosts and wheels support custom color injection."))
        rgb_color = None
        rgb_color_flame = None

    # Autodetect paint color if target item label has a paint suffix and no rgb_color is provided
    if not eff_infinium_black and rgb_color is None and target.get("Label") and is_paintable:
        color_name = get_item_color(target["Label"])
        if color_name and color_name in RL_PAINT_COLORS:
            fallback_hex = RL_PAINT_COLORS[color_name]
            h = fallback_hex.lstrip("#")
            rgb_color = (int(h[0:2], 16) / 255.0,
                         int(h[2:4], 16) / 255.0,
                         int(h[4:6], 16) / 255.0)
            if log_cb:
                log_cb(f"[info] Autodetected paint color '{color_name}' from target label, applying RGB: {rgb_color}")

    if rgb_color_flame is None and rgb_color is not None:
        rgb_color_flame = rgb_color

    if orig_name == "WHEEL_Star" or target_name == "WHEEL_Star":
        raise ValueError(t("oem_disabled_msg"))

    if orig_name == "Body_Spark" or target_name == "Body_Spark":
        raise ValueError(t("gizmo_disabled_msg"))

    if "cannonboy" in orig_name.lower() or "cannonboy" in target_name.lower():
        raise ValueError(t("triton_disabled_msg"))

    if orig_name == target_name and rgb_color is None and not eff_neon_preset and not eff_infinium_black:
        raise ValueError("Item original e alvo são o mesmo (escolha uma cor ou neon).")

    # Block non-swappable slots that have no standalone UPK packages
    unsupported_slots = {"bot", "player title", "logo", "crate", "blueprint"}
    if target_slot in unsupported_slots or orig.get("Slot", "").strip().lower() in unsupported_slots:
        raise ValueError(
            f"O slot '{target.get('Slot') or orig.get('Slot')}' não suporta swap seguro "
            "(não possui pacote UPK individual ou compartilha um contêiner global do jogo)."
        )

    # Guard against cross-swapping large shared multi-item packages (e.g. MX_Anthems_*, *_premium_skins,
    # explosion_esports*) because replacing a shared UPK removes all other items inside it and crashes.
    # Small multi-entry packages (like explosion_basic with 4 Standard variants or wheel_soccerball) remain allowed.
    if orig_package.lower() != target_package.lower():
        all_products = load_products()
        for label_pkg in (orig_package, target_package):
            pkg_low = label_pkg.lower()
            shared_items = [
                p for p in all_products
                if (p.get("Package", "").strip() or p.get("Name", "").strip()).lower() == pkg_low
            ]
            distinct_bases = {get_base_label(p.get("Label", "")).lower() for p in shared_items if p.get("Label")}
            is_anthem_pack = pkg_low.startswith("mx_anthems_") and len(distinct_bases) > 1
            if is_anthem_pack or len(distinct_bases) >= 5:
                raise ValueError(
                    f"O pacote '{label_pkg}_SF.upk' é compartilhado por {len(shared_items)} itens diferentes. "
                    "Substituí-lo inteiro removeria os outros itens do jogo e causaria crash. "
                    "Escolha itens que tenham pacote UPK individual."
                )

    # Pre-flight check: ensure game folder and backup folder are writable
    writable, err_reason = check_folder_writable(pkg_dir)
    if not writable:
        if err_reason == "permission_denied":
            raise PermissionError(t("err_permission_denied", "Acesso negado ao gravar na pasta do jogo. Por favor, execute o RL Forge como Administrador!"))
        raise RuntimeError(f"Não foi possível acessar a pasta do Rocket League: {err_reason}")

    # Determina se o item equipado é pintado
    equipped_is_painted = get_item_color(orig.get("Label", "")) is not None

    # 1. Swap main UPK
    if log_cb:
        log_cb(t("log_starting_swap", "🔄 Starting main package swap..."))
    _execute_single_upk_swap(
        orig_name=orig_name,
        target_name=target_name,
        orig_package=orig_package,
        target_package=target_package,
        orig_aes=orig_aes,
        target_aes=target_aes,
        pkg_dir=pkg_dir,
        log_cb=log_cb,
        rgb_color=rgb_color,
        rgb_color_flame=rgb_color_flame,
        rgb_intensity=rgb_intensity,
        is_boost=is_boost,
        equipped_is_painted=equipped_is_painted,
        is_body=is_body,
        is_wheels=is_wheels,
        is_decal=is_decal,
        slot=target_slot,
        neon_preset=eff_neon_preset,
        neon_color=eff_neon_color,
        neon_color_2=eff_neon_color_2,
        infinium_black=eff_infinium_black,
    )

    # 2. Swap texture UPK (_T_SF.upk) if target requires texture package
    orig_tex_file = Path(pkg_dir) / f"{orig_package}_T_SF.upk"
    target_tex_file = Path(pkg_dir) / f"{target_package}_T_SF.upk"
    
    backup_dir = get_backup_dir(pkg_dir)
    target_tex_backup = backup_dir / f"{target_package}_T_SF.upk"

    if target_tex_file.exists() or target_tex_backup.exists():
        if log_cb:
            log_cb(t("log_textures_detected", "🎨 Texture packages detected! Performing texture swap..."))
        
        # If orig_tex_file doesn't exist, create a temporary placeholder so backup records it for restore cleanup.
        # Always remove the placeholder if the texture swap fails so we never leave a 25-byte file in CookedPCConsole!
        created_placeholder = False
        if not orig_tex_file.exists():
            try:
                with open(orig_tex_file, "wb") as f:
                    f.write(b"TEMP_RL_FORGE_PLACEHOLDER")
                created_placeholder = True
            except Exception:
                pass

        try:
            _execute_single_upk_swap(
                orig_name=orig_name,
                target_name=target_name,
                orig_package=f"{orig_package}_T",
                target_package=f"{target_package}_T",
                orig_aes=orig_aes,
                target_aes=target_aes,
                pkg_dir=pkg_dir,
                log_cb=log_cb,
                rgb_color=None,  # Texture package does not require coloring
                rgb_color_flame=None,
                rgb_intensity=1.0,
                is_boost=False,
                equipped_is_painted=equipped_is_painted,
                is_body=False,
                is_wheels=False,
                is_decal=False,
                slot="__texture__",
                infinium_black=eff_infinium_black,
            )
        except Exception:
            if created_placeholder:
                orig_tex_file.unlink(missing_ok=True)
                (backup_dir / f"{orig_package}_T_SF.upk").unlink(missing_ok=True)
            raise

    # Record recipe + applied SHA-256 so all swaps can be repaired after a game update
    try:
        record_active_swap(
            pkg_dir=pkg_dir,
            orig=orig,
            target=target,
            rgb_color=rgb_color,
            rgb_color_flame=rgb_color_flame,
            rgb_intensity=rgb_intensity,
            neon_preset=eff_neon_preset,
            neon_color=eff_neon_color,
            neon_color_2=eff_neon_color_2,
            infinium_black=eff_infinium_black,
        )
    except Exception:
        pass

    if log_cb:
        log_cb(t("log_swap_completed", "[OK] Swap completed! {orig} now looks like {target}.").format(orig=orig_name, target=target_name))


# ─────────────────────────────────────────────────────────────────────────────
# QoL Premium Enhancements: Base64 Preset Sharing & Auto-Folder Finder
# ─────────────────────────────────────────────────────────────────────────────

def encode_combo_code(swaps: list) -> str:
    """
    Encode a list of swaps into a zlib compressed and Base64 URL-safe string.
    Keys are shortened ('o'=orig_name, 't'=target_name, 's'=slot) to minimize length.
    """
    import zlib
    import base64
    import json
    
    cleaned = []
    for s in swaps:
        entry = {
            "o": s.get("orig_name"),
            "t": s.get("target_name"),
            "s": s.get("slot")
        }
        if s.get("hex_color"):
            entry["c"] = s.get("hex_color")
        if s.get("intensity") is not None and s.get("intensity") != 1.0:
            entry["i"] = s.get("intensity")
        if s.get("hex_color_flame"):
            entry["cf"] = s.get("hex_color_flame")
        if s.get("magnet") is not None:
            entry["m"] = 1 if s.get("magnet") else 0
        if s.get("neon_preset") and s.get("neon_preset") != "off":
            entry["np"] = s.get("neon_preset")
            if s.get("neon_color"):
                entry["nc"] = s.get("neon_color")
            if s.get("neon_color_2"):
                entry["nc2"] = s.get("neon_color_2")
        if s.get("infinium_black"):
            entry["ib"] = 1
        cleaned.append(entry)
    json_bytes = json.dumps(cleaned).encode("utf-8")
    compressed = zlib.compress(json_bytes)
    return base64.urlsafe_b64encode(compressed).decode("utf-8")


def decode_combo_code(code: str) -> list | None:
    """
    Decode a zlib-compressed Base64 URL-safe string back into a list of swaps.
    """
    import zlib
    import base64
    import json
    
    try:
        decoded_b64 = base64.urlsafe_b64decode(code.strip().encode("utf-8"))
        decompressed = zlib.decompress(decoded_b64)
        data = json.loads(decompressed.decode("utf-8"))
        if not isinstance(data, list):
            return None
        
        swaps = []
        for item in data:
            if not isinstance(item, dict) or "o" not in item or "t" not in item:
                return None
            swaps.append({
                "orig_name": item["o"],
                "target_name": item["t"],
                "slot": item.get("s", "?"),
                "hex_color": item.get("c"),
                "intensity": item.get("i", 1.0),
                "hex_color_flame": item.get("cf"),
                "magnet": item.get("m", 1) == 1,
                "neon_preset": item.get("np") or "off",
                "neon_color": item.get("nc"),
                "neon_color_2": item.get("nc2"),
                "infinium_black": bool(item.get("ib", 0)),
            })
        return swaps
    except Exception:
        return None


def _resolve_cooked_dir(candidate: Path | str | None) -> str | None:
    """Verify if candidate directory or its subdirectories contain a valid Rocket League CookedPCConsole."""
    if not candidate:
        return None
    try:
        p = Path(candidate)
        if not p.exists():
            return None
        # 1. Direct CookedPCConsole
        if (p / "Startup.upk").exists():
            return str(p)
        # 2. Inside game root: TAGame/CookedPCConsole
        sub1 = p / "TAGame" / "CookedPCConsole"
        if (sub1 / "Startup.upk").exists():
            return str(sub1)
        # 3. Inside folder: rocketleague/TAGame/CookedPCConsole
        sub2 = p / "rocketleague" / "TAGame" / "CookedPCConsole"
        if (sub2 / "Startup.upk").exists():
            return str(sub2)
    except Exception:
        pass
    return None


def autodetect_rl_path(platform: str) -> str | None:
    """
    Autodetect Rocket League's CookedPCConsole installation folder for Steam or Epic Games.
    Uses public Windows registries, Uninstall keys, game client JSON manifests, and common drive paths.
    """
    if os.name != "nt":
        return None

    import winreg
    import re
    drive_letters = ["C", "D", "E", "F", "G", "H", "I"]

    def _search_uninstall_registry(match_filter) -> str | None:
        """Search HKLM and HKCU Windows Uninstall registries for matching install locations."""
        keys_to_search = [
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
        ]
        for root_key, reg_path in keys_to_search:
            try:
                with winreg.OpenKey(root_key, reg_path) as key:
                    num_subkeys = winreg.QueryInfoKey(key)[0]
                    for i in range(num_subkeys):
                        try:
                            subkey_name = winreg.EnumKey(key, i)
                            with winreg.OpenKey(key, subkey_name) as subkey:
                                display_name = ""
                                install_loc = ""
                                try:
                                    display_name = str(winreg.QueryValueEx(subkey, "DisplayName")[0])
                                except Exception:
                                    pass
                                try:
                                    install_loc = str(winreg.QueryValueEx(subkey, "InstallLocation")[0])
                                except Exception:
                                    pass
                                if match_filter(subkey_name, display_name):
                                    res = _resolve_cooked_dir(install_loc)
                                    if res:
                                        return res
                        except Exception:
                            continue
            except Exception:
                continue
        return None

    try:
        if platform == "steam":
            # 1. Search Steam Registry for SteamPath
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
                    steam_path_str = winreg.QueryValueEx(key, "SteamPath")[0]
                if steam_path_str:
                    steam_path = Path(steam_path_str.replace("/", "\\"))
                    res = _resolve_cooked_dir(steam_path / "steamapps" / "common" / "rocketleague")
                    if res:
                        return res

                    # Scan Steam libraryfolders.vdf for custom libraries
                    lib_vdf = steam_path / "steamapps" / "libraryfolders.vdf"
                    if lib_vdf.exists():
                        with open(lib_vdf, "r", encoding="utf-8", errors="ignore") as f:
                            content = f.read()
                        paths = re.findall(r'"path"\s+"([^"]+)"', content)
                        for p in paths:
                            p_cleaned = Path(p.replace("\\\\", "\\"))
                            res = _resolve_cooked_dir(p_cleaned / "steamapps" / "common" / "rocketleague")
                            if res:
                                return res
            except Exception:
                pass

            # 2. Search Windows Uninstall Registry for Steam App 252950
            uninst_res = _search_uninstall_registry(
                lambda sub, disp: "252950" in sub or ("rocket league" in disp.lower() and "steam" in disp.lower())
            )
            if uninst_res:
                return uninst_res

            # 3. Fallback scan common Steam directories across all local drives
            for d in drive_letters:
                candidates = [
                    Path(f"{d}:\\SteamLibrary\\steamapps\\common\\rocketleague"),
                    Path(f"{d}:\\Program Files (x86)\\Steam\\steamapps\\common\\rocketleague"),
                    Path(f"{d}:\\Program Files\\Steam\\steamapps\\common\\rocketleague"),
                    Path(f"{d}:\\Steam\\steamapps\\common\\rocketleague"),
                    Path(f"{d}:\\Games\\SteamLibrary\\steamapps\\common\\rocketleague"),
                ]
                for c in candidates:
                    res = _resolve_cooked_dir(c)
                    if res:
                        return res

        elif platform == "epic":
            # 1. Search Epic Games Launcher installation manifests
            program_data = os.environ.get("ProgramData")
            if program_data:
                manifest_dir = Path(program_data) / "Epic" / "EpicGamesLauncher" / "Data" / "Manifests"
                if manifest_dir.exists():
                    for manifest_file in manifest_dir.glob("*.item"):
                        try:
                            with open(manifest_file, "r", encoding="utf-8", errors="ignore") as f:
                                data = json.load(f)
                            app_name = str(data.get("AppName", "")).lower()
                            display_name = str(data.get("DisplayName", "")).lower()
                            mandatory = str(data.get("MandatoryAppFolderName", "")).lower()
                            if "rocket" in app_name or "rocket" in display_name or "rocketleague" in mandatory:
                                install_loc = data.get("InstallLocation")
                                res = _resolve_cooked_dir(install_loc)
                                if res:
                                    return res
                        except Exception:
                            pass

            # 2. Search Windows Uninstall Registry for Epic Rocket League
            uninst_res = _search_uninstall_registry(
                lambda sub, disp: "rocket league" in disp.lower() and "252950" not in sub
            )
            if uninst_res:
                return uninst_res

            # 3. Fallback scan common Epic Games directories across all local drives
            for d in drive_letters:
                candidates = [
                    Path(f"{d}:\\Program Files\\Epic Games\\rocketleague"),
                    Path(f"{d}:\\Program Files (x86)\\Epic Games\\rocketleague"),
                    Path(f"{d}:\\Jogos Epic\\rocketleague"),
                    Path(f"{d}:\\Epic Games\\rocketleague"),
                    Path(f"{d}:\\EpicGames\\rocketleague"),
                    Path(f"{d}:\\Games\\rocketleague"),
                    Path(f"{d}:\\Games\\Epic Games\\rocketleague"),
                ]
                for c in candidates:
                    res = _resolve_cooked_dir(c)
                    if res:
                        return res

    except Exception:
        pass

    return None


# ─────────────────────────────────────────────────────────────────────────────
# UE3 Validator Helpers
# ─────────────────────────────────────────────────────────────────────────────

def audit_all_swaps(pkg_dir: str) -> list[dict]:
    """Audit all currently active item swaps in CookedPCConsole with UE3PackageLoader."""
    from core.ue3_loader import UE3PackageLoader
    backups = list_backups(pkg_dir)
    results = []
    for b in backups:
        upk_file = Path(pkg_dir) / b["file"]
        if upk_file.exists():
            report = UE3PackageLoader.validate_file(
                upk_file,
                orig_backup_path=b.get("backup_path"),
                expected_package=b.get("name"),
            )
            report["item_name"] = b["name"]
            report["friendly_name"] = prettify_filename(b["name"])
            results.append(report)
    return results


def validate_upk_file(file_path: str | Path) -> dict:
    """Validate any UPK file with UE3PackageLoader."""
    from core.ue3_loader import UE3PackageLoader
    return UE3PackageLoader.validate_file(file_path)



