from core.engines.base import BaseSwapEngine
from core.upk import _get_name_indices, get_trail_names_from_list, patch_names
from core.i18n import t


class TrailSwapEngine(BaseSwapEngine):
    """
    Isolated swap engine for Supersonic Trails (SS_*).
    Maps root package, _SF, _T, FXActor (*_FXActor), trail material, and thumbnail.
    """

    def patch_nametable(self, data: bytes, equipped_names: list[str]) -> bytes:
        if self.target_package.endswith("_T") and self.orig_package.endswith("_T"):
            return super().patch_nametable(data, equipped_names)

        self.log(t("log_altering_nametable", "[2/4] Altering name table: {target} -> {orig}...").format(
            target=self.target_name, orig=self.orig_name
        ))

        _, target_names = _get_name_indices(data)
        t_fx, t_mat, t_thumb = get_trail_names_from_list(target_names)
        e_fx, e_mat, e_thumb = get_trail_names_from_list(equipped_names)

        extras: list[tuple[str, str]] = []
        if t_fx and e_fx:
            self.log(f"[info] Trail FXActor mapping: {t_fx} -> {e_fx}")
            extras.append((t_fx, e_fx))
        if t_mat and e_mat:
            self.log(f"[info] Trail material mapping: {t_mat} -> {e_mat}")
            extras.append((t_mat, e_mat))
        if t_thumb and e_thumb:
            extras.append((t_thumb, e_thumb))

        data = patch_names(
            data,
            self.target_package,
            self.orig_package,
            equipped_names=equipped_names,
            extra_mappings=extras or None,
        )
        if self.target_name.lower() != self.target_package.lower() or self.orig_name.lower() != self.orig_package.lower():
            data = patch_names(data, self.target_name, self.orig_name, equipped_names=equipped_names)
        return data

    def patch_colors(self, data: bytes) -> bytes:
        return data
