from pathlib import Path
from core.engines.base import BaseSwapEngine
from core.upk import (
    _get_name_indices,
    get_decal_names_from_list,
    patch_names,
)
from core.i18n import t


class DecalSwapEngine(BaseSwapEngine):
    """
    Motor especializado em Decalques (Decals).
    Lida com o mapeamento dinâmico de materiais de decalque e miniaturas (thumbnails).
    Decalques possuem regras estritas de UV e sombreamento, evitando interferência
    de injeção de cor acidental de outros tipos de itens.
    """

    def patch_nametable(self, data: bytes, equipped_names: list[str]) -> bytes:
        self.log(t("log_altering_nametable", "[2/4] Altering name table: {target} -> {orig}...").format(
            target=self.target_name, orig=self.orig_name
        ))

        _, target_names_list = _get_name_indices(data)
        target_decal_mat, target_decal_thumb = get_decal_names_from_list(target_names_list)
        equipped_decal_mat, equipped_decal_thumb = get_decal_names_from_list(equipped_names)

        if target_decal_mat or equipped_decal_mat:
            self.log(f"[info] Decal mapping: {target_decal_mat} -> {equipped_decal_mat}")
        if target_decal_thumb or equipped_decal_thumb:
            self.log(f"[info] Decal thumb mapping: {target_decal_thumb} -> {equipped_decal_thumb}")

        return patch_names(
            data,
            self.target_name,
            self.orig_name,
            target_decal_mat=target_decal_mat,
            target_decal_thumb=target_decal_thumb,
            equipped_decal_mat=equipped_decal_mat,
            equipped_decal_thumb=equipped_decal_thumb,
            equipped_names=equipped_names
        )

    def patch_colors(self, data: bytes) -> bytes:
        # Decalques não aplicam injeção de cor direta no shader para não estragar a pintura do carro
        return data
