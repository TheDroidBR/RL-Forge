"""
RL Forge — Flask REST API Server
Spawned by Electron main process. Prints PORT:{n} to stdout.
"""
# ruff: noqa: E402

import io
import sys
import socket
import queue
import threading
from collections import OrderedDict
from pathlib import Path
from flask import Flask, jsonify, request, send_file, send_from_directory

# Add project root to path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.swapper import (
    load_config, save_config, load_products, fetch_products_csv,
    filter_products, get_slots, swap, restore_item, restore_all, list_backups,
    get_color_variants, get_item_color, RL_PAINT_COLORS,
    prettify_filename, autodetect_rl_path, encode_combo_code, decode_combo_code,
    get_base_label, audit_all_swaps, validate_upk_file, repair_all_swaps
)
from core.utils import get_base_dir, get_data_dir, is_game_running
from core.i18n import TRANSLATIONS, set_language, t

app = Flask(__name__)

IMAGE_DIR   = get_data_dir() / "data" / "images"
RENDERER_DIR = ROOT / "electron" / "renderer"

# ─── CORS headers for local Electron origin ───────────────────────────────────
@app.after_request
def add_cors(response):
    response.headers["Access-Control-Allow-Origin"]  = "*"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type"
    response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return response

@app.route("/api/<path:p>", methods=["OPTIONS"])
def options_handler(p):
    return "", 204


# ─── Utilities ────────────────────────────────────────────────────────────────
def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("", 0))
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        return s.getsockname()[1]


# ─── Config ───────────────────────────────────────────────────────────────────
@app.route("/api/config", methods=["GET"])
def get_config():
    return jsonify(load_config())


@app.route("/api/config", methods=["POST"])
def update_config():
    data = request.get_json(force=True)
    cfg  = load_config()
    cfg.update(data)
    save_config(cfg)
    if "language" in data:
        set_language(data["language"])
    return jsonify({"ok": True})


