from pathlib import Path
from core.engines.base import BaseSwapEngine
from core.upk import (
    get_wheel_and_mesh_names,
    get_wheel_and_mesh_names_from_list,
    patch_infinium_black,
    patch_names,
    patch_upk_colors,
)
from core.i18n import t


class WheelSwapEngine(BaseSwapEngine):
    """
    Motor especializado em Rodas (Wheels).
    Lida com o mapeamento dinâmico de 3 FNames:
      1. Material base (ex: MAT_Wheel_GoldStone)
      2. Material pintado (ex: MAT_Wheel_GoldStone_Painted)
      3. StaticMesh do aro (ex: SM_Wheel_GoldStone)
    Garante suporte a injeção de cor por parâmetros de shader (RGB e HSV),
    incluindo preto puro e variações cromadas.
    """

    def patch_nametable(self, data: bytes, equipped_names: list[str]) -> bytes:
        self.log(t("log_altering_nametable", "[2/4] Altering name table: {target} -> {orig}...").format(
            target=self.target_name, orig=self.orig_name
        ))

        target_wheel_mat, target_wheel_mat_painted, target_wheel_sm = get_wheel_and_mesh_names(data)
        equipped_wheel_mat, equipped_wheel_mat_painted, equipped_wheel_sm = get_wheel_and_mesh_names_from_list(equipped_names)

        if target_wheel_mat or equipped_wheel_mat:
            self.log(f"[info] Wheel mapping: {target_wheel_mat} -> {equipped_wheel_mat}")
        if target_wheel_mat_painted or equipped_wheel_mat_painted:
            self.log(f"[info] Wheel painted mapping: {target_wheel_mat_painted} -> {equipped_wheel_mat_painted}")
        if target_wheel_sm or equipped_wheel_sm:
            self.log(f"[info] Wheel mesh mapping: {target_wheel_sm} -> {equipped_wheel_sm}")

        return patch_names(
            data,
            self.target_name,
            self.orig_name,
            target_wheel_mat=target_wheel_mat,
            target_wheel_mat_painted=target_wheel_mat_painted,
            target_wheel_sm=target_wheel_sm,
            equipped_wheel_mat=equipped_wheel_mat,
            equipped_wheel_mat_painted=equipped_wheel_mat_painted,
            equipped_wheel_sm=equipped_wheel_sm,
            equipped_names=equipped_names
        )

    def patch_colors(self, data: bytes) -> bytes:
        if self.extra_args.get("infinium_black") and self.target_package.lower() == "wheel_infinitymirror":
            self.log(t("log_applying_infinium_black", "🕳️ Applying classic BakkesMod Infinium Black preset..."))
            return patch_infinium_black(data)

        if self.rgb_color is None:
            return data

        self.log(t("log_applying_rgb", "🎨 Applying custom wheel RGB paint..."))
        r, g, b = self.rgb_color
        r, g, b = r * self.rgb_intensity, g * self.rgb_intensity, b * self.rgb_intensity

        return patch_upk_colors(
            data,
            r=r, g=g, b=b, a=1.0,
            item_name=self.target_name,
            is_boost=False
        )
