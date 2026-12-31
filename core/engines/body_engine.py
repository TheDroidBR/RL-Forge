import struct
from core.engines.base import BaseSwapEngine
from core.upk import (
    get_material_and_chassis_names,
    get_material_and_chassis_names_from_list,
    patch_names,
    patch_upk_colors,
)
from core.i18n import t


class BodySwapEngine(BaseSwapEngine):
    """
    Motor especializado em Chassis de Carros (Bodies).
    Lida com o mapeamento dinâmico de materiais:
      1. Material da Carroceria / Skin (ex: Body_Octane_Skin)
      2. Material do Chassi / Trim (ex: Chassis_Octane)
    Preserva a geometria e acabamentos originais com total fidelidade e suporta
    injeção opcional de Neon Underglow dinâmico no socket `Underglow`.
    """

    def patch_nametable(self, data: bytes, equipped_names: list[str]) -> bytes:
        self.log(t("log_altering_nametable", "[2/4] Altering name table: {target} -> {orig}...").format(
            target=self.target_name, orig=self.orig_name
        ))

        target_body_mat, target_chassis_mat = get_material_and_chassis_names(data)
        equipped_body_mat, equipped_chassis_mat = get_material_and_chassis_names_from_list(equipped_names)

        if target_body_mat or equipped_body_mat:
            self.log(t("log_material_mapping", "[info] Material mapping: {target} -> {equipped}").format(
                target=target_body_mat, equipped=equipped_body_mat
            ))
        if target_chassis_mat or equipped_chassis_mat:
            self.log(t("log_chassis_mapping", "[info] Chassis mapping: {target} -> {equipped}").format(
                target=target_chassis_mat, equipped=equipped_chassis_mat
            ))

        return patch_names(
            data,
            self.target_name,
            self.orig_name,
            target_body_mat=target_body_mat,
            target_chassis_mat=target_chassis_mat,
            equipped_body_mat=equipped_body_mat,
            equipped_chassis_mat=equipped_chassis_mat,
            equipped_names=equipped_names
        )

    def patch_colors(self, data: bytes) -> bytes:
        if self.rgb_color is None:
            return data

        self.log(t("log_applying_rgb", "🎨 Applying custom body RGB paint..."))
        r, g, b = self.rgb_color
        r, g, b = r * self.rgb_intensity, g * self.rgb_intensity, b * self.rgb_intensity

        return patch_upk_colors(
            data,
            r=r, g=g, b=b, a=1.0,
            item_name=self.target_name,
            is_boost=False
        )

    def post_patch(self, data: bytes) -> bytes:
        neon_preset = (self.extra_args.get("neon_preset") or "").strip().lower()
        if not neon_preset or neon_preset == "off":
            return data

        if not self.is_multichunk or not self.chunk_metas:
            self.log("[warn] Neon Underglow skipped: vehicle UPK is not a native SeekFree chunked package.")
            return data

        from core.neon_injector import inject_neon_underglow

        nt_delta = struct.unpack_from("<i", data, 8)[0] - self.orig_total_hdr_sz
        adj_metas = [(u_off + nt_delta, u_sz) for (u_off, u_sz) in self.chunk_metas]
        adj_offs = [off + nt_delta for off in self.chunk_offsets_uncomp]

        self.log(
            t("log_applying_neon", "✨ Applying Neon Underglow ({preset})...").format(preset=neon_preset)
        )
        injected, new_metas, new_offs = inject_neon_underglow(
            data,
            adj_metas,
            adj_offs,
            preset=neon_preset,
            hex_color=self.extra_args.get("neon_color"),
            hex_color_2=self.extra_args.get("neon_color_2"),
            z_offset=None,
        )
        self.orig_total_hdr_sz = struct.unpack_from("<i", injected, 8)[0]
        self.chunk_metas = new_metas
        self.chunk_offsets_uncomp = new_offs
        return injected