# ─── Products ─────────────────────────────────────────────────────────────────
@app.route("/api/products", methods=["GET"])
def get_products():
    products  = load_products()
    search    = request.args.get("search", "")
    slot      = request.args.get("slot", "Todos")
    favs_only = request.args.get("favs_only", "false") == "true"
    page      = int(request.args.get("page", 0))
    per_page  = int(request.args.get("per_page", 15))

    cfg       = load_config()
    favorites = cfg.get("favorites", [])

    filtered = filter_products(products, search, slot)
    if favs_only:
        filtered = [p for p in filtered if p.get("Name", "") in favorites]

    total       = len(filtered)
    total_pages = max(1, (total + per_page - 1) // per_page)
    page        = max(0, min(page, total_pages - 1))

    start = page * per_page
    page_items = filtered[start : start + per_page]

    for item in page_items:
        item["is_fav"] = item.get("Name", "") in favorites

    return jsonify({
        "items":       page_items,
        "total":       total,
        "page":        page,
        "total_pages": total_pages,
    })


@app.route("/api/products/fetch", methods=["POST"])
def fetch_products():
    try:
        result = fetch_products_csv(force=True)
        return jsonify({"ok": True, **result})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/products/auto-update", methods=["POST"])
def auto_update_products():
    try:
        result = fetch_products_csv(force=False)
        return jsonify({"ok": True, **result})
    except Exception as e:
        return jsonify({"ok": False, "updated": False, "error": str(e)}), 200


@app.route("/api/slots", methods=["GET"])
def get_slots_list():
    products = load_products()
    slots    = get_slots(products)
    return jsonify({"slots": slots})


# ─── Favorites ────────────────────────────────────────────────────────────────
@app.route("/api/favorites/toggle", methods=["POST"])
def toggle_favorite():
    data = request.get_json(force=True)
    name = data.get("name", "")
    cfg  = load_config()
    favs = cfg.get("favorites", [])
    if name in favs:
        favs.remove(name)
        is_fav = False
    else:
        favs.append(name)
        is_fav = True
    cfg["favorites"] = favs
    save_config(cfg)
    return jsonify({"ok": True, "is_fav": is_fav})


# ─── Swap ─────────────────────────────────────────────────────────────────────
# SSE log queue
_log_queue: queue.Queue = queue.Queue()


@app.route("/api/swap", methods=["POST"])
def do_swap():
    if is_game_running():
        err = t("err_game_running", "Cannot modify game files while Rocket League is running. Please close the game and try again.")
        err_log = t("log_err_game_running", "❌ Safety Error: Rocket League is running! Close the game before swapping or restoring.")
        return jsonify({"ok": False, "error_type": "game_running", "error": err, "logs": [err_log]}), 400

    data            = request.get_json(force=True)
    orig_name       = data.get("orig_name")
    target_name     = data.get("target_name")
    pkg_dir         = data.get("pkg_dir")
    hex_color       = data.get("hex_color")        # "#RRGGBB" or null
    hex_color_flame = data.get("hex_color_flame")  # "#RRGGBB" or null
    rgb_intensity   = float(data.get("rgb_intensity", 1.0))
    neon_preset     = data.get("neon_preset")
    neon_color      = data.get("neon_color")
    neon_color_2    = data.get("neon_color_2")
    infinium_black  = bool(data.get("infinium_black", False))

    products = load_products()
    orig   = next((p for p in products if p["Name"] == orig_name), None)
    target = next((p for p in products if p["Name"] == target_name), None)

    if not orig or not target:
        return jsonify({"ok": False, "error": t("err_item_not_found", "Item not found.")}), 404

    is_infinium_target = (target.get("Package", "").strip() or target_name).lower() == "wheel_infinitymirror"
    eff_infinium_black = (
        infinium_black
        and target.get("Slot", "").strip().lower() == "wheels"
        and is_infinium_target
    )
    if eff_infinium_black:
        hex_color = None
        hex_color_flame = None

    # Safety Check: Block swaps with custom RGB paint or choosing a painted variant
    # when the target (final destination) is Body_Octane or OEM wheels.
    # Painting them triggers client crashes & EAC flags because their textures reside in Startup.upk.
    is_painting_attempt = (not eff_infinium_black) and (
        (hex_color is not None and hex_color != "") or (get_item_color(target.get("Label", "")) is not None)
    )
    if is_painting_attempt:
        target_lbl = get_base_label(target.get("Label", "")).lower()
        target_nm = target_name.lower()
        target_sl = target.get("Slot", "").lower()
        is_octane = (target_nm == "body_octane") or (target_lbl == "octane" and target_sl == "body")
        is_oem = ("oem" in target_nm) or (target_lbl == "oem" and target_sl == "wheels")
        if is_octane or is_oem:
            err = t("err_paint_blocking", "Swaps with paint (RGB or painted variant) are not allowed for Octane or OEM wheels as final destination, as their textures reside in the global Startup.upk file.")
            err_log = t("log_err_paint_blocking", "❌ Security Error: Swaps with paint (RGB or painted variant) are not allowed for Octane or OEM wheels as final destination, as their textures reside in the global Startup.upk file.")
            return jsonify({"ok": False, "error": err, "logs": [err_log]}), 400

    rgb_color = None
    if not eff_infinium_black:
        if hex_color:
            h = hex_color.lstrip("#")
            rgb_color = (int(h[0:2], 16) / 255.0,
                         int(h[2:4], 16) / 255.0,
                         int(h[4:6], 16) / 255.0)
        elif target.get("Label"):
            color_name = get_item_color(target["Label"])
            if color_name and color_name in RL_PAINT_COLORS:
                fallback_hex = RL_PAINT_COLORS[color_name]
                h = fallback_hex.lstrip("#")
                rgb_color = (int(h[0:2], 16) / 255.0,
                             int(h[2:4], 16) / 255.0,
                             int(h[4:6], 16) / 255.0)

    rgb_color_flame = None
    if not eff_infinium_black:
        if hex_color_flame:
            h = hex_color_flame.lstrip("#")
            rgb_color_flame = (int(h[0:2], 16) / 255.0,
                               int(h[2:4], 16) / 255.0,
                               int(h[4:6], 16) / 255.0)
        elif target.get("Label"):
            color_name = get_item_color(target["Label"])
            if color_name and color_name in RL_PAINT_COLORS:
                fallback_hex = RL_PAINT_COLORS[color_name]
                h = fallback_hex.lstrip("#")
                rgb_color_flame = (int(h[0:2], 16) / 255.0,
                                   int(h[2:4], 16) / 255.0,
                                   int(h[4:6], 16) / 255.0)

    logs = []
    try:
        swap(orig, target, pkg_dir,
             log_cb=logs.append,
             rgb_color=rgb_color,
             rgb_color_flame=rgb_color_flame,
             rgb_intensity=rgb_intensity,
             neon_preset=neon_preset,
             neon_color=neon_color,
             neon_color_2=neon_color_2,
             infinium_black=eff_infinium_black)
        return jsonify({
            "ok": True,
            "logs": logs,
            "orig_item": {
                "name": orig.get("Name"),
                "label": orig.get("Label")
            },
            "target_item": {
                "name": target.get("Name"),
                "label": target.get("Label")
            }
        })
    except PermissionError as e:
        msg = str(e)
        logs.append(t("err_prefix", "❌ Error: {error}").format(error=msg))
        return jsonify({"ok": False, "error_type": "permission_denied", "error": msg, "logs": logs}), 403
    except Exception as e:
        logs.append(t("err_prefix", "❌ Error: {error}").format(error=str(e)))
        return jsonify({"ok": False, "error_type": "general_error", "error": str(e), "logs": logs}), 500


@app.route("/api/restore", methods=["POST"])
def do_restore():
    if is_game_running():
        return jsonify({"ok": False, "error": t("err_game_running", "Cannot modify game files while Rocket League is running. Please close the game and try again.")}), 400

    data      = request.get_json(force=True)
    item_name = data.get("item_name")
    pkg_dir   = data.get("pkg_dir")
    logs      = []
    try:
        restore_item(item_name, pkg_dir, log_cb=logs.append)
        return jsonify({"ok": True, "logs": logs})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e), "logs": logs}), 500


@app.route("/api/restore-all", methods=["POST"])
def do_restore_all():
    if is_game_running():
        return jsonify({"ok": False, "error": t("err_game_running", "Cannot modify game files while Rocket League is running. Please close the game and try again.")}), 400

    data    = request.get_json(force=True)
    pkg_dir = data.get("pkg_dir")
    logs    = []
    try:
        restore_all(pkg_dir, log_cb=logs.append)
        return jsonify({"ok": True, "logs": logs})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e), "logs": logs}), 500


@app.route("/api/swaps/repair-all", methods=["POST"])
def do_repair_all():
    if is_game_running():
        return jsonify({
            "ok": False,
            "error_type": "game_running",
            "error": t("err_game_running", "Cannot modify game files while Rocket League is running. Please close the game and try again."),
        }), 400

    data = request.get_json(force=True) or {}
    pkg_dir = data.get("pkg_dir")
    only_outdated = bool(data.get("only_outdated", False))
    if not pkg_dir:
        return jsonify({"ok": False, "error": "Pasta CookedPCConsole não configurada."}), 400

    logs = []
    try:
        result = repair_all_swaps(pkg_dir, only_outdated=only_outdated, log_cb=logs.append)
        return jsonify({"ok": result["failed"] == 0, **result, "logs": logs})
    except PermissionError as e:
        logs.append(t("err_prefix", "❌ Error: {error}").format(error=str(e)))
        return jsonify({"ok": False, "error_type": "permission_denied", "error": str(e), "logs": logs}), 403
    except Exception as e:
        logs.append(t("err_prefix", "❌ Error: {error}").format(error=str(e)))
        return jsonify({"ok": False, "error": str(e), "logs": logs}), 500


@app.route("/api/backups", methods=["GET"])
def get_backups():
    pkg_dir = request.args.get("pkg_dir", "")
    try:
        backups = list_backups(pkg_dir)
        for b in backups:
            b["display_name"] = prettify_filename(b["file"])
        outdated_count = sum(1 for b in backups if b.get("needs_repair"))
        repairable_count = sum(1 for b in backups if b.get("has_recipe"))
        return jsonify({
            "backups": backups,
            "outdated_count": outdated_count,
            "repairable_count": repairable_count,
        })
    except Exception as e:
        return jsonify({"backups": [], "outdated_count": 0, "repairable_count": 0, "error": str(e)})


# ─── Color Variants ───────────────────────────────────────────────────────────
@app.route("/api/color-variants", methods=["GET"])
def color_variants():
    name     = request.args.get("name", "")
    products = load_products()
    item     = next((p for p in products if p["Name"] == name), None)
    if not item:
        return jsonify({"variants": [], "current_color": None})
    variants      = get_color_variants(products, item)
    current_color = get_item_color(item.get("Label", ""))
    return jsonify({
        "variants":      variants,
        "current_color": current_color,
        "paint_colors":  RL_PAINT_COLORS,
    })


# ─── Autodetect ───────────────────────────────────────────────────────────────
@app.route("/api/autodetect", methods=["GET"])
def autodetect():
    platform = request.args.get("platform", "epic")
    try:
        path = autodetect_rl_path(platform)
        if path:
            return jsonify({"ok": True, "path": str(path)})
        return jsonify({"ok": False, "path": None})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)})


# ─── Combos ───────────────────────────────────────────────────────────────────
@app.route("/api/combos/encode", methods=["POST"])
def encode_combo():
    data  = request.get_json(force=True)
    swaps = data.get("swaps", [])
    try:
        code = encode_combo_code(swaps)
        return jsonify({"ok": True, "code": code})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/combos/decode", methods=["POST"])
def decode_combo():
    data = request.get_json(force=True)
    code = data.get("code", "")
    try:
        result = decode_combo_code(code)
        if result is None:
            return jsonify({"ok": False, "error": t("err_invalid_combo_code", "Invalid combo code.")}), 400
        return jsonify({"ok": True, "swaps": result})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


# ─── Translations ─────────────────────────────────────────────────────────────
@app.route("/api/translations", methods=["GET"])
def get_translations():
    lang    = request.args.get("lang", "pt-BR")
    strings = TRANSLATIONS.get(lang, TRANSLATIONS.get("en", {}))
    return jsonify(strings)


@app.route("/api/paint-colors", methods=["GET"])
def get_paint_colors():
    return jsonify(RL_PAINT_COLORS)


# ─── Game Running ─────────────────────────────────────────────────────────────
@app.route("/api/game-running", methods=["GET"])
def game_running():
    return jsonify({"running": is_game_running()})


# ─── Validator ────────────────────────────────────────────────────────────────
@app.route("/api/validator/audit-swaps", methods=["POST"])
def validator_audit_swaps():
    cfg = load_config()
    platform = cfg.get("active_platform", "epic")
    pkg_dir = cfg.get("cooked_dir") or autodetect_rl_path(platform)
    if not pkg_dir:
        return jsonify({"ok": False, "error": "Pasta CookedPCConsole não configurada."}), 400
    try:
        results = audit_all_swaps(pkg_dir)
        all_safe = all(r.get("is_valid", False) for r in results)
        return jsonify({"ok": True, "items": results, "all_safe": all_safe})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/validator/check-file", methods=["POST"])
def validator_check_file():
    data = request.get_json(force=True)
    file_path = data.get("file_path")
    if not file_path:
        return jsonify({"ok": False, "error": "Caminho do arquivo não fornecido."}), 400
    try:
        report = validate_upk_file(file_path)
        return jsonify({"ok": True, "report": report})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


# ─── Custom Decals (Inline Zero-TFC) ─────────────────────────────────────────
_UV_PREVIEW_KINDS = ("wireframe", "uv_blueprint", "diffuse", "mask", "overlay")
_UV_PREVIEW_CACHE_MAX = 32
_uv_preview_cache: OrderedDict[tuple[str, str, str, int], bytes] = OrderedDict()
_uv_preview_cache_lock = threading.Lock()


def _resolve_custom_decal_pkg_dir(explicit_pkg_dir: str | None = None) -> str | None:
    if explicit_pkg_dir:
        return explicit_pkg_dir
    cfg = load_config()
    pkg_dir = cfg.get("pkg_dir") or cfg.get("cooked_dir")
    if pkg_dir:
        return pkg_dir
    primary = cfg.get("active_platform", "epic")
    fallback = "steam" if primary == "epic" else "epic"
    return autodetect_rl_path(primary) or autodetect_rl_path(fallback)


@app.route("/api/custom-decal/templates", methods=["GET"])
def custom_decal_templates():
    from core.decal_injector import list_custom_decal_templates
    pkg_dir = _resolve_custom_decal_pkg_dir(request.args.get("pkg_dir"))
    try:
        products = load_products()
        templates = list_custom_decal_templates(pkg_dir, products)
        return jsonify({"ok": True, "templates": templates, "pkg_dir": pkg_dir})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/custom-decal/car-mesh", methods=["GET"])
def custom_decal_car_mesh():
    from core.car_mesh import get_car_mesh_data
    pkg_dir = _resolve_custom_decal_pkg_dir(request.args.get("pkg_dir"))
    template_id = (request.args.get("template_id") or "octane").strip().lower()
    preview_car = (request.args.get("preview_car") or "").strip().lower() or None
    force_refresh = request.args.get("force_refresh", "false").lower() in ("1", "true", "yes")
    if not pkg_dir:
        return jsonify({"ok": False, "error": "CookedPCConsole folder not configured."}), 400
    try:
        mesh_data = get_car_mesh_data(template_id, pkg_dir, force_refresh=force_refresh, preview_car=preview_car)
        resp = jsonify({"ok": True, **mesh_data})
        resp.headers["Cache-Control"] = "public, max-age=300"
        return resp
    except ValueError as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    except FileNotFoundError as e:
        return jsonify({"ok": False, "error": str(e)}), 404
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/custom-decal/uv-preview", methods=["GET"])
def custom_decal_uv_preview():
    from core.decal_injector import extract_template_uv_image
    pkg_dir = _resolve_custom_decal_pkg_dir(request.args.get("pkg_dir"))
    template_id = (request.args.get("template_id") or "octane").strip().lower()
    preview_car = (request.args.get("preview_car") or "").strip().lower() or None
    kind = (request.args.get("kind") or "wireframe").strip().lower()
    try:
        size = int(request.args.get("size", 1024))
    except (TypeError, ValueError):
        size = 1024
    size = max(256, min(2048, size))
    if kind not in _UV_PREVIEW_KINDS:
        return jsonify({"ok": False, "error": f"Unsupported UV preview kind: {kind}"}), 400
    if not pkg_dir:
        return jsonify({"ok": False, "error": "CookedPCConsole folder not configured."}), 400

    cache_key = (str(pkg_dir), template_id, preview_car or "", kind, size)
    with _uv_preview_cache_lock:
        cached = _uv_preview_cache.get(cache_key)
        if cached is not None:
            _uv_preview_cache.move_to_end(cache_key)

    if cached is not None:
        resp = send_file(io.BytesIO(cached), mimetype="image/png")
        resp.headers["Cache-Control"] = "public, max-age=300"
        return resp

    try:
        if kind in ("wireframe", "uv_blueprint"):
            try:
                from core.car_mesh import render_uv_wireframe_image
                img = render_uv_wireframe_image(template_id, pkg_dir, size=size, style=kind, preview_car=preview_car)
                if img.size != (size, size):
                    from PIL import Image
                    img = img.resize((size, size), Image.Resampling.LANCZOS)
            except ValueError:
                raise
            except Exception:
                img = extract_template_uv_image(template_id, pkg_dir, kind="overlay", out_size=size)
        else:
            img = extract_template_uv_image(template_id, pkg_dir, kind=kind, out_size=size)

        buf = io.BytesIO()
        img.save(buf, format="PNG")
        png_bytes = buf.getvalue()

        with _uv_preview_cache_lock:
            _uv_preview_cache[cache_key] = png_bytes
            _uv_preview_cache.move_to_end(cache_key)
            while len(_uv_preview_cache) > _UV_PREVIEW_CACHE_MAX:
                _uv_preview_cache.popitem(last=False)

        resp = send_file(io.BytesIO(png_bytes), mimetype="image/png")
        resp.headers["Cache-Control"] = "public, max-age=300"
        return resp
    except ValueError as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    except FileNotFoundError as e:
        return jsonify({"ok": False, "error": str(e)}), 404
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/custom-decal/local-image", methods=["GET"])
def custom_decal_local_image():
    from PIL import Image
    file_path = request.args.get("path", "")
    if not file_path:
        return "", 400
    p = Path(file_path)
    if not p.exists() or p.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp", ".bmp"):
        return "", 404
    try:
        img = Image.open(p).convert("RGBA")
        img.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        buf.seek(0)
        return send_file(buf, mimetype="image/png")
    except Exception:
        return "", 400


@app.route("/api/custom-decal/export-uv", methods=["POST"])
def custom_decal_export_uv():
    from core.decal_injector import extract_template_uv_image
    data = request.get_json(force=True) or {}
    pkg_dir = _resolve_custom_decal_pkg_dir(data.get("pkg_dir"))
    template_id = (data.get("template_id") or "octane").strip().lower()
    kind = (data.get("kind") or "diffuse").strip().lower()
    out_path = data.get("out_path")
    try:
        size = int(data.get("size", 2048))
    except (TypeError, ValueError):
        size = 2048
    size = max(256, min(4096, size))
    if kind not in _UV_PREVIEW_KINDS:
        return jsonify({"ok": False, "error": f"Unsupported UV export kind: {kind}"}), 400
    if not pkg_dir or not out_path:
        return jsonify({"ok": False, "error": "Missing pkg_dir or out_path."}), 400
    try:
        img = extract_template_uv_image(template_id, pkg_dir, kind=kind, out_size=size)
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        img.save(out_path, format="PNG")
        return jsonify({"ok": True, "out_path": out_path, "size": size, "kind": kind})
    except ValueError as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    except FileNotFoundError as e:
        return jsonify({"ok": False, "error": str(e)}), 404
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/custom-decal/apply", methods=["POST"])
def custom_decal_apply():
    if is_game_running():
        err = t("err_game_running", "Cannot modify game files while Rocket League is running. Please close the game and try again.")
        return jsonify({"ok": False, "error_type": "game_running", "error": err, "logs": [f"❌ {err}"]}), 400

    from core.decal_injector import apply_custom_decal_swap
    data = request.get_json(force=True) or {}
    cfg = load_config()
    pkg_dir = data.get("pkg_dir") or cfg.get("pkg_dir") or autodetect_rl_path(cfg.get("active_platform", "epic"))
    orig_name = data.get("orig_name")
    template_id = data.get("template_id", "octane")
    diffuse_path = data.get("diffuse_path")
    mask_path = data.get("mask_path") or None
    logo_path = data.get("logo_path") or None
    finish_preset = data.get("finish_preset", "matte")
    thumb_mode = data.get("thumb_mode", "auto")
    thumb_path = data.get("thumb_path") or None
    resolution = int(data.get("resolution", 2048))

    if not pkg_dir or not orig_name or not diffuse_path:
        return jsonify({"ok": False, "error": "Missing required fields (pkg_dir, orig_name, diffuse_path)."}), 400

    products = load_products()
    orig = next((p for p in products if p["Name"].strip().lower() == orig_name.strip().lower()), None)
    if not orig:
        return jsonify({"ok": False, "error": t("err_item_not_found", "Item not found.")}), 404

    logs = []
    try:
        res = apply_custom_decal_swap(
            orig,
            template_id=template_id,
            diffuse_image_path=diffuse_path,
            pkg_dir=pkg_dir,
            mask_image_path=mask_path,
            logo_image_path=logo_path,
            finish_preset=finish_preset,
            thumb_mode=thumb_mode,
            thumb_image_path=thumb_path,
            resolution=resolution,
            log_cb=logs.append,
        )
        return jsonify({"ok": True, "logs": logs, "result": {
            "orig_package": res["orig_package"],
            "template_id": res["template_id"],
            "resolution": res["resolution"],
            "out_size": res["out_size"],
            "thumb_updated": res["thumb_updated"],
            "status": res["validation"]["status"],
        }})
    except PermissionError as e:
        logs.append(f"❌ {e}")
        return jsonify({"ok": False, "error_type": "permission_denied", "error": str(e), "logs": logs}), 403
    except Exception as e:
        logs.append(f"❌ {e}")
        return jsonify({"ok": False, "error_type": "general_error", "error": str(e), "logs": logs}), 500


# ─── Custom Decal External Library (%APPDATA%/RLForge/custom_decals) ─────────
@app.route("/api/custom-decal/library", methods=["GET"])
def custom_decal_library_list():
    from core.decal_library import get_library_root, list_library_decals
    tid = request.args.get("template_id")
    try:
        items = list_library_decals(template_id=tid)
        return jsonify({"ok": True, "items": items, "library_dir": str(get_library_root())})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/custom-decal/library/import", methods=["POST"])
def custom_decal_library_import():
    from core.decal_library import import_to_library
    data = request.get_json(force=True) or {}
    source_path = data.get("source_path")
    if not source_path:
        return jsonify({"ok": False, "error": "Missing source_path."}), 400
    try:
        imported = import_to_library(
            source_path,
            name=data.get("name") or None,
            template_id=data.get("template_id") or None,
            mask_path=data.get("mask_path") or None,
            logo_path=data.get("logo_path") or None,
            thumb_path=data.get("thumb_path") or None,
            finish_preset=data.get("finish_preset", "matte"),
        )
        return jsonify({"ok": True, "imported": imported, "count": len(imported)})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400


@app.route("/api/custom-decal/library/<decal_id>", methods=["DELETE"])
def custom_decal_library_delete(decal_id):
    from core.decal_library import delete_library_decal
    if delete_library_decal(decal_id):
        return jsonify({"ok": True})
    return jsonify({"ok": False, "error": "Decal not found."}), 404


@app.route("/api/custom-decal/library/<decal_id>/asset/<kind>", methods=["GET"])
def custom_decal_library_asset(decal_id, kind):
    from core.decal_library import get_library_asset_path
    p = get_library_asset_path(decal_id, kind)
    if p is None:
        return "", 404
    return send_file(p, mimetype="image/png")


# ─── Static: images ───────────────────────────────────────────────────────────
@app.route("/api/images/<path:name>")
def serve_image(name):
    img_path = IMAGE_DIR / name
    if img_path.exists():
        return send_file(img_path)
    bundled_path = get_base_dir() / "data" / "images" / name
    if bundled_path.exists():
        return send_file(bundled_path)
    return "", 404


# ─── Static: renderer (HTML/CSS/JS) ──────────────────────────────────────────
@app.route("/")
def serve_index():
    return send_from_directory(RENDERER_DIR, "index.html")


@app.route("/<path:path>")
def serve_static(path):
    return send_from_directory(RENDERER_DIR, path)


# ─── Entry ────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    port = find_free_port()
    # Electron reads this line to know which port to connect to
    print(f"PORT:{port}", flush=True)
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True)
